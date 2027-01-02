"""Compares the whole book with the lines the app would read.

Script generation and review check every LLM reply against its own part of the book
(script_check). What goes wrong between two parts, and what is edited afterwards, only the
comparison of the whole book shows.
"""
import hashlib
import itertools
import json
import re
from collections import Counter

from script_check import _CLOSING_PUNCTUATION, has_word, located_words, word_differences

# CLAUDE CODE: Version of the content of CHECK_FILE (ProjectManager._compare_with_book).
FORMAT = 3
CHECK_FILE = "text_check.json"
# Characters of the book quoted on each side of a discrepancy.
CONTEXT_CHARS = 60
# A discrepancy quotes longer words by their start and end.
QUOTED_CHARS = 300
OTHER_BOOK = ("The lines were made from another book: generate the script again, or open the project of "
              "these lines.")
KINDS = ("missing", "moved", "extra", "repeated", "changed")

# CLAUDE CODE: Missing words that the lines have elsewhere were moved there, but a phrase of fewer
# than MOVED_ANYWHERE_WORDS words only within MOVED_WITHIN_WORDS words of its place: "спросил он"
# missing in one chapter and extra in another is two mistakes.
MOVED_ANYWHERE_WORDS = 4
MOVED_WITHIN_WORDS = 200
# CLAUDE CODE: Two texts of more than ALIGNED_WORDS words each that share fewer than SHARED_RUNS of
# their runs of RUN_LETTERS letters are different books. Comparing these word by word would take
# seconds and give hundreds of chance matches. Letters, because a book whose words are only cut
# differently is the same book.
ALIGNED_WORDS = 10_000
RUN_LETTERS = 20
SHARED_RUNS = 0.1

_SENTENCE_BREAK = re.compile(r"[.!?…:\n–—]")
SUMMARY_LINES = 10
SUMMARY_QUOTE_CHARS = 80


class _Text:
    """The words of a list of texts (the book, or one text per row) and where each stands.
    Each text is read on its own, so digits at the end of one and the start of the next
    stay two numbers."""

    def __init__(self, texts):
        self.texts = [str(text or "") for text in texts]
        self.words, self.places = [], []    # places: (row, first character, end) of each word
        for row, text in enumerate(self.texts):
            for start, end, word in located_words(text):
                self.words.append(word)
                self.places.append((row, start, end))

    def edge(self, k):
        """How well a quotation can start or end before word k: 2 where a text does, 1 where a
        sentence or a speech does, else 0."""
        if k in (0, len(self.words)) or self.places[k - 1][0] != self.places[k][0]:
            return 2
        row, start, _ = self.places[k]
        return int(bool(_SENTENCE_BREAK.search(self.texts[row], self.places[k - 1][2], start)))

    def rows(self, start, end):
        return sorted({row for row, _, _ in self.places[start:end]})

    def spans(self, start, end):
        """[(row, first, last character)] of the words start:end as written, with the
        punctuation that closes them."""
        spans = []
        for row, places in itertools.groupby(self.places[start:end], key=lambda place: place[0]):
            places, text = list(places), self.texts[row]
            last = places[-1][2]
            while last < len(text) and text[last] in _CLOSING_PUNCTUATION:
                last += 1
            spans.append((row, places[0][1], last))
        return spans

    def quote(self, start, end):
        return " ".join(self.texts[row][first:last] for row, first, last in self.spans(start, end))


def _shortened(text):
    """`text`, or its start and end when it has more than QUOTED_CHARS characters."""
    if len(text) <= QUOTED_CHARS:
        return text
    half = (QUOTED_CHARS - len(" … ")) // 2
    return f"{text[:half]} … {text[-half:]}"


def _places(text, other, start, end, at, before, after):
    """[(start, end, at)]: every place of a run of words of `text` that `other` lacks at its word
    `at`. A run that begins or ends like the words beside it has several: of "Он ждал. Он ушёл."
    a text with only "Он ушёл." lacks "Он ждал" or "ждал Он". `before` and `after` are where the
    neighbouring differences end and start, as (word of text, word of other)."""
    words, others = text.words, other.words
    while start - 1 > before[0] and at - 1 > before[1] and words[start - 1] == words[end - 1] == others[at - 1]:
        start, end, at = start - 1, end - 1, at - 1
    places = [(start, end, at)]
    while end + 1 < after[0] and at + 1 < after[1] and words[start] == words[end] == others[at]:
        start, end, at = start + 1, end + 1, at + 1
        places.append((start, end, at))
    return places


def _best(text, other, places):
    """The place that quotes whole rows or sentences; the last one of equal places."""
    return max(places, key=lambda p: (text.edge(p[0]) + text.edge(p[1]) + other.edge(p[2]), p))


def _is_copy(words, place):
    """Whether the run of words at `place` equals the words right before or after it."""
    start, end, _ = place
    size = end - start
    return words[start:end] in (words[max(0, start - size):start], words[end:end + size])


def _are_different_books(a, b):
    """Whether two word lists have too little in common to be the same book (SHARED_RUNS),
    judged by 200 runs from all over `b`."""
    if min(len(a), len(b)) <= ALIGNED_WORDS:
        return False
    a, b = ("".join(words).replace(" ", "") for words in (a, b))    # "40 000" is one word
    starts = range(0, len(b) - RUN_LETTERS + 1, max(1, len(b) // 200))
    return sum(b[k:k + RUN_LETTERS] in a for k in starts) < SHARED_RUNS * len(starts)


def made_from_another_book(book_text: str, lines: list[dict]) -> bool:
    """Whether book_discrepancies takes the lines for those of another book."""
    return _are_different_books(*(_Text(texts).words for texts in ([book_text], [line.get("text") for line in lines])))


def _kinds(book, read, language):
    """[(kind, (first, end) word of the book, (first, end) word of the lines)] in book order."""
    differences = word_differences(book.words, read.words, language)
    found, missing, extra = [], [], []
    # CLAUDE CODE: No difference before the first one or after the last one.
    ends = [(-1, -1), *((d["src"][1], d["out"][1]) for d in differences)]
    starts = [*((d["src"][0], d["out"][0]) for d in differences[1:]), (len(book.words) + 1, len(read.words) + 1)]
    for difference, before, after in zip(differences, ends, starts):
        (i1, i2), (j1, j2) = difference["src"], difference["out"]
        if difference["op"] == "changed":
            found.append(("changed", (i1, i2), (j1, j2)))
        elif difference["op"] == "missing":
            missing.append(_places(book, read, i1, i2, j1, before, after))
        else:
            places = _places(read, book, j1, j2, i1, before[::-1], after[::-1])
            copies = [place for place in places if _is_copy(read.words, place)]
            if copies:
                start, end, at = _best(read, book, copies)
                found.append(("repeated", (at, at), (start, end)))
            else:
                extra.append(places)

    by_words = {}
    for n, places in enumerate(extra):
        for place in places:
            by_words.setdefault(tuple(read.words[place[0]:place[1]]), []).append((n, place))
    moved = set()
    for places in missing:
        size = places[0][1] - places[0][0]
        options = []
        for place in places:
            for n, there in by_words.get(tuple(book.words[place[0]:place[1]]), []):
                distance = abs(extra[n][0][2] - places[0][0])
                if n not in moved and (size >= MOVED_ANYWHERE_WORDS or distance <= MOVED_WITHIN_WORDS):
                    whole = sum(map(book.edge, place[:2])) + sum(map(read.edge, there[:2]))
                    options.append((distance, n, -whole, place, there))
        if options:
            _, n, _, place, there = min(options)
            moved.add(n)
            found.append(("moved", place[:2], there[:2]))
        else:
            start, end, at = _best(book, read, places)
            found.append(("missing", (start, end), (at, at)))
    for n, places in enumerate(extra):
        if n not in moved:
            start, end, at = _best(read, book, places)
            found.append(("extra", (at, at), (start, end)))
    return sorted(found, key=lambda record: record[1:])


def _compared(book_text, lines, language):
    """(the _Text of the book, that of the lines, whether they are of different books, [(id, kind, (first, end) word of
    the book, (first, end) word of the lines)])."""
    book, read = _Text([book_text]), _Text([line.get("text") for line in lines])
    other_book = _are_different_books(book.words, read.words)
    found = ([("changed", (0, len(book.words)), (0, len(read.words)))] if other_book
             else _kinds(book, read, language))
    records = []
    for kind, (i1, i2), (j1, j2) in found:
        identity = json.dumps([kind, [i1, i2], book.words[i1:i2], read.words[j1:j2]], ensure_ascii=False)
        records.append((hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16], kind, (i1, i2), (j1, j2)))
    return book, read, other_book, records


def can_put_back(discrepancy: dict) -> bool:
    """Whether corrected_rows can correct this record of book_discrepancies, judged by its kind and rows only."""
    return not discrepancy.get("other_book") and (
        discrepancy["kind"] == "missing" or discrepancy["kind"] != "moved" and len(discrepancy["rows"]) == 1)


def corrected_rows(book_text: str, lines: list[dict], language: str | None, discrepancy_id: str) -> dict[int, str] | None:
    """{row: its new text} that takes the discrepancy `discrepancy_id` of book_discrepancies away: missing words go
    behind the word before them (without one: in front of the first word), changed words become those of the book, extra
    and repeated ones are cut out. None when it has to be corrected by hand: for "moved", for lines of another book, for
    changed, extra and repeated words in more than one row, and when the corrected lines do not have exactly this
    difference less."""
    book, read, other_book, found = _compared(book_text, lines, language)
    match = next((record for record in found if record[0] == discrepancy_id), None)
    if other_book or not match or match[1] == "moved":
        return None
    _, kind, (i1, i2), (j1, j2) = match
    words = None
    if i2 > i1:
        [(_, start, end)] = book.spans(i1, i2)
        words = " ".join(book.texts[0][start:end].split())
    if kind == "missing":
        if j1:
            [(row, _, at)] = read.spans(j1 - 1, j1)
            insert = f" {words}"
        elif read.words:
            row, at, _ = read.places[0]
            insert = f"{words} "
        else:
            return None
        text = read.texts[row]
        corrected = {row: text[:at] + insert + text[at:]}
    else:
        spans = read.spans(j1, j2)
        if len(spans) != 1:
            return None
        [(row, start, end)] = spans
        text = read.texts[row]
        if kind == "changed":
            corrected = {row: text[:start] + words + text[end:]}
        else:
            head = text[:start].rstrip()
            corrected = {row: head + text[end:] if head else text[end:].lstrip()}
    new = [{**line, "text": corrected.get(n, line.get("text"))} for n, line in enumerate(lines)]
    left = Counter(record[0] for record in _compared(book_text, new, language)[3])
    return corrected if left == Counter(record[0] for record in found) - Counter([discrepancy_id]) else None


def book_discrepancies(book_text: str, lines: list[dict], language: str | None) -> list[dict]:
    """Every place where the words of `lines` (lines of chunks.json or script entries, in order) are not
    those of the book, in book order; the allowed differences are those of
    script_check.word_differences.

    `kind`: "missing"; "extra"; "changed"; "repeated", extra words that equal those right before
    or after them; "moved", missing words that the lines have at another place (MOVED_WITHIN_WORDS).
    `book`: the character range of the words in book_text with their closing punctuation, None for
    extra and repeated words; `book_text` and `line_text`: the words as written (_shortened);
    `context`: `book_text` with CONTEXT_CHARS characters of the book on each side;
    `context_range`: the character range of `book_text` in it, for extra and repeated words the
    empty range where they stand.
    `rows` and `uids`: the lines with the words; for missing words the line that lacks them, or
    the two lines they are missing between. A script entry has no uid.
    `id` depends on the kind, the place in the book and the words only.

    Lines made from another book (_are_different_books) are one "changed" record of all words,
    with "other_book": True. It quotes only the first CONTEXT_CHARS characters of both texts, and
    `book` is the range of that quotation."""
    book, read, other_book, found = _compared(book_text, lines, language)
    book_text = book.texts[0]
    discrepancies = []
    for identity, kind, (i1, i2), (j1, j2) in found:
        line_text = read.quote(j1, j2)
        if i2 > i1:
            [(_, start, end)] = book.spans(i1, i2)
            if other_book:
                end, line_text = min(end, start + CONTEXT_CHARS), line_text[:CONTEXT_CHARS]
        else:
            start = end = book.spans(i1 - 1, i1)[0][2] if i1 else 0
        # CLAUDE CODE: Without a word in any line, the first line stands for all of them.
        rows = read.rows(j1, j2) or read.rows(max(0, j1 - 1), j1 + 1) or [0][:len(lines)]
        before, words = book_text[max(0, start - CONTEXT_CHARS):start], _shortened(book_text[start:end])
        discrepancies.append({
            "id": identity,
            "kind": kind,
            **({"other_book": True} if other_book else {}),
            "book": [start, end] if i2 > i1 else None,
            "book_text": words,
            "line_text": _shortened(line_text),
            "context": before + words + book_text[end:end + CONTEXT_CHARS],
            "context_range": [len(before), len(before) + len(words)],
            "rows": rows,
            "uids": [lines[row]["uid"] for row in rows if lines[row].get("uid")],
        })
    return discrepancies


def lines_digest(lines: list[dict]) -> str:
    """SHA-256 of the uids and texts of the lines, in order."""
    pairs = [[line.get("uid") or None, line.get("text") or ""] for line in lines]
    return hashlib.sha256(json.dumps(pairs).encode("ascii")).hexdigest()


def lost_its_speaker(line: dict) -> bool:
    """A line of a script chunk that the LLM could not script ("fallback") while its speaker is the
    narrator and not marked fine. A line that got a character keeps the mark, so it is one again when
    it is given back to the narrator."""
    return bool(line.get("fallback") and line.get("speaker") == "NARRATOR" and not line.get("speaker_ok")
                and not line.get("heading") and has_word(line.get("text")))


def fallback_lines(lines: list[dict]) -> list[dict]:
    """Those of the lines that lost_its_speaker."""
    return [line for line in lines if lost_its_speaker(line)]


def lost_speakers(count: int) -> str:
    """How many lines lost_its_speaker, for a log."""
    return f"Text check: {count} line(s) lost their speakers in a failed script chunk."


def report(book_text: str | None, lines: list[dict], language: str | None) -> str:
    """The text check of a new script for a log; `book_text` is empty when the book is gone."""
    result = (summary(book_discrepancies(book_text, lines, language)) if book_text
              else "Text check: not done, the book file is missing.")
    lost = len(fallback_lines(lines))
    return result + (f"\n{lost_speakers(lost)}" if lost else "")


def summary(discrepancies: list[dict]) -> str:
    """The result of book_discrepancies for a log."""
    if not discrepancies:
        return "Text check: the lines have every word of the book."

    def quote(text):
        return " ".join(text.split())[:SUMMARY_QUOTE_CHARS]
    kinds = Counter(d["kind"] for d in discrepancies)
    counts = ", ".join(f"{kinds[kind]} {kind}" for kind in KINDS if kinds[kind])
    listed = [f"Text check: {len(discrepancies)} discrepancies ({counts})"]
    for d in discrepancies[:SUMMARY_LINES]:
        place = f"at {d['book'][0]}" if d["book"] else f"in row {d['rows'][0] + 1}"
        listed.append(f"  {d['kind']} {place}: '{quote(d['book_text'])}' / '{quote(d['line_text'])}'")
    return "\n".join(listed)
