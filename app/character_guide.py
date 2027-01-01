"""Character guide: read the whole book in large sections before the script is
written, and list every character with the other ways the text refers to them.

Script chunks are small (the model must write each one back as JSON), so on its
own a chunk cannot know that "мальчик" in chapter 1 is the Родион named in
chapter 3. The guide is built from the whole book first and then given to every
chunk, so speaker labels are right and spelled the same way from the start.

Sections are read in order; each pass gets the guide so far and returns an
updated one, so long books work in several passes. Progress is saved after each
section and reused when the run is resumed.

The file belongs to one book (its "source_id"). Every reader takes the guide from
load_for(), which has none for another book or when the guide is switched off.
"""
import collections
import difflib
import hashlib
import json
import math
import os
import re

from paths import data_path
from script_check import located_words, words
from speaker_names import label_text, same_spelling, spelling_key
from utils import ProjectFileError, atomic_json_write, chat_request, read_json_object, without_thinking

GUIDE_PATH = data_path("character_guide.json")

_GUIDE_PROMPT = """You are preparing a character guide that will help turn a book into an audiobook script.
Read the BOOK SECTION and return ONLY the CHANGES to the CURRENT GUIDE.

Return ONLY a JSON object: {"told_by": "...", "characters": [...]}

"told_by": who tells this book. Look at the narration, outside the dialogue: when it says {example_pronoun} ({example_telling}), it is the label of the character who says it, or {example_teller} when nobody in the book names them. When the narration never says {example_pronoun}, it is null.
"characters": most important characters first, the one of "told_by" included. One object per character who speaks or might speak:
{"label": "...", "also_called": ["..."], "gender": "male|female|unknown", "about": "...", "replaces": ["..."]}

Include only:
- NEW characters who are not in the CURRENT GUIDE yet;
- characters from the CURRENT GUIDE whose entry this section changes (more ways the text refers to them, a revealed name, a correction). Return the complete updated entry under the same label.
Do NOT repeat characters that stay the same. If nothing changes, return [] as "characters".

- "label": the name the book uses most often for this person (e.g. {example_label}), in UPPERCASE, {example_spelling}. If the name is never given, a short generic label {example_generic}.
- "also_called": other ways the text refers to this person, copied exactly as written in the book: full names, surnames, titles, ranks, roles, nicknames, descriptions {example_names}. Only words that really refer to this person.
- "about": at most 15 English words: role, relationships, traits that help recognise who is speaking. Refer to other characters by their labels.
- "replaces": labels from the CURRENT GUIDE that turn out to be this same person, e.g. when the text shows {example_replaced}. Leave it out otherwise.
- One person never gets two entries. When a short and a full form of a name {example_forms} refer to the same person, give one entry with the other forms in "also_called", and if the CURRENT GUIDE already has another form as a label, list that label in "replaces".
- Do not include a narrator who takes no part in the story. Describe the one who tells the book in the first person like everybody else, under the name the others use for them.

CURRENT GUIDE:
{guide}

BOOK SECTION ({part}):
{section}"""

# CLAUDE CODE: The parts of the prompt that differ by the language of the book.
_GUIDE_EXAMPLES = {
    "English": {
        "label": 'ROSALIND, not a full formal name; MRS. HARTLEY for a person the book always calls so',
        "spelling": 'spelled as in the book (e.g. OWEN)',
        "generic": '(e.g. MAYOR)',
        "names": '(e.g. "the lieutenant", "the girl", "Roz")',
        "replaced": 'that GIRL is JOANNA, return JOANNA with "replaces": ["GIRL"]',
        "forms": '(HARTLEY / THOMAS HARTLEY)',
        "pronoun": '"I"',
        "telling": '"I opened the door"',
        "teller": "I",
    },
    "Russian": {
        "label": 'ТАМАРА, not a full formal name; ЗИНАИДА ЛЬВОВНА for a person the book always calls so',
        "spelling": "in the book's alphabet (a Russian book gives e.g. ГЛЕБ; never transliterate)",
        "generic": "in the book's language (e.g. КОНДУКТОР)",
        "names": '(e.g. "доктор", "мальчик", "Глебушка")',
        "replaced": 'that МАЛЬЧИК is РОДИОН, return РОДИОН with "replaces": ["МАЛЬЧИК"]',
        "forms": '(ЛАПИН / ГЛЕБ ЛАПИН)',
        "pronoun": '"я"',
        "telling": '"Я открыл дверь"',
        "teller": "Я",
    },
}


def guide_prompt(language):
    """The prompt for a book in `language`, with {guide}, {part} and {section} to fill in."""
    prompt = _GUIDE_PROMPT
    for name, example in _GUIDE_EXAMPLES[language].items():
        prompt = prompt.replace(f"{{example_{name}}}", example)
    return prompt


class GuideSectionFailed(Exception):
    """A book section got no usable guide reply; progress up to it is saved."""


def load_for(data_dir: str, source_id: str | None, enabled: bool) -> list[dict]:
    """The guide entries of the book `source_id` (utils.source_id); [] when the guide is not `enabled`
    (generation.character_guide_section_chars is 0), and without a guide of this book. Raises
    ProjectFileError for a file that cannot be used."""
    if not (enabled and source_id):
        return []
    path = os.path.join(data_dir, "character_guide.json")
    saved = read_json_object(path)
    return _characters(path, saved) if saved.get("source_id") == source_id else []


def _valid_entry(entry):
    """Whether a saved guide entry has usable field types for its readers."""
    if not (isinstance(entry, dict) and isinstance(entry.get("label"), str) and entry["label"].strip()):
        return False
    if "also_called" in entry:
        aliases = entry["also_called"]
        if not (isinstance(aliases, list) and all(isinstance(a, str) for a in aliases)):
            return False
    if "gender" in entry and not isinstance(entry["gender"], str):
        return False
    if "about" in entry and not isinstance(entry["about"], str):
        return False
    return True


def _characters(path, saved):
    """The guide entries of the file `saved`. Raises ProjectFileError without a list of them."""
    guide = saved.get("guide")
    if not (isinstance(guide, list) and all(_valid_entry(e) for e in guide)):
        raise ProjectFileError(path, "no list of characters with labels")
    return guide


def _fingerprint(source_id, book_content, section_chars, model_name, max_tokens, language):
    """Identify what a saved guide depends on: book, sectioning, model, prompt and reply limit."""
    payload = json.dumps({"format": "guide-v5", "section_chars": section_chars, "model": model_name,
                          "max_tokens": max_tokens, "prompt": guide_prompt(language), "source_id": source_id,
                          "book": book_content},
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_reply(content):
    """(label of the one who tells the book or None, list of changes) of a guide reply, or None unless
    it has a complete JSON object with both. Other text of the reply is ignored, also an object before this one.

    Only missing or trailing commas are repaired; a reply that has to be cut
    short or pieced together is not accepted.
    """
    text, reply, behind = without_thinking(content), None, ""
    while "{" in text:
        found, text = _read_object(text[text.index("{"):])
        if found and found.keys() >= {"told_by", "characters"}:
            reply, behind = found, text
    # A brace that stays open begins another object, which was cut off.
    if reply is None or behind.count("{") > behind.count("}"):
        return None
    changes, told_by = _normalize(reply["characters"]), reply["told_by"]
    if isinstance(told_by, str):
        told_by = label_text(told_by).upper()
    elif told_by is not None:
        return None
    if changes is None or told_by is not None and not words(told_by):
        return None
    return None if told_by in ("NULL", "NONE") else told_by, changes


def _read_object(text):
    """(the JSON object that `text` starts with, the text behind it); (None, the text behind the brace) without one."""
    repaired = re.sub(r",(\s*[\]}])", r"\1", re.sub(r"\}\s*\{", "},{", text))
    for candidate in (text, repaired):
        try:
            found, end = json.JSONDecoder(strict=False).raw_decode(candidate)
            return found, candidate[end:]
        except ValueError:
            pass
    return None, text[1:]


def _load_progress(fingerprint):
    if not os.path.exists(GUIDE_PATH):
        return 0, []
    try:
        data = read_json_object(GUIDE_PATH)
        if data.get("fingerprint") != fingerprint:
            print("Ignoring character guide made from a different book, section size, model or prompt.")
            return 0, []
        return int(data.get("sections_done", 0)), _characters(GUIDE_PATH, data)
    except (OSError, ProjectFileError):
        print("Warning: character_guide.json cannot be used; building it again.")
        return 0, []


def _save_progress(source_id, fingerprint, sections_done, total_sections, guide):
    atomic_json_write({"source_id": source_id, "fingerprint": fingerprint, "sections_done": sections_done,
                       "total_sections": total_sections, "guide": guide}, GUIDE_PATH)


def _str_list(value):
    """Strings from a JSON field that expects a list of strings (a bare string counts as one)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _normalize(raw):
    """Validate the model's changes: upper-case labels, merge duplicate labels.
    Returns a list ([] only for the reply []), or None if the reply is not a
    list or none of its items is a usable character."""
    if not isinstance(raw, list):
        return None
    if not raw:
        return []
    merged = {}
    labelled = 0
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_label = item.get("label")
        label = label_text(raw_label).upper() if isinstance(raw_label, str) else ""
        if not label:
            continue
        labelled += 1
        entry = merged.setdefault(label, {"label": label, "also_called": [], "gender": "unknown",
                                          "about": "", "replaces": []})
        _add_aliases(entry, item.get("also_called"))
        raw_gender = item.get("gender")
        gender = raw_gender.strip().lower() if isinstance(raw_gender, str) else ""
        if gender in ("male", "female"):
            entry["gender"] = gender
        raw_about = item.get("about")
        about = raw_about.strip() if isinstance(raw_about, str) else ""
        if about and len(about) > len(entry["about"]):
            entry["about"] = about
        for old in _str_list(item.get("replaces")):
            old = label_text(old).upper()
            if old and old != label and old not in entry["replaces"]:
                entry["replaces"].append(old)
    return list(merged.values()) if labelled else None


def _is_teller(label):
    """Whether a label names nobody but the one who tells the book."""
    return label == "NARRATOR" or words(label) in _TELLERS


def _label_of(name, entries):
    """The label of the one of `entries` that has `name` as its label, else as another name, or None."""
    own = [e["label"] for e in entries if words(e["label"]) == words(name)]
    listed = [e["label"] for e in entries if words(name) in map(words, e.get("also_called", []))]
    return next(iter(own + listed), None)


def _with_teller(told_by, changes, guide, language):
    """`changes` with an entry for the character who tells the book (`told_by` of the reply), unless they or the
    `guide` have it. A NARRATOR is this character when no other is named, else nobody."""
    if told_by is None or not _is_teller(told_by) and _label_of(told_by, changes + guide):
        return [e for e in changes if e["label"] != "NARRATOR"]
    teller = _GUIDE_EXAMPLES[language]["teller"]
    changes = [dict(e, label=teller) if _is_teller(e["label"]) else e for e in changes]
    if not any(e["label"] == teller for e in changes + guide):
        changes.append({"label": teller, "also_called": [], "gender": "unknown",
                        "about": "Tells the book in the first person.", "replaces": []})
    return changes


def _add_aliases(entry, aliases):
    for alias in _str_list(aliases):
        alias = alias.strip()
        if alias and alias.upper() != entry["label"] and alias not in entry["also_called"]:
            entry["also_called"].append(alias)


def _merge_changes(guide, changes):
    """Apply one section's changes to the guide. Returns (guide, counts).

    A changed character replaces its entry but keeps the old "also called"
    words; "replaces" folds other entries (e.g. ДЕВОЧКА) into this one and
    keeps their label as an "also called" word.
    """
    guide = [dict(e, also_called=list(e.get("also_called", []))) for e in guide]
    counts = {"new": 0, "updated": 0, "merged": 0}
    for change in changes:
        label = change["label"]
        labels = [e["label"] for e in guide]
        absorbed = [e for e in guide if e["label"] in change["replaces"]]
        previous = next((e for e in guide if e["label"] == label), None)

        entry = {"label": label, "also_called": [], "gender": change["gender"], "about": change["about"]}
        for old in ([previous] if previous else []) + absorbed:
            _add_aliases(entry, old.get("also_called", []))
            if old["label"] != label:
                _add_aliases(entry, [old["label"].lower()])
            if entry["gender"] == "unknown":
                entry["gender"] = old.get("gender", "unknown")
            if not entry["about"]:
                entry["about"] = old.get("about", "")
        _add_aliases(entry, change["also_called"])

        # Keep the position of the existing (or first absorbed) entry; new ones go last.
        anchor = previous or (absorbed[0] if absorbed else None)
        position = labels.index(anchor["label"]) if anchor else len(guide)
        gone = {label} | {e["label"] for e in absorbed}
        before = [e for e in guide[:position] if e["label"] not in gone]
        after = [e for e in guide[position:] if e["label"] not in gone]
        guide = before + [entry] + after

        counts["merged"] += len(absorbed)
        if previous:
            counts["updated"] += 1
        elif not absorbed:
            counts["new"] += 1
    return guide, counts


def build_character_guide(client, model_name, source_id, book_content, split_into_chunks, section_chars,
                          max_tokens, language, max_retries=2):
    """Return the character guide (list of dicts) of the book `source_id` in `language`, building or
    resuming it as needed."""
    guide = _read_sections(client, model_name, source_id, book_content, split_into_chunks, section_chars,
                           max_tokens, language, max_retries)
    merged = merge_name_forms(guide)
    for old, new in merged.items():
        print(f"Character guide: {old} merged into {new} (another form of the same name)")
    renamed = prefer_common_names(guide, book_content, language)
    for old, new in renamed.items():
        print(f"Character guide: label {old} -> {new} (the book uses the short name more often)")
    if merged or renamed:
        with open(GUIDE_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        _save_progress(source_id, saved["fingerprint"], saved["sections_done"], saved["total_sections"], guide)
    return guide


def _read_sections(client, model_name, source_id, book_content, split_into_chunks, section_chars,
                   max_tokens, language, max_retries):
    """The guide from the LLM's reading of the book section by section, resumed from saved progress."""
    # CLAUDE CODE: Not at the top: the app imports this module for the guide's readers, without an LLM.
    import openai

    # Balanced sections: e.g. a 150k-char book with 110k sections gives 2 x ~75k, not 110k + 40k.
    n_sections = max(1, math.ceil(len(book_content) / section_chars))
    sections = split_into_chunks(book_content, max_size=math.ceil(len(book_content) / n_sections) + 2000)
    fingerprint = _fingerprint(source_id, book_content, section_chars, model_name, max_tokens, language)
    done, guide = _load_progress(fingerprint)
    if done >= len(sections):
        print(f"Using saved character guide ({len(guide)} characters).")
        return guide
    if done:
        print(f"Resuming character guide: {done}/{len(sections)} sections already read.")
    print(f"Building character guide from the whole book: {len(sections)} section(s) of up to "
          f"{max(len(s) for s in sections)} chars.")
    spelling = _BookSpelling(book_content, language)

    for i, section in enumerate(sections, 1):
        if i <= done:
            continue
        print(f"Reading section {i}/{len(sections)} for the character guide ({len(section)} chars)...")
        prompt = (guide_prompt(language)
                  .replace("{guide}", json.dumps(guide, ensure_ascii=False) if guide else "[] (none yet)")
                  .replace("{part}", f"part {i} of {len(sections)}")
                  .replace("{section}", section))
        reply, cut_off = None, False
        for attempt in range(max_retries + 1):
            try:
                response = client.chat.completions.create(**chat_request(
                    client,
                    model=model_name,
                    messages=[{"role": "system", "content": "You produce concise JSON only."},
                              {"role": "user", "content": prompt}],
                    temperature=0.2, top_p=0.8, max_tokens=max_tokens,
                    extra_body={"top_k": 20},
                ))
            except openai.BadRequestError as e:
                print(f"  ERROR: the LLM server rejected the section ({e}).")
                print("  The section is probably larger than the server's context window. Raise the "
                      "server context (LLM_CONTEXT in the local notebook, cell 1; 49152 fits 110000-char "
                      "sections) or lower Character Guide Section in Setup -> Prompt Settings "
                      "(generation.character_guide_section_chars in config.json; 0 = off).")
                print("  Continuing without the rest of the character guide.")
                return guide
            except (openai.APIConnectionError, openai.APITimeoutError):
                raise
            except Exception as e:
                print(f"  Guide request failed (attempt {attempt + 1}): {e}")
                continue
            choice = response.choices[0]
            cut_off = choice.finish_reason == "length"
            usage = getattr(response, "usage", None)
            if usage:
                print(f"  finish_reason={choice.finish_reason} | tokens: prompt={usage.prompt_tokens} "
                      f"completion={usage.completion_tokens}")
            if cut_off:
                print(f"  Guide reply was cut off at max_tokens={max_tokens} (attempt {attempt + 1}).")
                continue
            content = choice.message.content or ""
            reply = _parse_reply(content)
            if reply is not None:
                break
            print(f"  The guide reply is no complete JSON object with \"told_by\" and \"characters\" "
                  f"(attempt {attempt + 1}).")
        if reply is None:
            # CLAUDE CODE: The section is not marked as read, so the next run
            # retries it; the guide built from earlier sections stays saved.
            raise GuideSectionFailed(
                f"section {i}/{len(sections)} of the character guide got no usable reply after "
                f"{max_retries + 1} attempts. The guide from sections 1-{i - 1} is saved; run Generate "
                f"Script again to retry from section {i}. "
                + (f"The last reply was cut off at Max Tokens ({max_tokens}): raise Max Tokens or " if cut_off
                   else "If it keeps failing, ")
                + "lower Character Guide Section in Setup -> Prompt Settings, or set it to 0 to write the script "
                  "without a guide.")
        told_by, changes = spelling.correct(*reply, guide)
        guide, counts = _merge_changes(guide, _with_teller(told_by, changes, guide, language))
        # CLAUDE CODE: Merged before the next section, so its prompt shows one entry per person.
        for old, new in merge_name_forms(guide).items():
            print(f"  {old} merged into {new} (another form of the same name)")
        if told_by:
            teller = _GUIDE_EXAMPLES[language]["teller"]
            teller = teller if _is_teller(told_by) else _label_of(told_by, guide) or teller
            print(f"  Told in the first person by {teller}.")
        print(f"  Section {i}: {counts['new']} new, {counts['updated']} updated, "
              f"{counts['merged']} merged into a named character; guide now has {len(guide)}.")
        _save_progress(source_id, fingerprint, i, len(sections), guide)

    print(f"Character guide: {len(guide)} characters: {', '.join(e['label'] for e in guide)}")
    return guide


def format_guide_for_chunk(guide):
    """The whole guide as prompt lines, one per character, most important first."""
    lines = []
    for e in guide or []:
        text = f"- {e['label']} ({e.get('gender', 'unknown')})"
        aliases = ", ".join(e.get("also_called", []))
        if aliases:
            text += f"; also called: {aliases}"
        if e.get("about"):
            text += f" — {e['about']}"
        lines.append(text)
    return "\n".join(lines)


# CLAUDE CODE: The label of the character who tells a book in the first person and whom nobody names, as words()
# has it.
_TELLERS = [words(examples["teller"]) for examples in _GUIDE_EXAMPLES.values()]


def _is_name_form(name_words, label):
    """Whether a name that the guide lists for the character `label` is a form of that label: one of the
    two contains the other's words. The I of a teller is no part of a name such as WILLIAM I."""
    label_words = words(label)
    own, other = set(name_words), set(label_words)
    return (own < other or own > other) and name_words not in _TELLERS and label_words not in _TELLERS


def merge_name_forms(guide):
    """Fold an entry into the one before it whose label is spelled the same (АРТЕМ into АРТЁМ), or into
    the one character that lists its label among its names when the label is a form of that
    character's name (_is_name_form: СЕВИК into ДЕВРАМ СЕВИК, whose "also called" has "Севик").
    In place; returns {folded label: kept label}.

    The guide LLM can only merge through "replaces", which names entries of the
    current guide, so two entries made in one reply, or a missed "replaces",
    leave one person under two labels and two voices. A role shared by several
    characters or a description ("девочка") is not a form of the name and stays, and
    so does an entry I: every teller of a book says "I" of themselves.
    """
    merged = {}
    folded = True
    while folded:
        folded = False
        for position, entry in enumerate(guide):
            key = words(entry["label"])
            owner = next((o for o in guide[:position] if spelling_key(o["label"]) == spelling_key(entry["label"])), None)
            if owner is None:
                owners = [o for o in guide if o is not entry
                          and any(words(name) == key for name in o.get("also_called", []))]
                if len(owners) != 1 or not _is_name_form(key, owners[0]["label"]):
                    continue
                owner = owners[0]
            _add_aliases(owner, entry.get("also_called", [])
                         + [" ".join(t.capitalize() for t in entry["label"].split())])
            if owner.get("gender", "unknown") == "unknown" and entry.get("gender"):
                owner["gender"] = entry["gender"]
            about = entry.get("about", "").strip()
            if about and about not in owner.get("about", ""):
                kept = owner.get("about", "").strip()
                owner["about"] = f"{kept}{'' if kept.endswith(('.', '!', '?')) else '.'} {about}" if kept else about
            guide.remove(entry)
            merged[entry["label"]] = owner["label"]
            folded = True
            break
    return merged


def guide_label_for(speaker, guide):
    """The guide label that `speaker` is another form of the name of, or None.

    Only another spelling of the label (АРТЕМ / АРТЁМ) and a name form are resolved: the
    guide lists `speaker` among the names of exactly one character, and it is a form of that
    label (_is_name_form: ВАЛЬДОР / КОНСТАНТИН ВАЛЬДОР either way) or the I of the teller.
    Roles, nicknames and descriptions can mean different people in different scenes, so they
    are left to the LLM.
    """
    key = words(speaker)
    labels = [e["label"] for e in guide or []]
    if not key or speaker == "NARRATOR" or speaker in labels:
        return None
    same = same_spelling(speaker, labels)
    if same:
        return same[0]
    matches = [e["label"] for e in guide or []
               if any(words(name) == key for name in e.get("also_called", []))]
    return matches[0] if len(matches) == 1 and (key in _TELLERS or _is_name_form(key, matches[0])) else None


def guide_role_candidates(speaker, guide):
    """Guide labels that list `speaker` among their names when guide_label_for does not
    resolve it: a role or description ("архимандрит", "мальчик") that can mean that
    character in one scene and someone else in another, so only the passage decides."""
    key = words(speaker)
    if (not key or speaker == "NARRATOR" or guide_label_for(speaker, guide)
            or any(e["label"] == speaker for e in guide or [])):
        return []
    return [e["label"] for e in guide or [] if any(words(name) == key for name in e.get("also_called", []))]


def guide_label_fixes(entries, guide):
    """Replace speaker labels that are another form of a guide label's name
    (guide_label_for) with that label, in place. Returns {old: new}."""
    fixed = {}
    for entry in entries:
        speaker = entry.get("speaker")
        label = fixed.get(speaker) or guide_label_for(speaker, guide)
        if label:
            entry["speaker"] = label
            fixed[speaker] = label
    return fixed


# CLAUDE CODE: The titles before an English name, as words() has them. A full stop after one of
# ABBREVIATED_TITLES does not end a sentence.
ABBREVIATED_TITLES = {"mr", "mrs", "ms", "dr", "st", "prof", "capt", "lt", "sgt", "col", "gen", "rev"}
ENGLISH_TITLES = ABBREVIATED_TITLES | set("""miss mister master mistress madam lady lord sir dame aunt uncle doctor
    professor reverend captain lieutenant sergeant colonel major general""".split())


# CLAUDE CODE: Russian names are inflected ("Вальдор" -> "Вальдора", "Вальдором"),
# so a name word of 4+ letters matches a book word that starts with it minus its
# last two letters (at least 4) and is at most 3 letters longer. An English name has one form.
def _name_word_matches(book_word, name_word, language):
    if language == "English":
        return book_word == name_word
    stem = name_word[:max(4, len(name_word) - 2)]
    return book_word.startswith(stem) and len(book_word) <= len(name_word) + 3


def _count_name(book_words, name_words, language, not_after=frozenset()):
    n = len(name_words)
    return sum(1 for i in range(len(book_words) - n + 1)
               if all(_name_word_matches(book_words[i + k], name_words[k], language) for k in range(n))
               and not (i and book_words[i - 1] in not_after))


# CLAUDE CODE: How alike (difflib) the word of a label and the word of the book are that it misspells.
_MISSPELLED = 0.75


class _BookSpelling:
    """Gives a label that the LLM misspelled ("ГЛЕБ ТИМОФЕЧ") the spelling of the book ("Глеб Тимофеич")."""

    def __init__(self, book_content, language):
        self.book, self.language, self.tokens = book_content, language, located_words(book_content)
        self.places = collections.defaultdict(list)
        for i, (_, _, word) in enumerate(self.tokens):
            self.places[word].append(i)

    def correct(self, told_by, changes, guide):
        """(told_by, changes) of a guide reply, with its labels spelled as in the book, except one that would get
        the name of another character of the reply or of the `guide`. A corrected entry keeps the misspelled label
        in "also_called", which tells it from another character when the LLM writes this label again."""
        known, names, renamed = {e["label"] for e in guide}, {}, {}
        for e in guide + changes:
            names.setdefault(e["label"], []).extend([e["label"], *e.get("also_called", [])])
        changes = [dict(e, also_called=list(e["also_called"])) for e in changes]
        for e in changes:
            label = e["label"]
            if label in known or _is_teller(label) or not self._missing(label):
                continue
            similar = self._similar(label, e["also_called"])
            if similar is None:
                print(f"  Check: the book does not have the label {label} (a description, or misspelled); it stays.")
            elif any(words(similar) in own and words(label) not in own
                     for own in (list(map(words, others)) for others in names.values())):
                print(f"  Check: the book does not have the label {label}; it stays, since the similar {similar} is "
                      "another character's name.")
            else:
                print(f"  Label {label} -> {similar} (spelled as in the book)")
                renamed[label] = e["label"] = similar
                _add_aliases(e, [" ".join(t.capitalize() for t in label.split())])
                names.setdefault(similar, []).extend([similar, *names.pop(label)])

        def meant(name):
            """The label for a `name` that stands for an entry of the reply or of the guide."""
            if name in names or _is_teller(name) or not self._missing(name):
                return name
            return renamed.get(name) or self._similar(name, names) or name
        for e in changes:
            e["replaces"] = [meant(name) for name in e["replaces"]]
        _rename_in_about(changes, renamed)
        return told_by and meant(told_by), _normalize(changes)

    def _missing(self, label):
        """The indexes of the words of `label` that the book does not have."""
        return [k for k, word in enumerate(words(label)) if not self._has(word)]

    def _has(self, word):
        """Whether the book has `word`, in a Russian book also in another case."""
        if word in self.places or self.language == "English":
            return word in self.places
        stem = re.sub("(?:[ыио]й|[аеийоуыьюя])$", "", word)
        return any(w.startswith(stem) and len(w) <= len(word) + 3 for w in self.places)

    def _similar(self, label, names):
        """`label` with the most similar words that stand in the place of its _missing words in the book, beside
        its other words, or in one of `names` when it has no other. Of equally similar ones the more frequent.
        None without such words."""
        own, missing = located_words(label), self._missing(label)

        def likeness(k, word):
            if k not in missing:
                return float(own[k][2] == word)
            # A name in another case ends in another letter.
            if own[k][2][-1] != word[-1] or word not in self.places:
                return 0.0
            return difflib.SequenceMatcher(None, own[k][2], word).ratio()
        if len(missing) == len(own):
            texts = [(name, tokens, range(len(tokens))) for name in names for tokens in [located_words(name)]]
        else:
            k = min(set(range(len(own))) - set(missing), key=lambda k: len(self.places.get(own[k][2], [])))
            texts = [(self.book, self.tokens, [i - k for i in self.places.get(own[k][2], [])])]
        found, alike = collections.Counter(), {}
        for text, tokens, starts in texts:
            for i in starts:
                if not 0 <= i <= len(tokens) - len(own):
                    continue
                each = [likeness(k, tokens[i + k][2]) for k in range(len(own))]
                if min(each) >= _MISSPELLED:
                    spelled = tuple(text[slice(*tokens[i + k][:2])].upper() for k in missing)
                    found[spelled] += 1
                    alike[spelled] = sum(each)
        if not found:
            return None
        for k, word in reversed(list(zip(missing, max(found, key=lambda s: (alike[s], found[s]))))):
            label = label[:own[k][0]] + word + label[own[k][1]:]
        return label


def _rename_in_about(entries, renamed):
    """Write the new labels in the "about" of `entries`; `renamed`: {old label: new label}."""
    if not renamed:
        return
    labels = "|".join(map(re.escape, sorted(renamed, key=len, reverse=True)))
    for entry in entries:
        if entry.get("about"):
            entry["about"] = re.sub(rf"(?<![\w-])(?:{labels})(?![\w-])", lambda m: renamed[m.group()], entry["about"])


def prefer_common_names(guide, book_content, language):
    """Make a full-name label the part of it the book uses more often on its own,
    e.g. КОНСТАНТИН ВАЛЬДОР -> ВАЛЬДОР when the text mostly says "Вальдор", so
    the label matches the text the script LLM reads. In place; returns {old: new}.

    The short name must be in the character's "also called" list, be made of
    words of the label of 4+ letters, and be no other character's label or name.
    """
    book_words = words(book_content)
    renamed = {}
    for entry in guide:
        label = entry["label"]
        tokens = label.split()
        if len(tokens) < 2:
            continue
        label_words = set(words(label))
        others = [e for e in guide if e is not entry]
        full_count = _count_name(book_words, words(label), language)
        # In "Mrs. Bennet" the surname is someone else's than that of MR. BENNET.
        other_titles = ENGLISH_TITLES - label_words if language == "English" else frozenset()
        best, best_count = None, full_count
        for name in entry.get("also_called", []):
            name_words = words(name)
            if (not name_words or not set(name_words) < label_words
                    or any(len(w) < 4 for w in name_words)
                    or any(words(n) == name_words for e in others
                           for n in [e["label"]] + e.get("also_called", []))):
                continue
            short = " ".join(t for t in tokens if set(words(t)) <= set(name_words))
            if words(short) != name_words:
                continue
            # Every full-name occurrence also contains the short name.
            alone = _count_name(book_words, name_words, language, other_titles) - full_count
            if alone > best_count:
                best, best_count = short, alone
        if best:
            renamed[label] = best
    for entry in guide:
        if entry["label"] in renamed:
            old = entry["label"]
            entry["label"] = renamed[old]
            entry["also_called"] = [n for n in entry.get("also_called", []) if n.upper() != entry["label"]]
            _add_aliases(entry, [" ".join(t.capitalize() for t in old.split())])
    _rename_in_about(guide, renamed)
    return renamed
