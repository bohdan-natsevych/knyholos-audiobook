"""Checks that LLM-written script entries are valid and carry exactly the source text.

Script generation and review both ask the LLM to copy the book word for word
into entries. A reply can still lose or repeat sentences, reorder them, or
contain unrelated text, and JSON repair can turn a broken reply into a shorter
valid one. Every reply is therefore compared word by word with the text it was
made from before it is accepted.
"""
import bisect
import difflib
import html
import itertools
import re
from collections import Counter
from typing import NamedTuple

from ref_check import DIGIT_GROUPS, STRESS, WITHOUT_STRESS, spell_numbers

# CLAUDE CODE: Version of the word comparison (word_differences).
CHECK_VERSION = 5

# CLAUDE CODE: A word is a run of digits, of Cyrillic letters or of other letters, so a
# word glued to the next one where the alphabet changes (plain-text exports drop the
# spaces around italics: "посылWarhammer 40,000всегда") splits as the LLM writes it.
# A Cyrillic word can have stress marks ("за́мок"), which are no letters of it. Composed
# (utils.read_book) with a grave accent, "е" and "и" are the letters "ѐ" and "ѝ"
# (ref_check.WITHOUT_STRESS).
_WORD = re.compile(rf"\d+|[Ѐ-ӿ]+(?:[{STRESS}]+[Ѐ-ӿ]*)*|[^\W\d_Ѐ-ӿ]+")
# CLAUDE CODE: Markup that plain-text book exports (e.g. RuLit .txt) leave in the
# text and that is never spoken: HTML entities ("&lt;Дом,&gt;" for "<Дом,>"; a
# mistyped one such as "&ggt;" counts as a separator) and image markers
# ("[Картинка: _4.jpg]"). The LLM writes the decoded text without the markers, so
# the word comparison sees what the markup stands for.
_MARKUP = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);|\[(?:Картинка|Image)\s*:[^\]\n]*\]")
# CLAUDE CODE: Characters that are read as nothing, also inside a word: the soft hyphen (EPUBs
# have it at every syllable), zero-width characters and BOMs.
_INVISIBLE = "\u00ad\u200b\u200c\u200d\u2060\ufeff"


def _visible(text):
    """`text` without its _INVISIBLE characters."""
    for char in _INVISIBLE:
        text = text.replace(char, "")
    return text


def _visible_places(text):
    """The place in `text` of each character of _visible(text)."""
    return [i for i, char in enumerate(text) if char not in _INVISIBLE]


def _read_as(markup):
    """The text that a match of _MARKUP stands for."""
    decoded = html.unescape(markup) if markup.startswith("&") else ""
    return " " if decoded == markup else _visible(decoded)


def _plain_chars(text):
    """`text` with its markup replaced and without its invisible characters (strip_markup),
    plus for each character of the result the (start, end) range of `text` it comes from."""
    places, text = _visible_places(text), _visible(text)
    out, ranges, pos = [], [], 0
    for m in _MARKUP.finditer(text):
        out.extend(text[pos:m.start()])
        ranges.extend((i, i + 1) for i in places[pos:m.start()])
        decoded = _read_as(m.group())
        out.extend(decoded)
        ranges.extend([(places[m.start()], places[m.end() - 1] + 1)] * len(decoded))
        pos = m.end()
    out.extend(text[pos:])
    ranges.extend((i, i + 1) for i in places[pos:])
    return "".join(out), ranges


def strip_markup(text):
    """`text` with HTML entities decoded (a malformed one becomes a space), and image
    markers and invisible characters (_INVISIBLE) removed."""
    return _plain_chars(str(text or ""))[0]


def _tokens(plain):
    """[(start, end, word)] of the words of `plain`, a text without markup."""
    # CLAUDE CODE: "İ" stays as it is: lower() makes it two characters, and the offsets of
    # the lower-case text must be those of `plain`.
    lowered = "İ".join(part.lower() for part in plain.split("İ")).replace("ё", "е").replace("_", " ")
    groups = {m.start(): m.end() for m in DIGIT_GROUPS.finditer(lowered)}
    tokens, group_end = [], 0
    for m in _WORD.finditer(lowered):
        start, end, word = m.start(), m.end(), m.group()
        if start < group_end:
            continue
        if start in groups:
            end = group_end = groups[start]
            word = " ".join(re.findall(r"\d+", lowered[start:end]))
        tokens.append((start, end, word.translate(WITHOUT_STRESS)))
    return tokens


def words(text):
    """Lower-case words of `text` (_WORD); punctuation and dashes separate words, ё counts
    as е, a stress mark as nothing, markup (strip_markup) is not a word. A number written in digit groups
    (ref_check.DIGIT_GROUPS) is one word, its groups separated by a space ("40 000")."""
    return [word for _, _, word in located_words(text)]


def located_words(text):
    """[(start, end, word)]: the words(text), each with its characters in `text`."""
    text = str(text or "")
    if len(_visible(text)) == len(text) and not _MARKUP.search(text):
        return _tokens(text)    # _plain_chars takes as long again on a whole book
    plain, ranges = _plain_chars(text)
    return [(ranges[start][0], ranges[end - 1][1], word) for start, end, word in _tokens(plain)]


def has_word(text):
    """Whether `text` has a word (_WORD): a letter of any alphabet or a digit. A line without one ("—", "…", "* * *")
    has nothing to say, like a line without text: it is not rendered and no export takes a clip of it."""
    return _WORD.search(_MARKUP.sub(lambda m: _read_as(m.group()), _visible(str(text or "")))) is not None


def entry_problems(entries, require_instruct=True):
    """Problems with the shape of script entries (empty list = valid)."""
    if not isinstance(entries, list) or not entries:
        return ["the reply has no entries"]
    problems = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            problems.append(f"entry {i} is not an object")
            continue
        for field in ("speaker", "text") + (("instruct",) if require_instruct else ()):
            value = entry.get(field)
            if not isinstance(value, str) or (field != "instruct" and not value.strip()):
                problems.append(f"entry {i} has no \"{field}\"")
    return problems


MAX_FEEDBACK_PROBLEMS = 10


def attempt_messages(system_prompt, user_prompt, rejected_reply=None, problems=None):
    """Chat messages for one LLM attempt.

    After a rejected reply the model also gets that reply and the reasons it
    was rejected; resending the same prompt makes it repeat the same mistake.
    Only the last rejected reply is included, so the prompt does not grow
    with every attempt.
    """
    messages = [{"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}]
    if rejected_reply and problems:
        listed = "\n".join(f"- {p}" for p in problems[:MAX_FEEDBACK_PROBLEMS])
        messages += [
            {"role": "assistant", "content": rejected_reply},
            {"role": "user", "content":
                "Your reply was rejected by the automatic check that compares it word for word with the source:\n"
                f"{listed}\n"
                "Fix these problems and return the complete JSON array again (all entries, not only the fixed "
                "ones). Every word of the source must appear exactly once, in its original order, and nothing "
                "may be added."},
        ]
    return messages


def word_spans(text):
    """(start, end) character offsets in `text` of each word returned by words(text)."""
    return [(start, end) for start, end, _ in located_words(text)]


class BookPassage(NamedTuple):
    """The book's text of some script entries, the words the book has `around` it that no entry
    has there, and the end of the book's text `before` it."""
    text: str
    around: tuple = ()
    before: str = ""


# The smallest share of the words of some entries that a source text must have to be theirs.
MIN_LOCATED_SHARE = 0.8


def locate_passage(source_text, entries, before=(), after=(), *, language):
    """(start, end, words around): the character range of `source_text` that `entries` were made
    from, from the first to the last of their words that it has (matched_words), and its words
    outside this range that no word of the neighbours is matched with. None when it has less
    than MIN_LOCATED_SHARE of their words.

    `before` and `after` are the entries around them that were made from `source_text` too.
    Without these, a common word at the edge of `entries` that the source does not have there
    can be found in the text of their neighbours."""
    before, own, after = ([w for e in part for w in words(e.get("text", ""))] for part in (before, entries, after))
    source = words(source_text)
    # CLAUDE CODE: The marks at both ends keep the first and last word from being matched with
    # the same word at the ends of the source, far from the rest.
    matched = matched_words(source, ["\0", *before, *own, *after, "\0"], language)
    start = 1 + len(before)
    found = [matched[k] for k in range(start, start + len(own)) if k in matched]
    if not found or len(found) < MIN_LOCATED_SHARE * len(own):
        return None
    first, end = found[0][0], found[-1][1]
    known = {i for part in ((first, end), *matched.values()) for i in range(*part)}
    spans = word_spans(source_text)
    return spans[first][0], spans[end - 1][1], tuple(w for i, w in enumerate(source) if i not in known)


class LocatedText(NamedTuple):
    """Text of some of a script's source chunks: `source` is that of the chunk `chunk` and those behind it, joined
    by blank lines, and `start`, `end` and `around` are locate_passage's."""
    chunk: int
    source: str
    start: int
    end: int
    around: tuple


def locate_in_chunks(entries, source_chunks, before=(), after=(), *, language):
    """The LocatedText that `entries` were made from, or None when the chunks of their "src" do not have it
    (locate_passage). `before` and `after` are the script entries around them."""
    ids = [e.get("src") for e in entries]
    if not all(isinstance(i, int) and 0 <= i < len(source_chunks) for i in ids):
        return None

    def reach(edge, chunk, step):
        """The farthest chunk that text of the entry `edge` of `chunk` can come from: an entry
        made from several chunks has the src of one of them."""
        room = len(words(edge.get("text", "")))
        while 0 <= chunk + step < len(source_chunks):
            chunk += step
            room -= len(words(source_chunks[chunk]))
            if room <= 0:
                break
        return chunk
    first, last = reach(entries[0], min(ids), -1), reach(entries[-1], max(ids), 1)

    def near(others):
        return [e for e in others if first <= e.get("src", -1) <= last]
    source = "\n\n".join(source_chunks[first:last + 1])
    located = locate_passage(source, entries, before=near(before), after=near(after), language=language)
    return LocatedText(first, source, *located) if located else None


# CLAUDE CODE: Dialogue dashes and quotation marks at the edges of restored text.
_EDGE_MARKS = "–—-«»„“”\"' "
# Punctuation that ends a restored run with its last word.
_CLOSING_PUNCTUATION = ".,!?…:;»“”\"')>]+"
NARRATOR_INSTRUCT = "Professional audiobook narration, neutral and even."


# CLAUDE CODE: The closing marks that end a quotation, by the mark that opens it.
_QUOTE_CLOSERS = {"«": "»", "„": "“”", "“": "”", '"': '"'}


# CLAUDE CODE: The restore fails closed: it takes a paragraph for narration only when it
# knows every dash and quotation mark in it, since speech_codes reads an unknown one as
# narration.
_DASHES = "-‐‑‒–—―⸺⸻﹘﹣－−─"
_QUOTE_MARKS = "\"'`´«»‘’‚‛“”„‟‹›「」『』《》〈〉｢｣〝〞＂＇"
_BEFORE_A_DASH = ".,!?…:;»”“\")]"
# A text with more than this share of its line breaks inside blank-line blocks followed by
# a lower-case letter is hard-wrapped: its paragraphs are the blocks.
HARD_WRAP_LOWER_SHARE = 0.05


def _quoted_chars(paragraph):
    """One flag per character of `paragraph`: it is inside a quotation. None when the
    paragraph has a dash or quotation mark of an unknown form."""
    first = len(paragraph) - len(paragraph.lstrip())
    closers, quoted = [], []
    for i, char in enumerate(paragraph):
        before = paragraph[i - 1] if i else " "
        after = paragraph[i + 1:i + 2] or " "
        if char in _DASHES:
            if i == first:
                known = char in "–—-" and after.isspace()
            elif char in "-‐‑" and before.isalnum():
                known = True    # a hyphen
            else:
                # speech_codes reads "-" as a dash only with whitespace on both sides.
                known = char in "–—-" and ((before.isspace() and after.isspace())
                                           or (char != "-" and before in _BEFORE_A_DASH))
            if not known:
                return None
        elif char in _QUOTE_MARKS:
            if closers and char in closers[-1]:
                if char == '"' and before.isspace():
                    return None
                closers.pop()
            elif char in _QUOTE_CLOSERS and not (char == '"' and before.isalnum()):
                closers.append(_QUOTE_CLOSERS[char])
            elif not (char in "'’" and before.isalnum()):    # an apostrophe
                return None
        quoted.append(bool(closers))
    return None if closers else quoted


def _paragraphs(text):
    """(`text` with one line per paragraph, of the same length, and the numbers of the lines
    that are not one whole paragraph), or None when the paragraphs are unknown (hard-wrapped
    without blank lines). A line that goes on in lower case in the next one is only a part of
    its paragraph. A blank-line block of a hard-wrapped text is one paragraph only when no
    line after its first is indented or starts with a dash."""
    lines = text.split("\n")
    inner = [k for k in range(1, len(lines)) if lines[k - 1].strip() and lines[k].strip()]
    lower = [k for k in inner if lines[k].lstrip()[0].islower()]
    if len(lower) <= HARD_WRAP_LOWER_SHARE * len(inner):
        return text, {part for k in lower for part in (k - 1, k)}
    if all(line.strip() for line in lines):
        return None
    joined, several = [], set()
    for filled, block in itertools.groupby(lines, key=lambda line: bool(line.strip())):
        block = list(block)
        if not filled:
            joined += block
            continue
        if any(line[0].isspace() or line[0] in _DASHES for line in block[1:]):
            several.add(len(joined))
        joined.append(" ".join(block))
    return "\n".join(joined), several


def _in_open_quotations(paragraphs):
    """The numbers of the paragraphs that can belong to a quotation an earlier one leaves open:
    all up to the one that closes it, or only the next one without quotation marks when
    none does.
    CLAUDE CODE: One mark closes all that are open, since each paragraph of a long quotation may
    open it again."""
    inside, still_open, unmarked = set(), {}, []   # still_open: {closing marks: paragraphs}
    for n, paragraph in enumerate(paragraphs):
        marks, own = re.findall('[«»„“”"]', paragraph), []
        for mark in marks:
            closed = [closers for closers in still_open if mark in closers]
            if own and mark in own[-1]:
                own.pop()
            elif closed:
                inside.update(range(min(still_open.pop(closers)[0] for closers in closed) + 1, n + 1))
            elif mark in "«„“":
                own.append(_QUOTE_CLOSERS[mark])
        for closers in own:
            still_open.setdefault(closers, []).append(n)
        if paragraph.strip() and not marks:
            unmarked.append(n)
    for n in itertools.chain(*still_open.values()):
        following = bisect.bisect(unmarked, n)
        inside.update(unmarked[following:following + 1])
    return inside


def book_marks(text, language):
    """One value per non-space character of `text`, which has the lines of a book in `language`:
    the number of its paragraph where the book's own marks make it narration
    (speaker_checks.speech_codes, or english_speech_codes) outside every quotation of the
    paragraph, else None, as everywhere in a paragraph with an unknown mark or possibly
    inside a quotation of an earlier one.
    Chunking changes only whitespace, so a chunk's marks are a slice of its book part's."""
    from speaker_checks import NARRATION, english_speech_codes, speech_codes
    text = str(text or "")
    plain, ranges = _plain_chars(text)
    marks = [None] * len(text)
    if language == "English":
        judged, codes = english_speech_codes(plain)
        paragraph = 0
        for k, char in enumerate(judged):
            paragraph += char == "\n"
            if codes[k] == NARRATION:
                first, end = ranges[k]
                marks[first:end] = [paragraph] * (end - first)
    elif (paragraphs := _paragraphs(plain)) is not None:
        judged, unsure = paragraphs
        lines = judged.split("\n")
        unsure |= _in_open_quotations(lines)
        codes, start = speech_codes(judged), 0
        for paragraph, line in enumerate(lines):
            quoted = None if paragraph in unsure else _quoted_chars(line)
            if quoted is not None:
                for k, inside in enumerate(quoted, start):
                    if codes[k] == NARRATION and not inside:
                        first, end = ranges[k]
                        marks[first:end] = [paragraph] * (end - first)
            start += len(line) + 1
    return [mark for char, mark in zip(text, marks) if not char.isspace()]


def _word_paragraphs(source_text, language, marks=None):
    """For each word of words(source_text): its paragraph in `marks` (book_marks of the
    characters of source_text in the book; without them those of source_text itself) when all
    of it is narration, else None."""
    if marks is None:
        marks = book_marks(source_text, language)
    elif len(marks) != len("".join(source_text.split())):
        raise ValueError("the marks are not those of the source text")
    values = iter(marks)
    by_char = [None if char.isspace() else next(values) for char in source_text]
    plain, ranges = _plain_chars(source_text)
    paragraphs = []
    for start, end, _ in _tokens(plain):
        found = [by_char[j] for i in range(start, end) for j in range(*ranges[i]) if not source_text[j].isspace()]
        paragraphs.append(None if None in found else found[0])
    return paragraphs


# CLAUDE CODE: The most words of narration in a row that repair_changed_words puts back, and the
# largest share of all words of a reply: one with more changes is no copy of the text.
MAX_REPAIRED_RUN = 3
MAX_REPAIRED_SHARE = 0.05


def repair_changed_words(source_text, entries, language, marks=None):
    """(entries, repairs): `entries`, a reply to source_text, with the words that it changed put
    back as the source writes them, and the (changed, put back) texts. Nothing is put back when
    that is more than MAX_REPAIRED_SHARE of the reply. `marks`: see restore_missing_text.

    CLAUDE CODE: An LLM that corrects a misprint of the book corrects it again when asked again.
    Only words changed one for one, inside an entry that has a copied word beside them, are put
    back, so that their speaker is known. Words that the reply left out or added are left for
    text_problems: a dropped "сказал он" would become part of the speech beside it. A reply that
    also added as many words to the speech looks like changed words, and text_problems does not
    see speakers: the marks tell the two apart, and where they do not make the words narration,
    only a single word is put back."""
    src = located_words(source_text)
    out = [(k, *located) for k, e in enumerate(entries) for located in located_words(e["text"])]
    narration = [paragraph is not None for paragraph in _word_paragraphs(source_text, language, marks)]
    runs = []
    for difference in word_differences([word for *_, word in src], [word for *_, word in out], language):
        (i1, i2), (j1, j2) = difference["src"], difference["out"]
        if (difference["op"] != "changed" or i2 - i1 != j2 - j1 or j2 - j1 > MAX_REPAIRED_RUN
                or out[j1][0] != out[j2 - 1][0]):
            continue
        # The words right before and after a difference are copied ones: is each in this entry narration?
        beside = [narration[i] for i, j in ((i1 - 1, j1 - 1), (i2, j2))
                  if 0 <= j < len(out) and out[j][0] == out[j1][0]]
        if all(narration[i1:i2]):
            fits = any(beside)
        else:
            # Between two words of narration it is a quotation, which the narrator reads.
            fits = i2 - i1 == 1 and (len(beside) == 2 or not all(beside))
        if fits:
            runs.append((i1, i2, j1, j2))
    if sum(j2 - j1 for _, _, j1, j2 in runs) > MAX_REPAIRED_SHARE * len(out):
        return entries, []
    entries, repairs = [dict(e) for e in entries], []
    for i1, i2, j1, j2 in reversed(runs):
        entry, start, end = entries[out[j1][0]], out[j1][1], out[j2 - 1][2]
        book = " ".join(strip_markup(source_text[src[i1][0]:src[i2 - 1][1]]).split())
        repairs.insert(0, (entry["text"][start:end], book))
        entry["text"] = entry["text"][:start] + book + entry["text"][end:]
    return entries, repairs


def _joined_runs(src, out, runs):
    """The missing runs [(i1, i2, j)] of src, with two of them as one where the first, or the second,
    can also be found missing beside the other: of "Император" and "Император Человечества" a
    reply with only the first can lack "Император" and, behind the next word, "Человечества"."""
    joined = []
    for i1, i2, j in runs:
        if joined:
            first, end, k = joined[-1]
            gap = i1 - end
            if gap == j - k and src[end:i1] == out[k:j]:
                if src[first:first + gap] == src[end:i1]:
                    joined[-1] = first + gap, i2, j
                    continue
                if src[i2 - gap:i2] == src[end:i1]:
                    joined[-1] = first, i2 - gap, k
                    continue
        joined.append((i1, i2, j))
    return joined


def _run_between_entries(src, src_owner, source_entries, out, owner, entries, i1, i2, j):
    """(i1, i2, j) of the missing run src[i1:i2] moved to where word j of the reply starts or
    ends an entry, or None when it lies inside one. `src_owner` and `owner` are the entries
    of the words of src and out.

    A run that begins or ends like the text beside it fits at several places: of "Да." and
    "Да." a reply with one of them lacks the first or the second. The place taken is the
    first where the run is whole entries and the reply's lines beside it have the speakers of
    their own entries, else the first with whole entries, with the speakers, or at all."""
    while i1 and j and src[i1 - 1] == src[i2 - 1] == out[j - 1]:
        i1, i2, j = i1 - 1, i2 - 1, j - 1
    places = [(i1, i2, j)]
    while i2 < len(src) and j < len(out) and src[i1] == src[i2] == out[j]:
        i1, i2, j = i1 + 1, i2 + 1, j + 1
        places.append((i1, i2, j))

    def fit(place):
        a, b, k = place
        whole = (a == 0 or src_owner[a - 1] != src_owner[a]) and (b == len(src) or src_owner[b - 1] != src_owner[b])
        # The reply's words between the first and the last place are the ones that can be of two entries.
        own = all(entries[owner[x]].get("speaker")
                  == source_entries[src_owner[x + (a if x < k else b) - k]].get("speaker")
                  for x in range(places[0][2], places[-1][2]))
        return whole and own, whole, own
    return max((p for p in places if p[2] in (0, len(out)) or owner[p[2] - 1] != owner[p[2]]), key=fit, default=None)


def restore_missing_text(source_text, entries, language, narrator="NARRATOR", source_entries=None, marks=None,
                         book_passage=None):
    """(entries, restored texts): `entries` with an entry added for each run of source words
    that word_differences (`language`) reports missing between two entries (or before the
    first or after the last). Every other difference is left for text_problems.

    CLAUDE CODE: The LLM drops short attributions ("– Где Ясарик? – сразу спросил Вальдор."
    lost "сразу спросил Вальдор"). Only a run that is narration by the book's own marks
    (book_marks) has an unambiguous speaker: it goes to the narrator, one entry per
    paragraph, with the instruct of the nearest narrator entry. `marks` are those of
    source_text's characters in the book; without them the paragraphs of source_text
    itself are judged. A run whose words the reply has elsewhere (moved, not lost) is left
    alone.

    With `source_entries` (the review, whose source_text is their texts joined by spaces)
    a run goes back with the speaker and instruct of the entry it came from
    (_run_between_entries), cut where that entry ends: the review drops whole short entries
    too, not only narration. With `book_passage`, the BookPassage of source_entries, a part
    stays out when leaving it out corrects the source (corrected_places): a passage the
    source has twice and the book once.
    """
    if source_entries is None:
        src, spans, src_owner = words(source_text), word_spans(source_text), None
        paragraphs = _word_paragraphs(source_text, language, marks)
    else:
        # Entry by entry: digits at the end of one and the start of the next would be one word.
        src, spans, src_owner, offset = [], [], [], 0
        for k, e in enumerate(source_entries):
            text = e.get("text", "")
            src += words(text)
            spans += [(offset + start, offset + end) for start, end in word_spans(text)]
            src_owner += [k] * (len(src) - len(src_owner))
            offset += len(text) + 1
    lists = [words(e.get("text", "")) for e in entries]
    out = [w for ws in lists for w in ws]
    owner = [k for k, ws in enumerate(lists) for _ in ws]
    differences = word_differences(src, out, language)
    added = " " + " | ".join(" ".join(out[slice(*d["out"])]) for d in differences if d["op"] != "missing") + " "
    narrators = [k for k, e in enumerate(entries) if e.get("speaker") == narrator]
    before = {}
    runs = [(*d["src"], d["out"][0]) for d in differences if d["op"] == "missing"]
    for i1, i2, j in runs if src_owner is None else _joined_runs(src, out, runs):
        if src_owner is not None and (moved := _run_between_entries(src, src_owner, source_entries, out, owner,
                                                                    entries, i1, i2, j)):
            i1, i2, j = moved
        if 0 < j < len(out) and owner[j - 1] == owner[j]:
            continue
        if f" {' '.join(src[i1:i2])} " in added or (src_owner is None and None in paragraphs[i1:i2]):
            continue
        next_entry = owner[j] if j < len(out) else len(entries)
        parts = paragraphs if src_owner is None else src_owner
        cuts = [i1] + [i for i in range(i1 + 1, i2) if parts[i] != parts[i - 1]] + [i2]
        for a, b in zip(cuts, cuts[1:]):
            if book_passage is not None:
                places, miscounted = corrected_places(book_passage, src, src[:a] + src[b:], language)
                if places is not None and not miscounted:
                    continue
            end = spans[b - 1][1]
            while end < len(source_text) and source_text[end] in _CLOSING_PUNCTUATION:
                end += 1
            text = " ".join(strip_markup(source_text[spans[a][0]:end]).split()).strip(_EDGE_MARKS)
            if src_owner:
                original = source_entries[src_owner[a]]
                speaker, instruct = original.get("speaker", narrator), original.get("instruct", NARRATOR_INSTRUCT)
                if src_owner.count(src_owner[a]) == b - a:
                    text = original["text"]
                # Behind the entries without words that it follows ("[Картинка: _1.jpg]").
                wordless = set(range(src_owner[i1 - 1] + 1 if i1 else 0, src_owner[a])) - set(src_owner)
                position = min((owner[j - 1] + 1 if j else 0) + len(wordless), next_entry)
            else:
                position = next_entry
                nearest = min(narrators, key=lambda k: (abs(k - position + 0.5), k), default=None)
                speaker = narrator
                instruct = entries[nearest].get("instruct") if nearest is not None else NARRATOR_INSTRUCT
            before.setdefault(position, []).append({"speaker": speaker, "text": text, "instruct": instruct})
    if not before:
        return entries, []
    result = []
    for k in range(len(entries) + 1):
        result += before.get(k, [])
        if k < len(entries):
            result.append(entries[k])
    return result, [e["text"] for k in sorted(before) for e in before[k]]


def count_restored_runs(reply_entries, entries):
    """How many runs of `entries` (restore_missing_text of reply_entries) are not in the reply."""
    replied = {id(e) for e in reply_entries}
    return sum(id(e) not in replied and (k == 0 or id(entries[k - 1]) in replied) for k, e in enumerate(entries))


def entry_origins(original_entries, new_entries, language):
    """For each new entry, the original entry of each of its words (matched_words), in order."""
    lists = [words(e.get("text", "")) for e in original_entries]
    new_lists = [words(e.get("text", "")) for e in new_entries]
    owner = [entry for entry, own in zip(original_entries, lists) for _ in own]
    matched = matched_words([w for own in lists for w in own], [w for own in new_lists for w in own], language)
    origins, end = [], 0
    for own in new_lists:
        start, end = end, end + len(own)
        origins.append([entry for k in range(start, end) if k in matched for entry in owner[slice(*matched[k])]])
    return origins


def carry_field(original_entries, new_entries, field, language):
    """Copy `field` from original entries to the new entries made from the same words: each
    takes the value of its first origin (entry_origins), or without one that of the new
    entry before it."""
    value = original_entries[0].get(field) if original_entries else None
    for entry, origins in zip(new_entries, entry_origins(original_entries, new_entries, language)):
        if origins:
            value = origins[0].get(field)
        if value is None:
            entry.pop(field, None)
        else:
            entry[field] = value
    return new_entries


# CLAUDE CODE: The lists are split at anchors, runs of this many equal words that each list
# has once, and only the parts between them are aligned. Shorter runs match by chance
# more often; longer ones leave larger parts where differences are close together.
_ANCHOR_WORDS = 4
# Largest part (source words x reply words) that _unequal_ranges aligns; its time and
# memory grow with this product. A larger part is split by difflib's equal runs.
_MAX_ALIGN_CELLS = 1_000_000


def word_differences(source_words, out_words, language):
    """Where `out_words` differ from `source_words` (both from words()), in source order:
    [{"op": "missing" | "extra" | "changed", "src": [i1, i2], "out": [j1, j2]}], with
    half-open word index ranges.

    Not differences: the same letters split into words differently (never joining or
    splitting digits), the same digit groups split into numbers differently ("40 000" as
    "40", "000"), and a number in digits on one side read on the other as
    ref_check.spell_numbers writes it in `language` (the `language` setting).
    """
    return [{"op": "extra" if i1 == i2 else "missing" if j1 == j2 else "changed", "src": [i1, i2], "out": [j1, j2]}
            for i1, i2, j1, j2, differs in _unequal_parts(source_words, out_words, language) if differs]


def _unequal_parts(source_words, out_words, language):
    """[(i1, i2, j1, j2, differs)] in order: the parts where the two lists do not have the same
    words. `differs` is False for a part that is only written differently (word_differences)."""
    shortest = min(len(source_words), len(out_words))
    head = 0
    while head < shortest and source_words[head] == out_words[head]:
        head += 1
    tail = 0
    while tail < shortest - head and source_words[-1 - tail] == out_words[-1 - tail]:
        tail += 1
    a, b = source_words[head:len(source_words) - tail], out_words[head:len(out_words) - tail]

    found, next_a, next_b = [], 0, 0
    for i, j in _anchors(a, b) + [(len(a), len(b))]:
        if i >= next_a and j >= next_b:
            first, out_first = head + next_a, head + next_b
            found += [(first + a1, first + a2, out_first + b1, out_first + b2, differs)
                      for a1, a2, b1, b2, differs in _align_part(a[next_a:i], b[next_b:j], language)]
        elif i - j != next_a - next_b:
            continue    # overlaps the previous anchor on another diagonal
        next_a, next_b = i + _ANCHOR_WORDS, j + _ANCHOR_WORDS
    return found


def matched_words(source_words, out_words, language):
    """{index in out_words: (i1, i2)}: the source words source_words[i1:i2] each word is matched
    with; words that are only written differently ("сорок", "два" for "42") have those of
    their whole part. Words that differ are left out."""
    matched, i, j = {}, 0, 0
    end = (len(source_words), len(source_words), len(out_words), len(out_words), True)
    for i1, i2, j1, j2, differs in _unequal_parts(source_words, out_words, language) + [end]:
        matched.update((j + k, (i + k, i + k + 1)) for k in range(j1 - j))
        if not differs:
            matched.update((k, (i1, i2)) for k in range(j1, j2))
        i, j = i2, j2
    return matched


def _in_common_words(lists, language):
    """The word lists with every part that two of them only write differently (word_differences)
    in the same words: letters are cut wherever one of the two cuts them, digits in groups,
    or as they read when the other list has them read."""
    def common(a, b):
        parts = _unequal_parts(a, b, language)
        for i1, i2, j1, j2, differs in reversed(parts):
            if differs:
                continue
            sides = a[i1:i2], b[j1:j2]
            numbers = [any(map(_is_number, side)) for side in sides]
            if all(numbers):
                same = [group for word in sides[0] for group in word.split()]
            elif any(numbers):
                same = sides[numbers.index(False)]
            else:
                letters = "".join(sides[0])
                cuts = sorted({end for side in sides for end in itertools.accumulate(map(len, side))})
                same = [letters[start:end] for start, end in zip([0, *cuts], cuts)]
            a, b = a[:i1] + same + a[i2:], b[:j1] + same + b[j2:]
        return a, b

    lists, before = list(lists), None
    while lists != before:
        before = list(lists)
        for x, y in itertools.combinations(range(len(lists)), 2):
            lists[x], lists[y] = common(lists[x], lists[y])
    return lists


def _word_counts(lists, language):
    """A Counter of the words of each word list, with numbers as they read in `language`, and a word
    made of words that another of the lists has ("противнас") as these."""
    lists = [Counter(part for word in side
                     for part in (words(spell_numbers(word, language)) if _is_number(word) else [word]))
             for side in lists]
    counts = []
    for k, side in enumerate(lists):
        known = set().union(*lists[:k], *lists[k + 1:])
        counts.append(Counter())
        for word, count in side.items():
            cut = {0: []}   # the words up to each place where the word can be cut
            for end in range(1, len(word) + 1):
                start = next((start for start in cut if word[start:end] in known), None)
                if start is not None:
                    cut[end] = [*cut[start], word[start:end]]
            for part in cut.get(len(word), [word]):
                counts[k][part] += count
    return counts


def words_beyond(book, original, language):
    """(first, last): how many words at the start and at the end of word list `original` stand
    beyond word list `book`, its passage of the book. The passage starts and ends at words the
    original has, so what the book has instead of the words beyond them is not known."""
    matched = matched_words(book, original, language)
    if not matched:
        return 0, 0
    first, last = min(matched), max(matched)
    return (first if original[0] != book[0] and matched[first][0] == 0 else 0,
            len(original) - 1 - last if original[-1] != book[-1] and matched[last][1] == len(book) else 0)


def corrected_places(book_passage, original, reply, language):
    """(places, miscounted words): whether word list `reply` only corrects word list `original`
    by its BookPassage. It does when `places` is a number and no word is miscounted.

    `places`: in how many of the places where the original and the passage differ the reply has
    the passage's words; None when it is not made of the two, which is at each place all words of
    the one or all words of the other, and between the places their common ones.

    CLAUDE CODE: Words that stand in the wrong place are two places, one without them and one
    with, so a reply could lose or double them there. Hence it must also have every word as
    often as one of the two or a number between. The right place can lie outside the passage, so
    against losing a word the book's words around the passage count too. The miscounted words
    are the others: {word: (how often the reply has it, how often the book)}.

    The reply must keep the original's words beyond the passage (words_beyond). They count
    against losing a word, not as the book's against doubling it: their right place can lie
    inside the passage."""
    passage, original, reply = _in_common_words((words(book_passage.text), original, reply), language)
    first, last = words_beyond(passage, original, language)
    before, after = original[:first], original[len(original) - last:]
    in_passage, in_original, in_reply, outside = _word_counts(
        (passage, original, reply, [*before, *after, *book_passage.around]), language)
    miscounted = {}
    for w in {**in_original, **in_passage, **in_reply}:
        if in_reply[w] < min(in_passage[w] + outside[w], in_original[w]):
            miscounted[w] = in_reply[w], in_passage[w] + outside[w]
        elif in_reply[w] > max(in_passage[w], in_original[w]):
            miscounted[w] = in_reply[w], in_passage[w]
    return _places_from_book(before + passage + after, original, reply, language), miscounted


def _places_from_book(book, original, reply, language):
    """The `places` of corrected_places, for lists in common words.

    CLAUDE CODE: One difference can often be aligned at several places ("да, да" for "да, да,
    да"), and only at some of them it is apart from the next one. So the reply may fit any
    alignment of the two lists that leaves the fewest words different."""
    n, m = len(original), len(book)
    cost = sum(i2 - i1 + j2 - j1 for i1, i2, j1, j2, _ in _unequal_parts(original, book, language))
    # An alignment that costs no more stays this close to the diagonals through both ends.
    spare = (cost - abs(m - n)) // 2
    low, high = min(0, m - n) - spare, max(0, m - n) + spare
    # left[i][j - i - low + 1]: the fewest different words of original[i:] and book[j:].
    never = n + m + 1
    left = [[never] * (high - low + 3) for _ in range(n + 2)]
    for i in range(n, -1, -1):
        for j in range(min(m, i + high), max(0, i + low) - 1, -1):
            d = j - i - low + 1
            if i == n and j == m:
                left[i][d] = 0
            else:
                equal = i < n and j < m and original[i] == book[j]
                left[i][d] = min(left[i + 1][d - 1] + 1, left[i][d + 1] + 1, left[i + 1][d] if equal else never)

    # reached[j]: {(how many words of the reply are used, whose words it has at the place that
    # is open): fewest places with the book's words}, where the alignment is at original[i], book[j].
    reached = {0: {(0, None): 0}}
    for i in range(n + 1):
        below = {}
        for j in range(max(0, i + low), min(m, i + high) + 1):
            if j not in reached:
                continue
            d, steps = j - i - low + 1, []
            if i < n and j < m and original[i] == book[j] and left[i + 1][d] == left[i][d]:
                steps.append((below, j + 1, original[i], None))
            if i < n and left[i + 1][d - 1] + 1 == left[i][d]:
                steps.append((below, j, original[i], "original"))
            if j < m and left[i][d + 1] + 1 == left[i][d]:
                steps.append((reached, j + 1, book[j], "book"))
            for (used, open_side), places in reached[j].items():
                for row, to, word, side in steps:
                    for taken in (None,) if side is None else (open_side,) if open_side else ("original", "book"):
                        if side != taken:
                            state = used, taken
                        elif used < len(reply) and reply[used] == word:
                            state = used + 1, taken
                        else:
                            continue
                        count = places + (open_side is None and taken == "book")
                        cell = row.setdefault(to, {})
                        cell[state] = min(count, cell.get(state, count))
        if i < n:
            reached = below
    return min((places for (used, _), places in reached.get(m, {}).items() if used == len(reply)), default=None)


def _anchors(a, b):
    """[(i, j)]: a[i:i + _ANCHOR_WORDS] equals b[j:j + _ANCHOR_WORDS] and occurs once in
    each list; the longest such sequence that is in order in both."""
    def occurring_once(side):
        positions = {}
        for i in range(len(side) - _ANCHOR_WORDS + 1):
            run = tuple(side[i:i + _ANCHOR_WORDS])
            positions[run] = None if run in positions else i
        return positions

    in_b = occurring_once(b)
    pairs = sorted((i, in_b[run]) for run, i in occurring_once(a).items()
                   if i is not None and in_b.get(run) is not None)
    # Longest increasing subsequence of j: ends[k] is the lowest j that ends one of length k + 1.
    ends, last, previous = [], [], []
    for index, (_, j) in enumerate(pairs):
        k = bisect.bisect_left(ends, j)
        ends[k:k + 1] = [j]
        last[k:k + 1] = [index]
        previous.append(last[k - 1] if k else None)
    chain, index = [], last[-1] if last else None
    while index is not None:
        chain.append(pairs[index])
        index = previous[index]
    return chain[::-1]


def _align_part(a, b, language):
    """_unequal_ranges of a and b; a part over _MAX_ALIGN_CELLS is first split at the
    equal runs difflib finds, and stays one difference when it finds none."""
    if a == b:
        return []
    if len(a) * len(b) <= _MAX_ALIGN_CELLS:
        return _unequal_ranges(a, b, language)
    opcodes = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    if len(opcodes) == 1:
        return [(0, len(a), 0, len(b), True)]
    return [(i1 + a1, i1 + a2, j1 + b1, j1 + b2, differs)
            for op, i1, i2, j1, j2 in opcodes if op != "equal"
            for a1, a2, b1, b2, differs in _align_part(a[i1:i2], b[j1:j2], language)]


def _is_number(word):
    return word[:1].isdecimal()


def _number_readings(side, language):
    """{index: words}: how each number of `side` reads in words."""
    readings = {}
    for i, word in enumerate(side):
        if _is_number(word):
            spoken = words(spell_numbers(word, language))
            if not any(map(_is_number, spoken)):
                readings[i] = spoken
    return readings


def _same_letters_end(a, b, x, y):
    """(i, j) of the shortest a[x:i] and b[y:j] that join into the same letters, or None."""
    i, j, left, right = x + 1, y + 1, a[x], b[y]
    while not (_is_number(a[i - 1]) or _is_number(b[j - 1])):
        if left == right:
            return i, j
        if len(left) < len(right) and right.startswith(left) and i < len(a):
            left += a[i]
            i += 1
        elif len(right) < len(left) and left.startswith(right) and j < len(b):
            right += b[j]
            j += 1
        else:
            break
    return None


def _same_groups_end(a, b, x, y):
    """(i, j) of the shortest runs of numbers a[x:i] and b[y:j] that have the same digit
    groups, or None."""
    if not (_is_number(a[x]) and _is_number(b[y])):
        return None
    i, j, left, right = x + 1, y + 1, a[x].split(), b[y].split()
    while left != right:
        if right[:len(left)] == left and i < len(a) and _is_number(a[i]):
            left += a[i].split()
            i += 1
        elif left[:len(right)] == right and j < len(b) and _is_number(b[j]):
            right += b[j].split()
            j += 1
        else:
            return None
    return i, j


def _unequal_ranges(a, b, language):
    """_unequal_parts of word lists a and b aligned with the fewest words of either list left
    different."""
    n, m = len(a), len(b)
    if not n or not m:
        return [(0, n, 0, m, True)]
    a_readings, b_readings = _number_readings(a, language), _number_readings(b, language)
    cost = [[n + m + 1] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]   # (previous x, previous y, it differs)
    cost[0][0] = 0

    def step(x, y, i, j, differs):
        if cost[x][y] + differs < cost[i][j]:
            cost[i][j] = cost[x][y] + differs
            back[i][j] = x, y, differs

    for x in range(n + 1):
        for y in range(m + 1):
            if x < n and y < m:
                if a[x] == b[y]:
                    step(x, y, x + 1, y + 1, False)
                for end in (_same_letters_end(a, b, x, y), _same_groups_end(a, b, x, y)):
                    if end:
                        step(x, y, *end, False)
            spoken = a_readings.get(x)
            if spoken and b[y:y + len(spoken)] == spoken:
                step(x, y, x + 1, y + len(spoken), False)
            spoken = b_readings.get(y)
            if spoken and a[x:x + len(spoken)] == spoken:
                step(x, y, x + len(spoken), y + 1, False)
            if x < n:
                step(x, y, x + 1, y, True)
            if y < m:
                step(x, y, x, y + 1, True)

    ranges, i, j, open_end = [], n, m, None
    while i or j:
        x, y, differs = back[i][j]
        if differs:
            open_end = open_end or (i, j)
        else:
            if open_end:
                ranges.append((i, open_end[0], j, open_end[1], True))
                open_end = None
            if a[x:i] != b[y:j]:
                ranges.append((x, i, y, j, False))
        i, j = x, y
    if open_end:
        ranges.append((0, open_end[0], 0, open_end[1], True))
    return ranges[::-1]


def _times(count):
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def _run_places(side, run):
    """Where the words `run` stand in the word list `side`; two places never share a word."""
    places, i = [], 0
    while i + len(run) <= len(side):
        if side[i:i + len(run)] == run:
            places.append(i)
            i += len(run)
        else:
            i += 1
    return places


class _Written:
    """The words of `entries` (`words`), and their text as the entries have it."""

    def __init__(self, entries):
        self.entries = entries
        located = [(k, *word) for k, e in enumerate(entries) for word in located_words(e.get("text", ""))]
        self.owner = [k for k, *_ in located]
        self.spans = [(start, end) for _, start, end, _ in located]
        self.words = [word for *_, word in located]

    def text(self, first, end):
        """The words from `first` to `end` with everything between them."""
        parts = []
        for k, group in itertools.groupby(range(first, end), key=self.owner.__getitem__):
            group = list(group)
            parts.append(str(self.entries[k]["text"])[self.spans[group[0]][0]:self.spans[group[-1]][1]])
        return " ".join(strip_markup(" ".join(parts)).split())

    def place(self, first, end):
        """The speaker of the entry where these words begin, and its text around them."""
        k, text = self.owner[first], str(self.entries[self.owner[first]]["text"])
        own = [j for j in range(max(0, first - 3), min(len(self.words), end + 3)) if self.owner[j] == k]
        start = self.spans[own[0]][0] if own[0] and self.owner[own[0] - 1] == k else 0
        stop = self.spans[own[-1]][1] if self.owner[own[-1] + 1:own[-1] + 2] == [k] else len(text)
        around = " ".join(strip_markup(text[start:stop]).split())
        cut = len(around) > 80 or stop < len(text) or self.owner[end - 1] != k
        return f"{self.entries[k].get('speaker')}: '{'…' if start else ''}{around[:80]}{'…' if cut else ''}'"

    def at_entries(self, first, end, low, high):
        """(first, end) of added words moved to where they start and end with an entry, or at least start with
        one, if they can stand there as well: of "Да. Нет. Да. Нет." for "Да. Нет." the middle two are as much
        added as the last two. The words added stay between `low` and `high`."""
        places = [(first, end)]
        for step in (-1, 1):
            a, b = first, end
            while (low < a and self.words[a - 1] == self.words[b - 1] if step < 0 else
                   b < high and self.words[a] == self.words[b]):
                a, b = a + step, b + step
                places.append((a, b))

        def fit(place):
            starts, ends = (j in (0, len(self.words)) or self.owner[j - 1] != self.owner[j] for j in place)
            return starts and ends, starts
        return max(places, key=fit)


def _added_words(source, reply, first, end):
    """The message for the words from `first` to `end` of `reply` (_Written) that the word list `source` does
    not have there. Those that it has elsewhere are named entry by entry: read too often, with the places of the
    reply that have them, or moved."""
    parts = []
    for _, group in itertools.groupby(range(first, end), key=reply.owner.__getitem__):
        own = list(group)
        start, stop = own[0], own[-1] + 1
        run = reply.words[start:stop]
        parts.append((start, stop, len(_run_places(source, run)), _run_places(reply.words, run)))
    if not any(known for *_, known, _ in parts):
        return f"words not in the source: '{reply.text(first, end)[:80]}'"
    messages = []
    for start, stop, known, places in parts[:3]:
        quoted = f"'{reply.text(start, stop)[:80]}'"
        if not known:
            messages.append(f"words not in the source: {quoted}")
        elif len(places) <= known:
            messages.append(f"words in another place than in the source: {quoted}")
        else:
            shown = places if len(places) <= 3 else [start]
            where = "; ".join(reply.place(j, j + stop - start) for j in shown)
            messages.append(f"words read {_times(len(places))}, in the source {_times(known)}: {quoted} ({where})")
    return "; ".join(messages) + (f"; and {len(parts) - 3} more" if len(parts) > 3 else "")


def quoted_differences(source_text, entries, language):
    """(difference, message) for each of the word_differences between `source_text` and the
    text of `entries`; the message quotes both as written."""
    source_text = str(source_text or "")
    source, spans, reply = words(source_text), word_spans(source_text), _Written(entries)
    differences = word_differences(source, reply.words, language)
    borders = [0, *(j for d in differences for j in d["out"]), len(reply.words)]
    for k, difference in enumerate(differences):
        (i1, i2), (j1, j2) = difference["src"], difference["out"]
        book = " ".join(strip_markup(source_text[spans[i1][0]:spans[i2 - 1][1]]).split())[:80] if i2 > i1 else ""
        if difference["op"] == "missing":
            yield difference, f"missing words: '{book}'"
        elif difference["op"] == "extra":
            yield difference, _added_words(source, reply, *reply.at_entries(j1, j2, borders[2 * k], borders[2 * k + 3]))
        else:
            yield difference, f"changed words: '{book}' -> '{reply.text(j1, j2)[:80]}'"


def text_problems(source_text, entries, language):
    """The messages of quoted_differences, at most MAX_FEEDBACK_PROBLEMS (empty list = the
    same words)."""
    return [message for _, message in itertools.islice(quoted_differences(source_text, entries, language),
                                                       MAX_FEEDBACK_PROBLEMS)]
