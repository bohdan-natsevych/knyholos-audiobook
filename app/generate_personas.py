import os
import sys
import hashlib
import json
import time
import re
import argparse
import contextlib
import copy
import filecmp
import tempfile
import openai
from openai import OpenAI
import soundfile as sf

import config_store
import persona_prompts
import persona_stages
import project_store
import routing
import voice_assets
import voice_descriptions
from tts import TTSEngine, sanitize_filename
from utils import (ProjectFileError, atomic_json_write as _atomic_json_write, chat_request, file_lock, get_speaker,
                   multi_voice_or_exit, read_narration, read_or_exit, read_voices, report_progress)
from script_check import has_word, words as _text_words
from speaker_names import NARRATOR_LABELS, name_matches, same_spelling, spelling_key
from jobs import JobCancelled, stage_run
from paths import config_path, data_dir

class LLMUnavailableError(Exception):
    """The LLM API kept failing (network, quota, server error), as opposed to a bad answer."""


def _chat(client, max_retries=2, **kwargs):
    """chat.completions.create with retries; raises LLMUnavailableError when the API keeps failing."""
    for attempt in range(max_retries + 1):
        try:
            return client.chat.completions.create(**chat_request(client, **kwargs))
        except openai.APIError as e:
            print(f"Error calling LLM API (attempt {attempt + 1}): {e}")
            if attempt == max_retries:
                raise LLMUnavailableError(str(e)) from e


def extract_json_object(text):
    # Find first JSON object in text
    start = text.find('{')
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    end = None
    for i, ch in enumerate(text[start:], start):
        if esc:
            esc = False
            continue
        if ch == '\\':
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end is None:
        return None
    obj_text = text[start:end]
    try:
        return json.loads(obj_text)
    except Exception:
        return None


def _collect_narrator_context(script, speaker, window=4):
    """Up to `window` unique narrator lines (any label in NARRATOR_LABELS) within
    `window` entries of the speaker's lines, nearest first: the line right after each
    of the speaker's lines, then the one right before, then two entries away, and so on.

    CLAUDE CODE: The line right after a speech is usually its attribution ("произнесла
    одна из младших офицеров"), which tells the speaker's gender and voice.
    """
    context_lines = []
    window = max(1, int(window or 4))
    speaker_indices = [i for i, entry in enumerate(script) if get_speaker(entry) == speaker]
    for distance in range(1, window + 1):
        for idx in speaker_indices:
            for j in (idx + distance, idx - distance):
                if not 0 <= j < len(script):
                    continue
                entry_text = _entry_text(script[j])
                if (get_speaker(script[j]).upper() in NARRATOR_LABELS and entry_text
                        and entry_text not in context_lines):
                    context_lines.append(entry_text)
                    if len(context_lines) >= window:
                        return context_lines
    return context_lines


def _resolve_aliases_batch(client, model_name, speakers_info, existing_names):
    """Resolve aliases for all speakers in a single one-shot LLM call.

    speakers_info is a dict:
    {
      "SPEAKER_NAME": {
         "sample_lines": [...],
         "narrator_context": [...]
      }
    }

    Returns a dict mapping each raw speaker label to its canonical group leader name.
    """
    if not speakers_info:
        return {}

    prompt_items = []
    for speaker, info in speakers_info.items():
        samples = "\n".join(f"  - {line}" for line in info["sample_lines"][:3])
        context = "\n".join(f"  - {line}" for line in info["narrator_context"][:2])
        prompt_items.append(
            f"Speaker label: '{speaker}'\n"
            f"Nearby narrator context:\n{context or '  (None)'}\n"
            f"Sample spoken lines:\n{samples or '  (None)'}"
        )

    formatted_speakers = "\n\n---\n\n".join(prompt_items)
    candidates = "\n".join(f"- {name}" for name in existing_names) if existing_names else "(none)"

    prompt = (
        "You are an expert audiobook production assistant specializing in character identification.\n"
        "Below is a list of speaker labels found in a script, along with their sample lines and surrounding narrator context.\n\n"
        "Your task is to analyze these speakers globally and identify which labels represent the same character (aliases/variants) "
        "and which are truly distinct characters. Group them under a single canonical name (preferably the most complete or common name).\n\n"
        "Rules:\n"
        "1. Identify duplicates, minor spelling variations, and nickname vs full name relationships. "
        "A title belongs to the name: 'Mr. Hartley' and 'Mrs. Hartley' are two people, and 'Hartley' is one of them only where the lines show which.\n"
        "2. For each input speaker label, specify its resolved canonical name.\n"
        "3. If a speaker is unique and has no other aliases, its canonical name should just be itself.\n"
        "4. You can also map a speaker label to one of the existing configured characters listed below if it is a match.\n\n"
        f"Existing configured characters:\n{candidates}\n\n"
        "Return ONLY one JSON object where keys are the original input speaker labels, and values are their resolved canonical names.\n"
        "Example shape:\n"
        "{\n"
        "  \"OWEN\": \"OWEN HARTLEY\",\n"
        "  \"BEATRICE HARTLEY\": \"BEATRICE HARTLEY\",\n"
        "  \"BEA\": \"BEATRICE HARTLEY\"\n"
        "}\n\n"
        f"Speakers to analyze:\n\n{formatted_speakers}"
    )

    try:
        response = client.chat.completions.create(**chat_request(
            client,
            model=model_name,
            messages=[
                {"role": "system", "content": "You are a precise casting director. You output ONLY valid JSON."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.1,
            max_tokens=max(1500, len(speakers_info) * 80),
        ))
        result = extract_json_object(response.choices[0].message.content.strip())
        if isinstance(result, dict):
            # Normalize keys and values to match exact input names casing
            resolved = {}
            for k, v in result.items():
                if isinstance(k, str) and isinstance(v, str):
                    resolved[k.strip()] = v.strip()
            return resolved
    except Exception as e:
        print(f"Warning: Batch alias resolution failed: {e}")

    return {}


# CLAUDE CODE: Fish Audio recommends 10-30 s of reference audio for Drama 3, and
# the longer the clip, the more of the voice it carries. VoiceDesign reads
# Russian at about 12 characters per second (9-18 measured), so this aims a
# reference clip at about 22-28 s; a take over Drama 3's 30 s limit is redone
# with a shorter text (_design_reference).
REF_TEXT_MIN_CHARS = 260
REF_TEXT_MAX_CHARS = 340
# CLAUDE CODE: A take over the reference limit is redone with a text sized to
# this share of the limit at that take's reading rate.
REF_LENGTH_MARGIN = 0.85


def pick_ref_text(lines):
    """Reference text for a narrator whose description is set (narrator_voice_description): the LLM, which copies the
    text of every other persona, is not asked for it. From the narrator's lines, in order of preference: the first
    line of REF_TEXT_MIN_CHARS..REF_TEXT_MAX_CHARS characters; the first run of
    neighbouring lines (joined with spaces) that reaches REF_TEXT_MIN_CHARS
    without passing REF_TEXT_MAX_CHARS; the longest run within REF_TEXT_MAX_CHARS;
    the first line. A longer text is cut down later by _design_reference."""
    cleaned = [" ".join(str(ln).split()) for ln in lines if ln and str(ln).strip()]
    for ln in cleaned:
        if REF_TEXT_MIN_CHARS <= len(ln) <= REF_TEXT_MAX_CHARS:
            return ln
    longest = ""
    for start in range(len(cleaned)):
        run = ""
        for ln in cleaned[start:]:
            joined = f"{run} {ln}".strip()
            if len(joined) > REF_TEXT_MAX_CHARS:
                break
            run = joined
            if len(run) >= REF_TEXT_MIN_CHARS:
                return run
        if len(run) > len(longest):
            longest = run
    return longest or (cleaned[0] if cleaned else "")


def parse_alias_decision(text):
    parsed = extract_json_object(text)
    if not parsed:
        return {
            "is_alias": False,
            "alias_of": "",
            "description": "",
            "ref_text": "",
            "reason": "unparseable"
        }
    return {
        "is_alias": bool(parsed.get("is_alias", False)),
        "alias_of": str(parsed.get("alias_of", "") or "").strip(),
        "description": str(parsed.get("description", "") or "").strip(),
        "ref_text": str(parsed.get("ref_text", "") or "").strip(),
        "reason": str(parsed.get("reason", "") or "").strip()
    }


def _as_list(value):
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _unique_extend(existing, values, limit=80):
    seen = {str(v).strip().lower() for v in existing if str(v).strip()}
    for value in _as_list(values):
        key = value.lower()
        if key not in seen:
            existing.append(value)
            seen.add(key)
        if len(existing) >= limit:
            break
    return existing


def _entry_text(entry):
    """The text of a script entry without outer spaces; "" for one without a word (script_check.has_word)."""
    text = (entry.get("text") or "").strip()
    return text if has_word(text) else ""


def _batch_entries(script, batch_size):
    batch_size = max(1, int(batch_size or 40))
    for start in range(0, len(script), batch_size):
        yield start, script[start:start + batch_size]


# CLAUDE CODE: Size budget for the character reference in the compile prompt.
REFERENCE_PROMPT_MAX_CHARS = 12000
SAMPLE_LINE_MAX_CHARS = 300


def _fit_reference(compact, max_chars=REFERENCE_PROMPT_MAX_CHARS):
    """`compact` as JSON within max_chars, dropping whole list items instead of
    cutting the JSON text.

    Sample lines (the character's own words, which ref_text must be copied
    from) are kept longest: other lists lose their last items first, the
    longest list first; sample lines are trimmed only when nothing else is left.
    """
    data = {k: (list(v) if isinstance(v, list) else v) for k, v in compact.items()}
    data["sample_lines"] = [str(line)[:SAMPLE_LINE_MAX_CHARS] for line in data.get("sample_lines", [])]
    others = [k for k, v in data.items() if isinstance(v, list) and k != "sample_lines"]
    while True:
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if len(text) <= max_chars:
            return text
        candidates = [k for k in others if data[k]] or (["sample_lines"] if len(data["sample_lines"]) > 1 else [])
        if not candidates:
            return text
        key = max(candidates, key=lambda k: len(json.dumps(data[k], ensure_ascii=False)))
        data[key].pop()


def _character_ref_path(ref_dir, speaker):
    safe = sanitize_filename(speaker or "unknown")
    return os.path.join(ref_dir, f"{safe}.json")


def _load_character_ref(ref_dir, speaker):
    path = _character_ref_path(ref_dir, speaker)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "name": speaker,
        "aliases": [],
        "features": [],
        "personality": [],
        "voice_clues": [],
        "relationships": [],
        "sample_lines": [],
        "observations": [],
    }


def _append_character_ref(ref_dir, speaker, batch_number, character_data):
    ref = _load_character_ref(ref_dir, speaker)
    ref["name"] = ref.get("name") or speaker
    ref["aliases"] = _unique_extend(ref.get("aliases", []), character_data.get("aliases", []))
    ref["features"] = _unique_extend(ref.get("features", []), character_data.get("features", []), limit=120)
    ref["personality"] = _unique_extend(ref.get("personality", []), character_data.get("personality", []), limit=120)
    ref["voice_clues"] = _unique_extend(ref.get("voice_clues", []), character_data.get("voice_clues", []), limit=120)
    ref["relationships"] = _unique_extend(ref.get("relationships", []), character_data.get("relationships", []), limit=120)
    ref["sample_lines"] = _unique_extend(ref.get("sample_lines", []), character_data.get("sample_lines", []), limit=50)

    observation = {
        "batch": batch_number,
        "features": _as_list(character_data.get("features", [])),
        "personality": _as_list(character_data.get("personality", [])),
        "voice_clues": _as_list(character_data.get("voice_clues", [])),
        "relationships": _as_list(character_data.get("relationships", [])),
        "evidence": character_data.get("evidence", []),
        "sample_lines": _as_list(character_data.get("sample_lines", [])),
    }
    ref.setdefault("observations", []).append(observation)
    ref["updated_at"] = int(time.time())
    _atomic_json_write(ref, _character_ref_path(ref_dir, speaker))
    return ref


class VoiceConfigSaver:
    """Loads voice_config.json and saves only the speakers this run changed, and of these none whose voice the user
    changed since this run read or wrote it.

    A persona run takes minutes to hours, and the user can choose voices in the Voices tab meanwhile. `kept` has the
    speakers whose new voice or alias was not saved because of that.
    """

    # CLAUDE CODE: Seconds to wait before each new read of a file that exists but
    # cannot be read (another process may be replacing or copying it).
    READ_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8)

    def __init__(self, path):
        self.path = path
        self._saved = {}
        self.kept = set()

    def _read(self):
        """The file's content, {} when it does not exist yet.

        Raises RuntimeError when it exists but stays unreadable: saving from {}
        would drop every speaker this run did not change."""
        for delay in self.READ_RETRY_DELAYS + (None,):
            try:
                return read_voices(self.path)
            except (OSError, ProjectFileError) as e:
                if delay is None:
                    raise RuntimeError(f"{self.path} cannot be read ({e}); not saving over it") from e
                time.sleep(delay)

    def load(self):
        data = self._read()
        self._saved = copy.deepcopy(data)
        return data

    def keep_changed(self, voice_config, speaker, current=None):
        """True when the user changed the voice of `speaker` since: `voice_config` gets it then instead of the one
        of this run. `current`: the content of the file."""
        current = self._read() if current is None else current
        if current.get(speaker) == self._saved.get(speaker):
            return False
        for voices in (voice_config, self._saved):
            voices.pop(speaker, None)
            if speaker in current:
                voices[speaker] = copy.deepcopy(current[speaker])
        self.kept.add(speaker)
        print(f"The voice of {speaker} was changed during this run and stays: this run gives {speaker} no voice and no alias.")
        return True

    def save(self, voice_config):
        with file_lock(self.path):      # the app saves the voices of the Voices tab during a run
            current = self._read()
            for speaker, entry in list(voice_config.items()):
                if self._saved.get(speaker) != entry and not self.keep_changed(voice_config, speaker, current):
                    current[speaker] = copy.deepcopy(entry)
                    self._saved[speaker] = copy.deepcopy(entry)
            _atomic_json_write(current, self.path)


def _guide_facts(guide, speaker):
    """What the whole-book character guide says about `speaker`, or None."""
    entry = (guide or {}).get(speaker)
    if not entry:
        return None
    return {k: entry[k] for k in ("gender", "also_called", "about") if entry.get(k)}


def _persona_owners(labels, voice_config, guide):
    """{label: the speaker whose persona gets what the script tells of `label`}: itself, or the speaker
    it is an alias of as another spelling or form of that name (same_spelling_aliases, guide_aliases).
    Any other alias can be another person with the same voice."""
    from character_guide import guide_label_for
    entries = list((guide or {}).values())

    def same_person(label, alias, source):
        return spelling_key(alias) == spelling_key(label) or guide_label_for(label, entries) == alias or (
            source == "guide" and bool(name_matches(label, [alias]) or name_matches(alias, [label])))

    def owner(label, seen=()):
        entry = voice_config.get(label) or {}
        alias = entry.get("alias_of")
        if alias and alias not in (*seen, label) and same_person(label, alias, entry.get("alias_source")):
            return owner(alias, (*seen, label))
        return label
    return {label: owner(label) for label in labels}


def _speaker_of_reply(name, owners):
    """(the speaker that a name in an LLM's reply stands for, None), or (None, the speakers that it only
    may stand for). `owners`: _persona_owners. Only a label spelled the same counts: the Holmes of a reply
    can be somebody who does not speak, and not MRS. HOLMES."""
    def speakers(labels):
        return list(dict.fromkeys(owners[label] for label in labels))
    same = speakers(same_spelling(name, owners))
    return (same[0], None) if len(same) == 1 else (None, speakers(name_matches(name, owners)))


def _build_batch_discovery_prompt(batch_start, batch, allowed_speakers, guide=None):
    lines = []
    for offset, entry in enumerate(batch):
        speaker = get_speaker(entry)
        text = _entry_text(entry)
        if not speaker and not text:
            continue
        lines.append(f"[{batch_start + offset}] {speaker}: {text}")

    allowed = "\n".join(f"- {name}" for name in allowed_speakers) if allowed_speakers else "(none)"
    batch_text = "\n".join(lines)
    known = [guide[name] for name in allowed_speakers if name in (guide or {})]
    guide_text = ""
    if known:
        from character_guide import format_guide_for_chunk
        guide_text = ("Character guide built from the whole book (confirmed facts; other names the text uses "
                      "for each label):\n" + format_guide_for_chunk(known) + "\n\n")
    return (
        "You are building character reference files for an audiobook voice generator.\n"
        "Read this batch of script entries and do only two things:\n"
        "1. discover which characters/speakers are present from the allowed labels;\n"
        "2. describe observed character features, personality, and voice-relevant clues.\n\n"
        "The ONLY valid character keys are listed below. Do not invent new names.\n"
        "Return ONLY one JSON object where each key is EXACTLY one of the allowed labels:\n"
        "{\n"
        "  \"SPEAKER_LABEL\": {\n"
        "    \"aliases\": [\"optional alternate names\"],\n"
        "    \"features\": [\"physical/social/role facts supported by this batch\"],\n"
        "    \"personality\": [\"personality traits supported by this batch\"],\n"
        "    \"voice_clues\": [\"age, gender, timbre, pace, tone, delivery clues\"],\n"
        "    \"relationships\": [\"relationships to other characters if explicit\"],\n"
        "    \"evidence\": [12, 15],\n"
        "    \"sample_lines\": [12, 15]\n"
        "  }\n"
        "}\n"
        "evidence: the numbers in [brackets] of the entries that support these facts.\n"
        "sample_lines: the numbers of entries spoken by this character that show their usual voice.\n"
        "Give numbers only, never quoted text: the text is copied from the script.\n\n"
        f"Allowed speaker labels:\n{allowed}\n\n"
        f"{guide_text}"
        f"Script batch:\n{batch_text}"
    )


def _fallback_batch_characters(batch_start, batch):
    by_speaker = {}
    for offset, entry in enumerate(batch):
        speaker = get_speaker(entry)
        text = _entry_text(entry)
        if not speaker:
            continue
        data = by_speaker.setdefault(speaker, {
            "name": speaker,
            "aliases": [],
            "features": [],
            "personality": [],
            "voice_clues": [],
            "relationships": [],
            "evidence": [],
            "sample_lines": [],
        })
        if text and len(data["sample_lines"]) < 3:
            data["sample_lines"].append(batch_start + offset)
        if text and len(data["evidence"]) < 3:
            data["evidence"].append(batch_start + offset)
    return list(by_speaker.values())


# CLAUDE CODE: Longest evidence quote kept in a character reference file.
EVIDENCE_QUOTE_MAX_CHARS = 240


def _copy_batch_entries(character, speaker, batch_start, batch, owners):
    """Replace the entry numbers in a discovery reply's evidence and sample_lines with
    the text of those entries, so a reference file holds only the book's own words.
    Numbers outside the batch are dropped, and so are sample lines another speaker says
    (`owners`: _persona_owners).
    A quote instead of a number stands for the first entry that has its words."""
    texts = [" " + " ".join(_text_words(_entry_text(entry))) + " " for entry in batch]

    def quoted_entry(quote):
        needle = " " + " ".join(_text_words(quote)) + " "
        return next((batch_start + k for k, text in enumerate(texts) if needle.strip() and needle in text), None)

    def entries(values):
        found = []
        for value in values if isinstance(values, list) else [values]:
            if isinstance(value, dict):
                value = value.get("entry_index", value.get("quote"))
            if isinstance(value, str):
                value = int(value) if value.strip().isdigit() else quoted_entry(value)
            if (isinstance(value, int) and not isinstance(value, bool)
                    and batch_start <= value < batch_start + len(batch) and value not in found
                    and _entry_text(batch[value - batch_start])):
                found.append(value)
        return [(number, batch[number - batch_start]) for number in found]

    character["evidence"] = [{"entry_index": number, "quote": _entry_text(entry)[:EVIDENCE_QUOTE_MAX_CHARS]}
                             for number, entry in entries(character.get("evidence"))]
    character["sample_lines"] = [_entry_text(entry) for _, entry in entries(character.get("sample_lines"))
                                 if owners.get(get_speaker(entry)) == speaker]


def _compile_character_prompt(character_ref, prompt_template=None, guide_facts=None):
    compact = {
        "name": character_ref.get("name", ""),
        "character_guide": guide_facts or {},
        "aliases": character_ref.get("aliases", [])[:20],
        "features": character_ref.get("features", [])[:80],
        "personality": character_ref.get("personality", [])[:80],
        "voice_clues": character_ref.get("voice_clues", [])[:80],
        "relationships": character_ref.get("relationships", [])[:60],
        "sample_lines": character_ref.get("sample_lines", [])[:30],
        "observations": character_ref.get("observations", [])[-30:],
    }
    if prompt_template:
        return prompt_template.format(character_ref=_fit_reference(compact))
    return (
        "You are compiling an audiobook character reference into a final TTS voice persona.\n"
        "Use only supported observations. The final description should be practical for voice design.\n"
        "Return ONLY one JSON object with keys:\n"
        "- description: 2-4 sentences covering apparent age/gender if inferable, timbre, pace, emotional baseline, personality, and delivery guidance.\n"
        "- voice_traits: one short sentence with only the stable voice: gender, age, pitch, timbre, pace. No emotions or moods.\n"
        "- ref_text: 260-340 characters copied word for word from one or more neighbouring sample lines of the character, in their calm, usual tone.\n\n"
        f"Character reference:\n{_fit_reference(compact)}"
    )


def _fallback_description(character_ref):
    name = character_ref.get("name", "Character")
    parts = []
    for key in ("voice_clues", "personality", "features"):
        parts.extend(character_ref.get(key, [])[:5])
    description = f"{name} has a clear, natural audiobook voice."
    if parts:
        description = f"{name} should sound like: " + "; ".join(parts[:10]) + "."
    return description


# CLAUDE CODE: The reference text of a narrator with a set description who has no line with text.
_LAST_REF_TEXT = {"English": "{speaker} speaks in a clear, natural voice.",
                  "Russian": "{speaker} говорит ясным, естественным голосом."}


def shorten_ref_text(text, max_chars):
    """Whole leading sentences of `text` within max_chars; if the first sentence
    alone is too long, it is cut at the last comma or space before max_chars."""
    text = " ".join(str(text or "").split())
    if len(text) <= max_chars:
        return text
    kept = ""
    for sentence in re.split(r"(?<=[.!?\u2026])\s+", text):
        candidate = f"{kept} {sentence}".strip()
        if len(candidate) > max_chars:
            break
        kept = candidate
    if kept:
        return kept
    cut = text[:max_chars]
    for sep in (", ", "; ", " "):
        index = cut.rfind(sep)
        if index >= max_chars // 2:
            return cut[:index]
    return cut


# CLAUDE CODE: A take matching ref_text this well is used without trying more.
REF_MATCH_GOOD = 0.97
# Below this the clip may say something other than ref_text, or TinyASR did not
# understand it (an accent or a lisp spelled out in the book). The best take is
# still used, and the Voices tab asks the user to choose take and text (Fix).
REF_MATCH_MIN = 0.8
# Clip length preferred among takes that match their text equally well.
REF_TARGET_SECONDS = 30.0
# Folder (under designed_voices/) for the takes of a voice whose text check is open.
REF_TAKES_DIR = "takes"


def text_digest(description: str, ref_text: str) -> str:
    """What a voice was made from, as the user or the model wrote it; a voice keeps it as `text_digest`."""
    return hashlib.sha256(json.dumps([description, ref_text], ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _remove_files(paths):
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


def _design_reference(engine, description, ref_text, route, takes=1, log=print):
    """Design up to `takes` reference clips and return (wav_path, ref_text, check) of the best.

    `route` is that of clone voices (routing.clone_route). The text, in its language, is cut to
    REF_TEXT_MAX_CHARS. Each take is trimmed of silent edges and must be a clip that the
    route's engine can use (a too-long take shortens the text for the next one). Takes
    are transcribed; one without speech is dropped. The take
    whose transcript matches its text best wins, then the one closest to
    REF_TARGET_SECONDS.

    check is None when the winner matches at least REF_MATCH_MIN, and the other
    takes are deleted. Otherwise it is {"takes": [{"path", "match", "heard",
    "text"}, ...]} with every take that has speech, best first; their files are
    kept for the Fix window.
    """
    from ref_check import reference_problems, text_match, transcribe, trim_silent_edges
    from utils import audio_duration_seconds

    max_seconds, language = route.max_ref_seconds, route.language
    ref_text = shorten_ref_text(ref_text, REF_TEXT_MAX_CHARS)
    candidates, rejected, made, too_long = [], [], [], 0
    try:
        for take in range(1, max(1, int(takes)) + 1):
            wav_path, _ = engine.generate_voice_design(description=description, sample_text=ref_text)
            made.append(wav_path)
            trim_silent_edges(wav_path)
            seconds = audio_duration_seconds(wav_path)
            if max_seconds is not None and seconds > max_seconds:
                log(f"Take {take}: {seconds:.1f}s, over the {max_seconds:.0f}s limit; the next take uses a shorter text.")
                rejected.append(wav_path)
                too_long += 1
                ref_text = shorten_ref_text(ref_text, int(len(ref_text) * max_seconds / seconds * REF_LENGTH_MARGIN))
                continue
            problems = reference_problems(wav_path, ref_text, route)
            if problems:
                log(f"Take {take}: {'; '.join(problems)}.")
                rejected.append(wav_path)
                continue
            heard = " ".join(str(transcribe(wav_path, config_store.LANGUAGE_CODES[language]) or "").split())
            if not heard:
                log(f"Take {take}: {seconds:.1f}s, no speech heard.")
                rejected.append(wav_path)
                continue
            score = text_match(ref_text, heard, language)
            log(f"Take {take}: {seconds:.1f}s, text match {score:.0%}. Heard: {heard}")
            candidates.append({"path": wav_path, "match": score, "heard": heard, "text": ref_text, "seconds": seconds})
            if score >= REF_MATCH_GOOD:
                break
    except Exception:
        _remove_files(made)
        raise
    if not candidates:
        _remove_files(rejected)
        if too_long and too_long == len(rejected):
            raise RuntimeError(f"every take was over the {max_seconds:.0f}s reference limit")
        raise RuntimeError("no speech in any take within the length limit")
    candidates.sort(key=lambda c: (c["match"], -abs(c["seconds"] - REF_TARGET_SECONDS)), reverse=True)
    best = candidates[0]
    check = None
    if best["match"] >= REF_MATCH_MIN:
        rejected += [c["path"] for c in candidates[1:]]
    else:
        check = {"takes": [{k: c[k] for k in ("path", "match", "heard", "text")} for c in candidates]}
        log(f"The best take matches its text only {best['match']:.0%} (speech recognition may not understand this voice). "
              "It is used with the script text; listen to the takes and choose with Fix in the Voices tab.")
    _remove_files(rejected)
    return best["path"], best["text"], check


def _reference_clip(root, engine, speaker, description, ref_text, route, takes=1, log=print):
    """(the settings of a clone voice with a new, checked reference clip among the designed voices, the files made for
    it, the take that the clip is a copy of). Raises what the design raises; no file is left then."""
    digest = text_digest(description, ref_text)
    made, previews = [], []
    try:
        wav_path, ref_text, check = _design_reference(engine, description, ref_text, route, takes, log)
        previews = [wav_path, *(take["path"] for take in (check["takes"] if check else ()))]
        clip = voice_assets.add_clip(root, voice_assets.DESIGNED, sanitize_filename(speaker), wav_path)
        made.append(clip)
        saved = []
        for take in check["takes"] if check else ():
            audio = voice_assets.add_clip(root, f"{voice_assets.DESIGNED}/{REF_TAKES_DIR}", sanitize_filename(speaker),
                                          take["path"])
            made.append(audio)
            saved.append({"audio": audio, "match": round(take["match"], 3), "heard": take["heard"], "text": take["text"]})
    except Exception:
        for path in made:
            voice_assets.delete_if_unused(root, path)
        _remove_files(previews)
        raise
    _remove_files(take["path"] for take in (check["takes"] if check else ()))
    fields = {"ref_audio": clip, "ref_text": ref_text, "ref_language": route.language, "text_digest": digest}
    if saved:
        fields["ref_check"] = {"ref_audio": clip, "takes": saved}
    return fields, made, wav_path


def design_clip(root, engine, speaker, persona, config, log=print) -> dict:
    """A checked reference clip of `persona` ({"description", "voice_traits", "ref_text"}) among the designed voices,
    and the fields of a clone voice with it; "ref_check" only while its text check is open. Raises RuntimeError with the
    reason; no file is left then."""
    try:
        fields, _, take = _reference_clip(root, engine, speaker, persona["description"], persona["ref_text"],
                                          routing.clone_route(config), config["generation"]["persona_voice_takes"], log)
    except JobCancelled:
        raise
    except Exception as e:
        raise RuntimeError(str(e)) from e
    _remove_files([take])
    return {"type": "clone", **fields, "description": persona["description"],
            "character_style": persona["voice_traits"], "seed": -1, "ref_designer": persona_stages.designer(config),
            "ref_design": persona_stages.design_fingerprint(persona, config)}


def _put_in_library(root, speaker, clip, **fields):
    """Give the speaker's new persona clip its entry in the library of designed voices, instead of the entries
    that persona generation made for this speaker of this book before and whose clip no voice has any more. The
    other entries stay, also under the speaker's name: those that the user saved in the Designer have no mark, and
    all projects share the library, so that of another book's NARRATOR can be here too. Returns the clips of the
    entries that went. Call it when the voice is saved."""
    mark = voice_assets.persona_mark(root, speaker)
    with voice_assets.changed_library(root, voice_assets.DESIGNED) as library:
        users = voice_assets.references(root)

        def replaced(entry):
            path = voice_assets.clip_key(root, voice_assets.library_clip(voice_assets.DESIGNED, entry))
            return voice_assets.has_mark(entry, mark) and not any(user.startswith("voice:") for user in users.get(path, ()))

        gone = [entry for entry in library if replaced(entry)]
        library[:] = [entry for entry in library if entry not in gone]
        library.append(voice_assets.library_entry(clip, **{**fields, **mark}))
    return [voice_assets.library_clip(voice_assets.DESIGNED, entry) for entry in gone]


def resolve_ref_check(root, voice_config, speaker, take, use, save):
    """Apply the choice made in the Fix window: take (index into the check's takes)
    becomes the speaker's reference clip, with its script text (use="script") or
    what TinyASR heard (use="heard") as the reference text. Other voices with the old
    clip keep it, with their text and their check. save() writes voice_config. Raises
    ValueError when the speaker has no open check, its clip changed since, or the
    choice is invalid."""
    entry = voice_config.get(speaker) or {}
    check = entry.get("ref_check")
    if not check:
        raise ValueError(f"{speaker} has no text check to fix")
    old_clip = entry.get("ref_audio") or ""
    if voice_assets.clip_key(root, old_clip) != voice_assets.clip_key(root, check.get("ref_audio") or ""):
        raise ValueError(f"{speaker} uses another clip now; its text check no longer applies")
    takes = check.get("takes") or []
    if not 0 <= take < len(takes):
        raise ValueError(f"take {take + 1} does not exist")
    if use not in ("script", "heard"):
        raise ValueError('use must be "script" or "heard"')
    # Before any change: a library that cannot be used refuses the fix.
    listed = next((e for e in voice_assets.read_library(root, voice_assets.DESIGNED) if e.get("persona") and e.get("source_id")
                   and voice_assets.clip_key(root, voice_assets.library_clip(voice_assets.DESIGNED, e))
                   == voice_assets.clip_key(root, old_clip)), None)
    chosen = takes[take]
    text = chosen["text"] if use == "script" else chosen["heard"]
    released = voice_assets.voice_files(entry)
    ref_path = os.path.join(root, old_clip)
    take_path = os.path.join(root, chosen["audio"])
    # CLAUDE CODE: The take already in use (the same audio) is not copied.
    new_clip = None
    if not (os.path.exists(ref_path) and filecmp.cmp(take_path, ref_path, shallow=False)):
        new_clip = voice_assets.add_clip(root, voice_assets.DESIGNED, sanitize_filename(speaker), take_path)
        entry["ref_audio"] = new_clip
    entry["ref_text"] = text
    del entry["ref_check"]
    try:
        save()
    except Exception:
        if new_clip:
            voice_assets.delete_if_unused(root, new_clip)
        raise
    if listed and new_clip:
        own = voice_assets.has_mark(listed, voice_assets.persona_mark(root, speaker))
        released += _put_in_library(root, speaker, new_clip,
                                    **{**listed, "name": listed.get("name") if own else speaker, "sample_text": text})
    elif listed and voice_assets.has_mark(listed, voice_assets.persona_mark(root, speaker)):
        with voice_assets.changed_library(root, voice_assets.DESIGNED) as library:
            next(e for e in library if e["id"] == listed["id"])["sample_text"] = text
    for path in released:
        voice_assets.delete_if_unused(root, path)


def _save_generated_preview(root, engine, voice_config, speaker, description, ref_text, design_opts,
                            voice_traits="", made_from=None, *, save):
    """Design a reference clip for `speaker` and make it the speaker's clone voice.

    The clip gets a file of its own and is checked before the voice changes.
    save() writes voice_config; only then the library of designed voices changes
    and the old clip goes, when nothing else uses it. When save() puts another voice into
    voice_config, which the user chose meanwhile, the new clip goes. Returns False when no usable
    clip was made: nothing has changed then. `made_from`: more settings of the voice,
    which say what it was made from.

    The full description only designs the clip. character_style, which local
    Qwen clones add to every line's instruct, gets only the stable voice_traits,
    so a mood in the description does not compete with each line's own emotion.
    """
    voice_entry = dict(voice_config.get(speaker) or {})
    try:
        fields, made, _ = _reference_clip(root, engine, speaker, description, ref_text, **design_opts)
    except Exception as e:
        print(f"Error generating voice preview for {speaker}: {e}")
        return False
    clip, ref_text, language = fields["ref_audio"], fields["ref_text"], fields["ref_language"]

    # CLAUDE CODE: Never a clip in clone_voices/: that is the user's own recording, also when it was put there by
    # hand and no library entry names it.
    released = [path for path in voice_assets.voice_files(voice_entry)
                if voice_assets.clip_key(root, path).startswith(f"{voice_assets.DESIGNED}/")]
    voice_entry.pop("ref_check", None)
    voice_entry.update({
        "type": "clone",
        **fields,
        "description": description,
        "character_style": voice_traits,
        "seed": -1,
        **(made_from or {})
    })
    old_type = (voice_config.get(speaker) or {}).get("type")
    voice_config[speaker] = voice_entry
    save()
    if voice_config.get(speaker) is not voice_entry:
        for path in made:
            voice_assets.delete_if_unused(root, path)
        return True
    if routing.refused_type(old_type):
        print(f"{speaker} had a voice of the type {old_type}, which is not available in this release: the new voice "
              "replaces it. The backup made before this run has the old one.")
    try:
        released += _put_in_library(root, speaker, clip, name=speaker, description=description, sample_text=ref_text,
                                    language=language)
    except (ProjectFileError, OSError) as e:
        print(f"Warning: the voice of {speaker} is not in the library of designed voices: {e}")
    for path in released:
        voice_assets.delete_if_unused(root, path)
    print(f"Persona generated and preview saved for {speaker}: {os.path.join(root, clip)}")
    return True


def _given_persona(speaker, description, lines, language):
    """The persona of a speaker whose description is set in the settings: the LLM is not asked."""
    return {"description": description, "voice_traits": "",
            "ref_text": pick_ref_text(lines) or _LAST_REF_TEXT[language].format(speaker=speaker)}


def _compile_persona(speaker, lines, narrator_context, advanced, client, model_name, root, max_tokens, prompts, guide):
    """The persona that the LLM makes of `speaker`: from its reference file when `advanced`, else from a few lines."""
    print(f"Compiling persona for: {speaker} ({len(lines)} lines)")
    system, user, from_reference = prompts
    if advanced:
        return compile_from_reference(speaker, lines, client, model_name, root, max_tokens, system, from_reference, guide)
    return compile_from_samples(speaker, lines, narrator_context, client, model_name, max_tokens, system, user, guide)


def _discover(progress, digest, guide, config, speakers, batch_size, script, samples, voice_config, client, root,
              checkpoint):
    """Write the reference files of those of `speakers` that have none for these lines and settings."""
    fingerprint = persona_stages.discovery_fingerprint(digest, guide, config)
    if persona_stages.start_discovery(progress, fingerprint, speakers, max(1, int(batch_size or 40))):
        discover_characters(script, samples, voice_config, client, config["llm"]["model_name"], root,
                            progress["discovery"], checkpoint, config["generation"]["max_tokens"], guide)
        checkpoint()


def _taken_over(progress, fingerprint):
    """(the checkpoint that a run with this compile fingerprint works on, whether it replaces that of another run)."""
    if progress.get("fingerprint") == fingerprint:
        return progress, False
    if progress:
        print("The lines, the character guide, the model, the prompts or the language changed since the last run: "
              "the personas are compiled again.")
    # What the reference files are made from can be the same: start_discovery decides it.
    return {**persona_stages.new_progress(fingerprint), "discovery": progress.get("discovery", {})}, bool(progress)


class _Checkpoint:
    """persona_progress.json of a run, and persona_lines.json before it. What an earlier run made with other settings
    or lines (`replaces`) stays until this run has something of its own, so a mistyped model name, a stopped LLM server
    or an edit that is undone does not lose it."""

    def __init__(self, root, lines, lines_current, progress, replaces):
        self.root, self.lines, self.progress, self.replaces = root, lines, progress, replaces
        self.lines_saved = lines_current

    def save(self, done=True):
        """`done`: this run has the first answer of the LLM, or a voice that needed none."""
        if self.replaces and not done:
            return
        self.replaces = False
        if not self.lines_saved:
            _atomic_json_write(self.lines, os.path.join(self.root, persona_stages.LINES_FILE))
            self.lines_saved = True
        _atomic_json_write(self.progress, os.path.join(self.root, persona_stages.PROGRESS_FILE))


def describe_speakers(root, config, args, lines, lines_current, samples, narrator_context, client, prompts,
                      voice_saver, voice_config, guide, narration, progress, fingerprint):
    """--describe: write the entries of voice_descriptions.json, with the LLM only. No voice is made or changed; only a
    speaker that is another name of one that speaks gets an alias. Exits 1 when a speaker got no description."""
    def aliased(speaker):
        return (voice_config.get(speaker) or {}).get("alias_of")

    named = {s.strip() for s in args.speakers.split(",") if s.strip()}
    speakers = [s for s in samples if (not named or s in named) and not aliased(s)]
    # CLAUDE CODE: What the user writes during the run differs from this. The text model opens for minutes between the
    # request and this process, so a run that replaces texts compares with the backup that the request made.
    before = read_or_exit(voice_descriptions.read, root)
    if args.backup:
        before = read_or_exit(voice_descriptions.read, read_or_exit(project_store.saved_files, root, args.backup))
    if narration["mode"] == "single":
        speakers = [s for s in speakers if persona_stages.given_description(s, config, narration)]
    else:
        new = [s for s in speakers if s not in before and not routing.chosen_voice(s, voice_config)]
        left, _ = persona_stages.apply_guide_aliases(new, list(samples), voice_config, guide)
        persona_stages.report_same_person_candidates(left, list(samples), guide)
        persona_stages.apply_same_spelling_aliases(left, list(dict.fromkeys([*voice_config, *samples])), voice_config)
        if any(map(aliased, new)):
            voice_saver.save(voice_config)
            speakers = [s for s in speakers if not aliased(s)]
    todo = speakers if args.anew else [s for s in speakers if s not in before]
    if not todo:
        print("No speakers to describe.")
        return

    progress, replaces = _taken_over(progress, fingerprint)
    record = _Checkpoint(root, lines, lines_current, progress, replaces)
    ready = {} if args.anew else persona_stages.ready_personas(progress, None)
    to_compile = [s for s in todo if s not in ready and not persona_stages.given_description(s, config, narration)]
    progress["speakers"] = list(dict.fromkeys([*progress["speakers"], *todo]))
    progress["voiced"] = [s for s in progress["voiced"] if s not in to_compile]
    record.save(done=False)

    failed, done = [], 0
    report_progress("descriptions", done, len(todo))
    try:
        if args.advanced and to_compile:
            _discover(progress, lines["digest"], guide, config, to_compile, args.batch_size, lines["lines"], samples,
                      voice_config, client, root, record.save)
        for speaker in todo:
            try:
                given = persona_stages.given_description(speaker, config, narration)
                if given:
                    persona = _given_persona(speaker, given, samples[speaker], config["language"])
                elif speaker in to_compile:
                    persona = progress["compiled"][speaker] = _compile_persona(
                        speaker, samples[speaker], narrator_context[speaker], args.advanced, client,
                        config["llm"]["model_name"], root, config["generation"]["max_tokens"], prompts, guide)
                    record.save()
                    time.sleep(0.5)
                else:
                    persona = ready[speaker]
                with voice_descriptions.changed(root) as entries:
                    if entries.get(speaker) != before.get(speaker):
                        print(f"The text of {speaker} was edited during this run and stays.")
                    else:
                        entries[speaker] = voice_descriptions.by_model(persona)
                done += 1
                report_progress("descriptions", done, len(todo))
            except (LLMUnavailableError, ProjectFileError, OSError):
                raise       # the LLM, the descriptions or the checkpoint: the other speakers would fail too
            except Exception as e:
                failed.append(speaker)
                print(f"No description for {speaker}: {e}")
    except LLMUnavailableError as e:
        record.save(done=False)
        print(f"\nError: LLM API unavailable: {e}")
        print("The personas of the last run are kept." if record.replaces else
              "Progress is saved; describe the voices again to go on.")
        sys.exit(1)
    if failed:
        print(f"Error: {len(failed)} speaker(s) have no description: {', '.join(failed)}.")
        sys.exit(1)


def discover_characters(script, samples, voice_config, client, model_name, root, discovery, checkpoint, max_tokens,
                        guide=None):
    """Write the reference files of the speakers discovery["speakers"] (persona_stages.start_discovery) from what
    the LLM says about them in each batch of the script, from the first batch that is not done."""
    selected_speakers = discovery["speakers"]
    ref_dir = os.path.join(root, voice_assets.PERSONA_REFS)
    os.makedirs(ref_dir, exist_ok=True)

    owners = _persona_owners(dict.fromkeys([*samples, *selected_speakers]), voice_config, guide)
    left_out = set()
    batches = list(_batch_entries(script, discovery["batch_size"]))
    print(f"Writing per-character reference files to: {ref_dir}")
    print(f"Processing {len(script)} script entries in {len(batches)} batches of up to {discovery['batch_size']}")

    for batch_number, (batch_start, batch) in enumerate(batches, start=1):
        # CLAUDE CODE: Reference files are appended to per batch, so a resumed
        # run must skip finished batches or their observations would be added twice.
        if batch_number <= discovery["batches_done"]:
            continue
        prompt = _build_batch_discovery_prompt(batch_start, batch, selected_speakers, guide)
        print(f"Advanced discovery batch {batch_number}/{len(batches)} ({len(batch)} entries)")
        try:
            response = _chat(
                client,
                model=model_name,
                messages=[
                    {"role": "system", "content": "You produce concise JSON only."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.2,
                max_tokens=max_tokens,
            )
            raw_content = response.choices[0].message.content.strip()
            parsed = extract_json_object(raw_content)
            characters = []
            if isinstance(parsed, dict):
                if "characters" in parsed and isinstance(parsed["characters"], list):
                    characters = parsed["characters"]
                else:
                    for key, val in parsed.items():
                        if isinstance(val, dict):
                            val["name"] = key
                            characters.append(val)
            if not characters:
                print(f"Warning: discovery batch {batch_number} returned no parseable characters; using speaker fallback.")
                print(f"  LLM response (first 500 chars): {raw_content[:500]}")
                characters = _fallback_batch_characters(batch_start, batch)
        except LLMUnavailableError:
            raise
        except Exception as e:
            print(f"Warning: discovery batch {batch_number} failed: {e}; using speaker fallback.")
            characters = _fallback_batch_characters(batch_start, batch)

        # CLAUDE CODE: Discovery appends to the reference files batch by batch, so a run that starts from batch 1
        # must not build on those of an earlier run. They go only when the LLM has answered, and after the
        # checkpoint that names them as done.
        if batch_number == 1:
            checkpoint()
            for speaker in selected_speakers:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(_character_ref_path(ref_dir, speaker))

        for character in characters:
            if not isinstance(character, dict):
                continue
            speaker = str(character.get("name") or character.get("speaker") or character.get("speaker_label") or "").strip()
            if not speaker:
                continue

            label, similar = _speaker_of_reply(speaker, owners)
            if not label and spelling_key(speaker) not in left_out:
                left_out.add(spelling_key(speaker))
                print((f"Check: {speaker} may be {' or '.join(similar)} (a name of the LLM's reply)" if similar
                       else f"{speaker} is no speaker of the script (a name of the LLM's reply)")
                      + f"; what the reply says about {speaker} is left out.")
            if label not in selected_speakers:
                continue

            character["name"] = label
            _copy_batch_entries(character, label, batch_start, batch, owners)
            _append_character_ref(ref_dir, label, batch_number, character)

        discovery["batches_done"] = batch_number
        checkpoint()
        report_progress("discovery", batch_number, len(batches))

    # CLAUDE CODE: In one step with the next checkpoint: without it the run goes on from the last batch.
    discovery.update(done=[*discovery["done"], *selected_speakers], speakers=[], batches_done=0)


def _persona_from_reply(text, speaker, fallback):
    """{"description", "voice_traits", "ref_text"} from the LLM's reply `text`; `fallback` (a reference file) gives
    the description when the reply has none. The reference text is what the LLM copied from the book, as it is;
    raises ValueError for a reply without one."""
    parsed = extract_json_object(text) or {}
    description, voice_traits, ref_text = (" ".join(str(parsed.get(key) or "").split())
                                           for key in ("description", "voice_traits", "ref_text"))
    if not ref_text:
        raise ValueError(f"the LLM returned no ref_text. Response preview:\n{text[:300]}")
    persona = {"description": description, "voice_traits": voice_traits, "ref_text": ref_text}
    if not description:
        print(f"Warning: LLM did not return a description for {speaker}. Response preview:\n{text[:300]}")
        persona.update(description=_fallback_description(fallback), fallback=True)
    return persona


def compile_from_reference(speaker, lines, client, model_name, root, max_tokens, system_prompt, advanced_prompt,
                           guide=None):
    """The persona (_persona_from_reply) that the LLM makes of the speaker's reference file (discover_characters)."""
    ref_dir = os.path.join(root, voice_assets.PERSONA_REFS)
    ref = _load_character_ref(ref_dir, speaker)
    if not ref.get("sample_lines"):
        ref["sample_lines"] = [line for line in lines[:8] if line]
        _atomic_json_write(ref, _character_ref_path(ref_dir, speaker))
    text = _reply(client, model_name, system_prompt, _compile_character_prompt(
        ref, advanced_prompt, _guide_facts(guide, speaker)), 0.25, max_tokens)
    return _persona_from_reply(text, speaker, ref)


def compile_from_samples(speaker, lines, narrator_context, client, model_name, max_tokens, system_prompt,
                         user_prompt, guide=None):
    """The persona (_persona_from_reply) that the LLM makes of a few of the speaker's lines and the narration near them."""
    context = "\n".join(narrator_context) if narrator_context else "(No nearby narrator intro lines found.)"
    facts = _guide_facts(guide, speaker)
    if facts:
        context = "Character guide (whole book): " + json.dumps(facts, ensure_ascii=False) + "\n" + context
    text = _reply(client, model_name, system_prompt, user_prompt.format(
        speaker=speaker,
        narrator_context=context,
        sample_lines="\n".join(lines[:8]),
    ), 0.3, max_tokens)
    return _persona_from_reply(text, speaker, {"name": speaker, "sample_lines": lines})


def _reply(client, model_name, system_prompt, user_prompt, temperature, max_tokens):
    response = _chat(client, model=model_name, temperature=temperature, max_tokens=max_tokens, messages=[
        {"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}])
    return response.choices[0].message.content.strip()


def llm_aliases(speakers, samples, narrator_context, voice_config, client, model_name, guide=None):
    """--alias-check: {speaker: the label of the script or the voices that the LLM says is the same person}."""
    print(f"Running one-shot batch alias resolution for {len(speakers)} candidates...")
    aliases, remaining_speakers = {}, list(speakers)
    # Split remaining speakers into chunks of 25 to prevent context/output token exhaustion
    chunk_size = 25
    batch_mapping = {}

    for idx in range(0, len(remaining_speakers), chunk_size):
        chunk = remaining_speakers[idx:idx + chunk_size]
        speakers_info = {}
        for speaker in chunk:
            speakers_info[speaker] = {
                "sample_lines": samples.get(speaker, []),
                "narrator_context": narrator_context.get(speaker, [])
            }
    
        # Use current configured names plus any previously resolved canonical names as existing references
        existing_configured = list(voice_config.keys()) + list(batch_mapping.values())
    
        print(f"Resolving alias batch {idx//chunk_size + 1} ({len(chunk)} speakers)...")
        chunk_mapping = _resolve_aliases_batch(client, model_name, speakers_info, existing_configured)
        batch_mapping.update(chunk_mapping)

    # Build case-insensitive normalized lookup mapping to survive LLM key casing changes
    normalized_mapping = {}
    for k, v in batch_mapping.items():
        if k and v:
            normalized_mapping[spelling_key(k)] = v

    owners = _persona_owners(dict.fromkeys([*voice_config, *remaining_speakers]), voice_config, guide)
    for speaker in remaining_speakers:
        resolved_name = normalized_mapping.get(spelling_key(speaker), speaker)
        if resolved_name != speaker:
            # LLM identified this as an alias!
            canonical_target, similar = _speaker_of_reply(resolved_name, owners)
            if similar:
                print(f"Check: {resolved_name} may be {' or '.join(similar)} (the LLM's name for {speaker}); "
                      f"{speaker} gets its own voice.")
            elif canonical_target and canonical_target != speaker:
                print(f"Batch LLM alias detected: {speaker} -> {canonical_target}")
                aliases[speaker] = canonical_target
            else:
                print(f"Batch LLM mapped '{speaker}' to '{resolved_name}' but couldn't resolve canonical spelling. Treating as new.")
    return aliases


def main():
    parser = argparse.ArgumentParser(description="Generate personas for speakers in annotated script")
    parser.add_argument("--new-only", action="store_true", help="Process only speakers without a voice that can be used")
    parser.add_argument("--alias-check", action="store_true", help="Use LLM + heuristics to decide alias_of vs truly new character")
    parser.add_argument("--advanced", action="store_true", help="Batch the full script into per-character reference files before compiling voice personas")
    parser.add_argument("--batch-size", type=int, default=40, help="Script entries per advanced discovery batch")
    parser.add_argument("--speakers", default="", help="Optional comma-separated speaker allowlist")
    parser.add_argument("--narration-window", type=int, default=4, help="How many preceding narrator lines to include as intro context")
    # CLAUDE CODE: Discovery needs only the LLM, so it can run with the LLM alone on
    # the GPU; its checkpoint stays, and the next run compiles the personas and
    # designs their voices (LLM and voice design server sharing the GPU).
    parser.add_argument("--discovery-only", action="store_true",
                        help="With --advanced: run only the discovery batches; the next run with the same "
                             "settings compiles the personas and designs their voices")
    # CLAUDE CODE: Compilation needs only the LLM too; the next run then designs the
    # voices with the voice design server alone (no LLM call).
    parser.add_argument("--compile-only", action="store_true",
                        help="With --advanced: run discovery and compile the personas, without voice design; "
                             "the next run with the same settings designs their voices without the LLM")
    parser.add_argument("--design-only", action="store_true",
                        help="With --advanced: design the voices of the compiled personas; an error when that "
                             "would need the LLM")
    parser.add_argument("--describe", action="store_true",
                        help="Only write how each voice should sound and what its sample says (voice_descriptions.json), "
                             "with the LLM; no voice is made")
    parser.add_argument("--anew", action="store_true",
                        help="With --describe: describe also the speakers that have a description")
    parser.add_argument("--backup", default="",
                        help="With --anew: the saved project that was made when the run was asked for; a description "
                             "that is another one than there was edited since and stays")
    args = parser.parse_args()
    voice_flags = [name for flag, name in ((args.discovery_only, "--discovery-only"), (args.compile_only, "--compile-only"),
                                           (args.design_only, "--design-only"), (args.new_only, "--new-only"),
                                           (args.alias_check, "--alias-check")) if flag]
    if args.describe and voice_flags:
        print(f"Error: --describe makes no voice: it goes without {voice_flags[0]}.")
        sys.exit(1)
    if args.anew and not args.describe:
        print("Error: --anew needs --describe.")
        sys.exit(1)
    if args.backup and not args.anew:
        print("Error: --backup needs --anew.")
        sys.exit(1)
    partial = [name for flag, name in ((args.discovery_only, "--discovery-only"), (args.compile_only, "--compile-only"),
                                       (args.design_only, "--design-only")) if flag]
    if partial and not args.advanced:
        print(f"Error: {partial[0]} needs --advanced.")
        sys.exit(1)
    if len(partial) > 1:
        print(f"Error: use either {' or '.join(partial)}.")
        sys.exit(1)
    stop_after = "discovery" if args.discovery_only else "compile" if args.compile_only else None

    root = data_dir()
    voice_config_path = os.path.join(root, "voice_config.json")
    config = read_or_exit(config_store.effective, config_path())
    read_or_exit(read_voices, voice_config_path)
    if not args.describe:       # a book with one narrator is described with the text of the settings
        read_or_exit(voice_assets.read_library, root, voice_assets.DESIGNED)
        multi_voice_or_exit(root)

    # CLAUDE CODE: The Editor's lines, so speakers relabelled there get voices.
    lines, lines_current = read_or_exit(persona_stages.run_lines, root, config)
    script = lines["lines"]
    if not script:
        print("Error: no script lines in chunks.json or annotated_script.json. Generate script first.")
        sys.exit(1)

    # Collect sample lines per speaker + first-appearance narrator context
    samples = {}
    first_index = {}
    for i, entry in enumerate(script):
        speaker = get_speaker(entry)
        if not speaker:
            continue
        samples.setdefault(speaker, []).append(_entry_text(entry))
        if speaker not in first_index:
            first_index[speaker] = i

    narrator_context = {}
    window = max(1, int(args.narration_window or 4))
    for speaker in samples.keys():
        narrator_context[speaker] = _collect_narrator_context(script, speaker, window)

    model_name = config["llm"]["model_name"]
    client = OpenAI(base_url=config["llm"]["base_url"], api_key=config["llm"]["api_key"])

    prompts = read_or_exit(config_store.stage_prompts, config, persona_prompts)

    # Load existing voice_config (preserve other fields)
    voice_saver = VoiceConfigSaver(voice_config_path)
    voice_config = voice_saver.load()

    guide = read_or_exit(persona_stages.guide_of, root, config)
    narration = read_or_exit(read_narration, root)
    fingerprint = persona_stages.compile_fingerprint(lines["digest"], guide, config, args.advanced, window)
    progress = read_or_exit(persona_stages.read_progress, root)
    if args.describe:
        describe_speakers(root, config, args, lines, lines_current, samples, narrator_context, client, prompts,
                          voice_saver, voice_config, guide, narration, progress, fingerprint)
        return

    # Disable compile_codec for persona previews: compilation overhead
    # outweighs benefit for single generations, and subprocess context
    # can trigger HIP kernel errors on ROCm.
    config["tts"]["compile_codec"] = False
    engine = TTSEngine(config)
    usable_progress = progress.get("fingerprint") == fingerprint
    named = {s.strip() for s in args.speakers.split(",") if s.strip()}
    aliased = {s for s, voice in voice_config.items() if voice.get("alias_of")}
    selected_speakers, renew = persona_stages.select_speakers(
        list(samples), voice_config, config, guide, progress["renew"] if usable_progress else None, named, args.new_only)
    new_aliases = {s for s, voice in voice_config.items() if voice.get("alias_of")} - aliased
    personas = persona_stages.ready_personas(progress, renew)

    def by_llm(speakers):
        return [s for s in speakers if not persona_stages.given_description(s, config, narration)]

    if args.design_only:
        stale = persona_stages.stale_reason(progress, personas, lines_current, fingerprint, by_llm(selected_speakers))
        if stale:
            print(f"Error: the compiled personas are stale ({stale}): compile again.")
            sys.exit(1)

    # CLAUDE CODE: Every speaker needs a designed reference clip, so a missing voice
    # design server stops the run before any LLM work.
    from audiocpp_design import DesignError
    try:
        if stop_after is None and selected_speakers:
            engine.check_voice_design()
    except DesignError as e:
        print(f"ERROR: {e}")
        sys.exit(1)

    progress, replaces = _taken_over(progress, fingerprint)
    if not usable_progress:
        personas = {}
    record = _Checkpoint(root, lines, lines_current, progress, replaces)

    def checkpoint(done=True):
        """`done`: this run has the first answer of the LLM, or a voice that needed none."""
        # CLAUDE CODE: voice_config is written first. If the process dies
        # between the two writes, the checkpoint lags behind and that speaker
        # is redone; it can never claim a speaker whose voice was not saved.
        # A run that designs no voices has no backup, so it leaves the voices and their aliases alone.
        if stop_after is None:
            voice_saver.save(voice_config)
        record.save(done)

    def skip(speaker):
        """The user gave the speaker another voice during this run: there is nothing left to do for it."""
        if renew is not None and speaker in renew["left"]:
            persona_stages.mark_renewed(renew, speaker, voice_config)
        progress["voiced"].append(speaker)
        checkpoint(done=False)

    if not selected_speakers:
        if stop_after:
            checkpoint(done=False)
        elif new_aliases:
            voice_saver.save(voice_config)
        print("No speakers to process.")
        return

    progress.update(voiced=[], renew=renew, compiled=personas)
    if personas:
        print(f"{len(personas)} persona(s) are compiled already")

    max_tokens = config["generation"]["max_tokens"]
    design_opts = {"takes": config["generation"]["persona_voice_takes"], "route": routing.clone_route(config)}

    failed = []
    # Generate Personas can leave out a named speaker whose old voice can still be used (--new-only).
    again = f"{'use Generate Selected' if named else 'run Generate Personas'} again"
    try:
        if args.alias_check and not args.advanced:
            # CLAUDE CODE: Aliases are decided against the voices as they were before this run. A resumed run
            # reuses them, because by then voice_config already holds the speakers finished earlier.
            if not (progress["aliases"] and set(selected_speakers) <= set(progress["aliases"]["checked"])):
                progress["aliases"] = {"checked": selected_speakers, "found": llm_aliases(
                    selected_speakers, samples, narrator_context, voice_config, client, model_name, guide)}
                checkpoint()
            found = progress["aliases"]["found"]
            for speaker in [s for s in selected_speakers if s in found]:
                voice_config[speaker] = {"seed": -1, **(voice_config.get(speaker) or {}), "alias_of": found[speaker]}
            selected_speakers = [s for s in selected_speakers if s not in found]
            if renew:
                renew["left"] = [s for s in renew["left"] if s not in found]
        progress["speakers"] = selected_speakers
        to_compile = [s for s in by_llm(selected_speakers) if s not in progress["compiled"]]
        checkpoint(done=False)

        if args.advanced and to_compile:
            _discover(progress, lines["digest"], guide, config, to_compile, args.batch_size, script, samples, voice_config,
                      client, root, checkpoint)
        if stop_after == "discovery":
            print("Discovery done. Run Generate Personas (Advanced) again to compile the personas and design their voices.")
            return

        described = by_llm(selected_speakers)
        for number, speaker in enumerate(selected_speakers):
            lines_of_speaker = samples[speaker]
            if not stop_after:
                report_progress("voices", number, len(selected_speakers))
            try:
                if speaker in to_compile:
                    progress["compiled"][speaker] = _compile_persona(
                        speaker, lines_of_speaker, narrator_context[speaker], args.advanced, client, model_name, root,
                        max_tokens, prompts, guide)
                    checkpoint()
                    report_progress("descriptions", sum(s in progress["compiled"] for s in described), len(described))
                    time.sleep(0.5)
                if stop_after == "compile":
                    continue
                if speaker in voice_saver.kept or voice_saver.keep_changed(voice_config, speaker):
                    skip(speaker)
                    continue
                persona = progress["compiled"].get(speaker)
                description = persona_stages.given_description(speaker, config, narration)
                if description:
                    # CLAUDE CODE: A third-person narrator has no age or gender in the text, so an
                    # LLM-written description is vague and voice design varies run to run.
                    print(f"Using generation.narrator_voice_description for {speaker}")
                    persona = _given_persona(speaker, description, lines_of_speaker, config["language"])
                asked_for = renew is not None and speaker in renew["left"]
                if not asked_for and persona_stages.voice_is_current(speaker, voice_config, config, persona):
                    print(f"The voice of {speaker} is up to date.")
                else:
                    made_from = {"ref_designer": persona_stages.designer(config),
                                 "ref_design": persona_stages.design_fingerprint(persona, config)}
                    reference = _character_ref_path(os.path.join(root, voice_assets.PERSONA_REFS), speaker)
                    if args.advanced and os.path.exists(reference):
                        made_from["persona_ref"] = os.path.relpath(reference, root).replace("\\", "/")
                    if not _save_generated_preview(root, engine, voice_config, speaker, persona["description"],
                                                   persona["ref_text"], design_opts, persona["voice_traits"], made_from,
                                                   save=lambda: checkpoint(done=not to_compile)):
                        failed.append(speaker)
                        continue
                    if speaker in voice_saver.kept:
                        skip(speaker)
                        continue
                    if asked_for:
                        persona_stages.mark_renewed(renew, speaker, voice_config)
                if speaker in progress["compiled"]:
                    progress["compiled"][speaker]["used"] = True
                progress["voiced"].append(speaker)
                checkpoint(done=not to_compile)
            except (LLMUnavailableError, ProjectFileError, OSError):
                raise       # the LLM, the voices or the checkpoint: the other speakers would fail too
            except Exception as e:
                failed.append(speaker)
                print(f"Unhandled error for {speaker}: {e}")
        if not stop_after:
            report_progress("voices", len(selected_speakers), len(selected_speakers))
    except LLMUnavailableError as e:
        checkpoint(done=False)
        print(f"\nError: LLM API unavailable: {e}")
        print("The personas of the last run are kept: with its settings and lines the next run goes on with them." if record.replaces
              else f"Progress is saved; {again} to resume.")
        sys.exit(1)

    if not stop_after:
        print(f"Updated voice_config saved to {voice_config_path}")
    if failed:
        print(f"Error: {len(failed)} speaker(s) did not get a generated voice: {', '.join(failed)}. Nothing of their "
              f"voices changed. {again[0].upper()}{again[1:]} to retry only those.")
        sys.exit(1)
    if stop_after:
        print("Personas compiled. Run Generate Personas (Advanced) again with the voice design server to design their "
              "voices; it needs no LLM.")


if __name__ == '__main__':
    with stage_run("persona"):
        main()
