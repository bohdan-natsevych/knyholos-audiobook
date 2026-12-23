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
import hashlib
import json
import math
import os
import re

from paths import data_path
from script_check import words
from speaker_names import label_text, same_spelling, spelling_key
from utils import ProjectFileError, atomic_json_write, read_json_object

GUIDE_PATH = data_path("character_guide.json")

_GUIDE_PROMPT = """You are preparing a character guide that will help turn a book into an audiobook script.
Read the BOOK SECTION and return ONLY the CHANGES to the CURRENT GUIDE.

Return ONLY a JSON array, most important characters first. One object per character who speaks or might speak:
{"label": "...", "also_called": ["..."], "gender": "male|female|unknown", "about": "...", "replaces": ["..."]}

Include only:
- NEW characters who are not in the CURRENT GUIDE yet;
- characters from the CURRENT GUIDE whose entry this section changes (more ways the text refers to them, a revealed name, a correction). Return the complete updated entry under the same label.
Do NOT repeat characters that stay the same. If nothing changes, return [].

- "label": the name the book uses most often for this person (e.g. {example_label}), in UPPERCASE, {example_spelling}. If the name is never given, a short generic label {example_generic}.
- "also_called": other ways the text refers to this person, copied exactly as written in the book: full names, surnames, titles, ranks, roles, nicknames, descriptions {example_names}. Only words that really refer to this person.
- "about": at most 15 English words: role, relationships, traits that help recognise who is speaking. Refer to other characters by their labels.
- "replaces": labels from the CURRENT GUIDE that turn out to be this same person, e.g. when the text shows {example_replaced}. Leave it out otherwise.
- One person never gets two entries. When a short and a full form of a name {example_forms} refer to the same person, give one entry with the other forms in "also_called", and if the CURRENT GUIDE already has another form as a label, list that label in "replaces".
- {example_narrator}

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
        "narrator": 'Do not include a narrator who takes no part in the story. In a book told in the first person, "I" is one of the characters: include them under the name the others use for them (I if nobody names them), and describe them like everybody else.',
    },
    "Russian": {
        "label": 'ТАМАРА, not a full formal name',
        "spelling": "in the book's alphabet (a Russian book gives e.g. ГЛЕБ; never transliterate)",
        "generic": "in the book's language (e.g. КОНДУКТОР)",
        "names": '(e.g. "доктор", "мальчик", "Глебушка")',
        "replaced": 'that МАЛЬЧИК is РОДИОН, return РОДИОН with "replaces": ["МАЛЬЧИК"]',
        "forms": '(ЛАПИН / ГЛЕБ ЛАПИН)',
        "narrator": 'Do not include a narrator who takes no part in the story. In a book told in the first person, "я" is one of the characters: include them under the name the others use for them (Я if nobody names them), and describe them like everybody else.',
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


def _characters(path, saved):
    """The guide entries of the file `saved`. Raises ProjectFileError without a list of them."""
    guide = saved.get("guide")
    if not (isinstance(guide, list) and all(isinstance(e, dict) and e.get("label") for e in guide)):
        raise ProjectFileError(path, "no list of characters with labels")
    return guide


def _fingerprint(source_id, book_content, section_chars, model_name, max_tokens, language):
    """Identify what a saved guide depends on: book, sectioning, model, prompt and reply limit."""
    payload = json.dumps({"format": "guide-v4", "section_chars": section_chars, "model": model_name,
                          "max_tokens": max_tokens, "prompt": guide_prompt(language), "source_id": source_id,
                          "book": book_content},
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_changes(json_text):
    """The reply's list of changes, or None unless it is a complete JSON array.

    Only missing or trailing commas are repaired; a reply that has to be cut
    short or pieced together is not accepted.
    """
    if not json_text:
        return None
    for candidate in (json_text, re.sub(r'\}\s*\{', '},{', json_text)):
        for text in (candidate, re.sub(r',\s*\]', ']', candidate)):
            try:
                raw = json.loads(text)
            except ValueError:
                continue
            return _normalize(raw)
    return None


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
        label = label_text(item.get("label")).upper()
        if label:
            labelled += 1
        if not label or label == "NARRATOR":
            continue
        entry = merged.setdefault(label, {"label": label, "also_called": [], "gender": "unknown",
                                          "about": "", "replaces": []})
        _add_aliases(entry, item.get("also_called") or [])
        gender = str(item.get("gender") or "").strip().lower()
        if gender in ("male", "female"):
            entry["gender"] = gender
        about = str(item.get("about") or "").strip()
        if about and len(about) > len(entry["about"]):
            entry["about"] = about
        for old in item.get("replaces") or []:
            old = label_text(old).upper()
            if old and old != label and old not in entry["replaces"]:
                entry["replaces"].append(old)
    return list(merged.values()) if labelled else None


def _add_aliases(entry, aliases):
    for alias in aliases:
        alias = str(alias).strip()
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


def build_character_guide(client, model_name, source_id, book_content, split_into_chunks, clean_json_string,
                          section_chars, max_tokens, language, max_retries=2):
    """Return the character guide (list of dicts) of the book `source_id` in `language`, building or
    resuming it as needed."""
    guide = _read_sections(client, model_name, source_id, book_content, split_into_chunks, clean_json_string,
                           section_chars, max_tokens, language, max_retries)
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


def _read_sections(client, model_name, source_id, book_content, split_into_chunks, clean_json_string,
                   section_chars, max_tokens, language, max_retries):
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

    for i, section in enumerate(sections, 1):
        if i <= done:
            continue
        print(f"Reading section {i}/{len(sections)} for the character guide ({len(section)} chars)...")
        prompt = (guide_prompt(language)
                  .replace("{guide}", json.dumps(guide, ensure_ascii=False) if guide else "[] (none yet)")
                  .replace("{part}", f"part {i} of {len(sections)}")
                  .replace("{section}", section))
        changes, cut_off = None, False
        for attempt in range(max_retries + 1):
            try:
                response = client.chat.completions.create(
                    model=model_name,
                    messages=[{"role": "system", "content": "You produce concise JSON only."},
                              {"role": "user", "content": prompt}],
                    temperature=0.2, top_p=0.8, max_tokens=max_tokens,
                    extra_body={"top_k": 20},
                )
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
            # CLAUDE CODE: An array without its end is incomplete and must not count as this
            # section's changes (clean_json_string also adds the brackets to bare entries).
            if content.rfind("]") < content.rfind("}"):
                changes = None
            else:
                changes = _parse_changes(clean_json_string(content, salvage=False))
            if changes is not None:
                break
            print(f"  Could not read the guide reply as a complete JSON list of characters (attempt {attempt + 1}).")
        if changes is None:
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
        guide, counts = _merge_changes(guide, changes)
        # CLAUDE CODE: Merged before the next section, so its prompt shows one entry per person.
        for old, new in merge_name_forms(guide).items():
            print(f"  {old} merged into {new} (another form of the same name)")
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


# CLAUDE CODE: The label of the character who tells a book in the first person and whom nobody names
# (_GUIDE_EXAMPLES, "narrator"), as words() has it.
_TELLERS = (["i"], ["я"])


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
    for entry in guide:
        for old, new in renamed.items():
            if old in entry.get("about", ""):
                entry["about"] = entry["about"].replace(old, new)
    return renamed
