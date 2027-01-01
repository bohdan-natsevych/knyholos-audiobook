"""The one rule for comparing the names of speakers. This module loads no engine and no LLM client."""
import re
import unicodedata

NARRATOR_LABELS = frozenset({"NARRATOR", "NARRATION", "NARRATIVE"})
# CLAUDE CODE: An LLM writes them around a label (**OWEN**) or copies them from a book that hides a name (Countess ***).
_MARKUP = re.compile(r"[*_`~#<>|]+")
# Soft hyphens (EPUBs often have them at every syllable), zero-width characters and BOMs.
_INVISIBLE = str.maketrans("", "", "\u00ad\u200b\u200c\u200d\u2060\ufeff")


def label_text(label):
    """A speaker label as the LLM wrote it, without markup, invisible characters and outer spaces."""
    return " ".join(_MARKUP.sub(" ", str(label or "").translate(_INVISIBLE)).split())


def normalize_speaker_name(name):
    """The words of a name in lower case, without punctuation, ё as е; a name of punctuation alone stays
    as it is. Titles are words of the name: MR. HOLMES and MRS. HOLMES are two people."""
    if not isinstance(name, str):
        return ""
    # CLAUDE CODE: isalnum() keeps the letters of every alphabet.
    letters = "".join(ch for ch in unicodedata.normalize("NFC", name).lower().replace("ё", "е")
                      if ch.isalnum() or ch.isspace())
    return " ".join(letters.split()) or name.translate(_INVISIBLE).strip()


def _parts(name):
    """(the letters of a name, its words)."""
    words = normalize_speaker_name(name).split()
    return "".join(words), frozenset(words)


def spelling_key(name):
    """Equal for two names that are spelled the same apart from case, punctuation, spaces and ё / е."""
    return _parts(name)[0]


def same_spelling(name, labels):
    """The labels that are `name`: itself, else those with its spelling_key."""
    key = spelling_key(name)
    return [name] if name in labels else [label for label in labels if key and spelling_key(label) == key]


def _similar(parts, labels):
    """The labels ({label: _parts}) spelled like the name with these `parts`, else those that have all of
    its words."""
    key, words = parts
    same = [label for label, (other, _) in labels.items() if key and other == key]
    if same or len(key) < 2:
        return same
    return [label for label, (_, others) in labels.items() if words <= others]


def name_matches(name, labels):
    """The labels that `name` may stand for: those of same_spelling, else every label that has all words
    of `name` (ОРЛОВ: СЕРГЕЙ ОРЛОВ), which can still be somebody else.

    No word of `name` is dropped to match, so MRS. HOLMES is neither MR. HOLMES nor HOLMES. A single
    letter, such as the I of a book told in the first person, is only itself, not a part of WILLIAM I."""
    return [name] if name in labels else _similar(_parts(name), {label: _parts(label) for label in labels})


def similar_speakers(names):
    """{name: [other names that may be the same person]} (name_matches), without the narrator."""
    parts = {name: _parts(name) for name in names if name.translate(_INVISIBLE).strip().upper() not in NARRATOR_LABELS}
    found = {name: _similar(own, {other: theirs for other, theirs in parts.items() if other != name})
             for name, own in parts.items()}
    return {name: others for name, others in found.items() if others}
