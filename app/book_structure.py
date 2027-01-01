"""Scene breaks and headings of a book, kept as non-spoken structure records.

They are found in the book text before any LLM call and never pass through
the LLM, so they cannot be dropped or merged into narration. In the script
they are entries with a "structure" key:

  {"speaker": "", "text": "", "instruct": "", "structure": "scene_break"}
  {"speaker": "NARRATOR", "text": "<heading>", "instruct": "...", "structure": "heading"}

A scene break is not spoken; the chunk before it gets "scene_break_after" and
a longer pause. A heading is spoken as its own chunk with "heading": true and
starts an M4B chapter. A heading that is only a Roman numeral and a chapter number
of the book (chapter_numerals) has "chapter_numeral": true and is spoken in words.
"""
import re

from spoken_forms import numeral_value

SCENE_BREAK = "scene_break"
HEADING = "heading"
HEADING_INSTRUCT = "Professional audiobook narration, neutral and even."

# A line made only of three or more *, #, ~, =, -, en/em dashes, bullets or
# underscores (spaces allowed), or the asterism character.
_SCENE_BREAK_RE = re.compile(r"^(?:[*#~=_\-–—•·]\s*){3,}$|^⁂$")

_ENGLISH_HEADING_WORDS = (
    "chapter", "part", "book", "volume", "prologue", "epilogue", "introduction",
    "conclusion", "interlude", "afterword", "foreword", "preface", "act",
)
# CLAUDE CODE: The heading words of a book by its language. A Russian book can have English headings too.
_HEADING_WORDS = {"English": _ENGLISH_HEADING_WORDS, "Russian": (
    *_ENGLISH_HEADING_WORDS,
    "глава", "часть", "книга", "том", "пролог", "эпилог", "интермедия", "интерлюдия",
    "предисловие", "послесловие", "вступление", "заключение",
)}
# "<heading word> [anything]" or a bare chapter number / Roman numeral, e.g.
# "Chapter 3", "Part Two: The Road", "12", "IV.". Optional markdown "#" prefix.
_HEADING_RE = {language: re.compile(
    r"^(?:#+\s*)?(?:(?:" + "|".join(heading_words) + r")(?:\s+\S.*)?|\d{1,3}\.?|(?-i:[IVXLCDM]{1,7})\.?)$",
    re.IGNORECASE,
) for language, heading_words in _HEADING_WORDS.items()}
# The usual numbered forms in books, which can end like a sentence: "CHAPTER I.", "Chapter 2. The Mail.",
# "Глава 1.", "Глава I. Почта."
_NUMBERED_HEADING_RE = {language: re.compile(
    r"^(?:" + "|".join(heading_words) + r")\s+(?:\d{1,3}|(?-i:[IVXLCDM]{1,7}))\.(?:\s+\S.*)?$",
    re.IGNORECASE,
) for language, heading_words in _HEADING_WORDS.items()}
_UNITS = "one|two|three|four|five|six|seven|eight|nine"
_LOWER_NUMERAL = r"\d{1,3}|(?=[ivxl])(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})"
_ENGLISH_NUMBER_WORD = (
    _UNITS + r"|ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen"
    r"|(?:twen|thir|for|fif|six|seven|eigh|nine)ty(?:[-\s](?:" + _UNITS + r"))?"
)


def _lower_case_heading_re(heading_words):
    english = tuple(word for word in heading_words if word in _ENGLISH_HEADING_WORDS)
    other = tuple(word for word in heading_words if word not in _ENGLISH_HEADING_WORDS)
    branches = [
        r"(?:" + "|".join(words) + r")\s+(?:" + numbers + r")"
        for words, numbers in (
            (english, f"{_LOWER_NUMERAL}|{_ENGLISH_NUMBER_WORD}"),
            (other, _LOWER_NUMERAL),
        )
        if words
    ]
    return re.compile(r"^(?:" + "|".join(branches) + r")$")


# The only headings in lower case: "chapter one", "part iv", "book 2", "глава 1", "часть iv".
# Anything more can be the rest of a sentence.
_LOWER_CASE_HEADING_RE = {language: _lower_case_heading_re(heading_words)
                          for language, heading_words in _HEADING_WORDS.items()}
_BARE_NUMERAL_RE = re.compile(r"^(?:\d{1,3}|[IVXLCDM]{1,7})\.?$")
_SENTENCE_END_RE = re.compile(r"[.!?…][\"'”’)\]]*\s*$")
_HEADING_MAX_CHARS = 80


def is_scene_break(line):
    return bool(_SCENE_BREAK_RE.match(line.strip()))


def heading_text(line, language):
    """The heading on `line` (markdown "#" removed) of a book in `language`, or None if it is not a heading.

    A heading is one short line that does not end like a sentence, so prose such
    as "Part of the crowd left." is not taken for one. Headings begin with a
    capital or have only a number behind the heading word; any other line, such
    as "part of his face, a black", goes on with the sentence of the line above.
    """
    line = line.strip()
    if not line or len(line) > _HEADING_MAX_CHARS or line[0] in "-–—\"'«":
        return None
    if not _HEADING_RE[language].match(line):
        return None
    body = line.lstrip("#").strip()
    if body[0].islower():
        return body if _LOWER_CASE_HEADING_RE[language].match(body) else None
    if _NUMBERED_HEADING_RE[language].match(body) and body[-1] not in ",;:…":
        return body
    if body[-1] in "!?,;:…" or (body.endswith(".") and not re.match(r"^(?:\d{1,3}|[IVXLCDM]{1,7})\.$", body)):
        return None
    return body


def structure_lines(text, language):
    """(line, kind, heading) for each line of a book in `language`: `kind` is SCENE_BREAK, HEADING or
    "text", and `heading` is the text of a heading, else None."""
    lines, above = str(text or "").splitlines(), None
    for n, line in enumerate(lines):
        heading = None if is_scene_break(line) else heading_text(line, language)
        if heading and language == "English" and _BARE_NUMERAL_RE.match(line.strip()) and above == "text":
            # CLAUDE CODE: The pronoun "I." or a number can be the last line of a paragraph with fixed line lengths.
            # In a book without blank lines the line above ends its sentence, and text follows.
            before, after = lines[n - 1], "".join(lines[n + 1:n + 2])
            if before.strip() and not (_SENTENCE_END_RE.search(before) and after.strip()):
                heading = None
        above = SCENE_BREAK if is_scene_break(line) else HEADING if heading is not None else "text"
        yield line, above, heading


def split_book(text, language):
    """Split a book in `language` into ("text", str), ("scene_break", None) and ("heading", str) parts, in order."""
    parts = []
    lines = []

    def flush():
        segment = "\n".join(lines).strip()
        if segment:
            parts.append(("text", segment))
        lines.clear()

    for line, kind, heading in structure_lines(text, language):
        if kind == "text":
            lines.append(line)
        else:
            flush()
            parts.append((kind, heading))
    flush()
    return parts


def chapter_numerals(parts):
    """The positions in `parts` ((kind, value) of split_book, its "text" parts whole or cut) of the headings that are
    only a Roman numeral and are chapter numbers of the book: a signature "M.", sections lettered C and D or a "MIX"
    are none. Such a numeral is 1, or one more than the chapter number before it (whatever stands between them), or one
    less than the numeral heading after it, or only headings stand before it (a text can begin with its chapter III)."""
    numerals = [(n, value) for n, (kind, heading) in enumerate(parts)
                if kind == HEADING and (value := numeral_value(heading)) is not None]
    start = next((n for n, (kind, _) in enumerate(parts) if kind != HEADING), len(parts))
    found, last = set(), None
    for (n, value), (_, following) in zip(numerals, numerals[1:] + [(None, None)]):
        if n < start or value == 1 or value - 1 == last or value + 1 == following:
            found.add(n)
            last = value
    return found


def structure_entry(kind, text=None, speaker="NARRATOR", chapter_numeral=False):
    """Script entry for a structure record; `speaker` reads the heading, `chapter_numeral` as chapter_numerals says."""
    if kind == SCENE_BREAK:
        return {"speaker": "", "text": "", "instruct": "", "structure": SCENE_BREAK}
    return {"speaker": speaker, "text": text, "instruct": HEADING_INSTRUCT, "structure": HEADING,
            **({"chapter_numeral": True} if chapter_numeral else {})}


def is_structure(entry):
    return isinstance(entry, dict) and entry.get("structure") in (SCENE_BREAK, HEADING)
