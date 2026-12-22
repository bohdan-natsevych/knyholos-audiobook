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

from ref_check import DIGIT_GROUPS, spell_numbers

# CLAUDE CODE: Version of the word comparison (word_differences).
CHECK_VERSION = 2

# CLAUDE CODE: A word is a run of digits, of Cyrillic letters or of other letters, so a
# word glued to the next one where the alphabet changes (plain-text exports drop the
# spaces around italics: "посылWarhammer 40,000всегда") splits as the LLM writes it.
_WORD = re.compile(r"\d+|[Ѐ-ӿ]+|[^\W\d_Ѐ-ӿ]+")
# CLAUDE CODE: Markup that plain-text book exports (e.g. RuLit .txt) leave in the
# text and that is never spoken: HTML entities ("&lt;Дом,&gt;" for "<Дом,>"; a
# mistyped one such as "&ggt;" counts as a separator) and image markers
# ("[Картинка: _4.jpg]"). The LLM writes the decoded text without the markers, so
# the word comparison sees what the markup stands for.
_MARKUP = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);|\[(?:Картинка|Image)\s*:[^\]\n]*\]")


def _plain_chars(text):
    """`text` with its markup replaced (strip_markup), plus for each character of the
    result the (start, end) range of `text` it comes from."""
    out, ranges, pos = [], [], 0
    for m in _MARKUP.finditer(text):
        out.extend(text[pos:m.start()])
        ranges.extend((i, i + 1) for i in range(pos, m.start()))
        token = m.group()
        decoded = html.unescape(token) if token.startswith("&") else ""
        if decoded == token:
            decoded = " "
        out.extend(decoded)
        ranges.extend([(m.start(), m.end())] * len(decoded))
        pos = m.end()
    out.extend(text[pos:])
    ranges.extend((i, i + 1) for i in range(pos, len(text)))
    return "".join(out), ranges


def strip_markup(text):
    """`text` with HTML entities decoded (a malformed one becomes a space) and image
    markers removed."""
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
        tokens.append((start, end, word))
    return tokens


def words(text):
    """Lower-case words of `text` (_WORD); punctuation and dashes separate words, ё counts
    as е, markup (strip_markup) is not a word. A number written in digit groups
    (ref_check.DIGIT_GROUPS) is one word, its groups separated by a space ("40 000")."""
    return [word for _, _, word in _tokens(strip_markup(text))]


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
    plain, ranges = _plain_chars(str(text or ""))
    return [(ranges[start][0], ranges[end - 1][1]) for start, end, _ in _tokens(plain)]


def align_words(a, b):
    """Index map from words of list b to aligned words of list a (only aligned words)."""
    mapping = {}
    for block in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            mapping[block.b + k] = block.a + k
    return mapping


def locate_passage(source_text, entries, min_share=0.8, before=(), after=(), language=None):
    """(start, end) character range of `source_text` that `entries` were made from: from the
    first to the last of their words that it has (matched_words). None when it has less than
    min_share of their words.

    `before` and `after` are the entries around them that were made from `source_text` too.
    Without these, a common word at the edge of `entries` that the source does not have there
    can be found in the text of their neighbours."""
    before, own, after = ([w for e in part for w in words(e.get("text", ""))] for part in (before, entries, after))
    # CLAUDE CODE: The marks at both ends keep the first and last word from being matched with
    # the same word at the ends of the source, far from the rest.
    matched = matched_words(words(source_text), ["\0", *before, *own, *after, "\0"], language)
    start = 1 + len(before)
    found = [matched[k] for k in range(start, start + len(own)) if k in matched]
    if not found or len(found) < min_share * len(own):
        return None
    spans = word_spans(source_text)
    return spans[found[0][0]][0], spans[found[-1][1] - 1][1]


# CLAUDE CODE: Dialogue dashes and quotation marks at the edges of restored text.
_EDGE_MARKS = "–—-«»„“”\"' "
# Punctuation that ends a restored run with its last word.
_CLOSING_PUNCTUATION = ".,!?…:;»“”\"')>]+"
NARRATOR_INSTRUCT = "Professional audiobook narration, neutral and even."


# CLAUDE CODE: The closing marks that end a quotation, by the mark that opens it.
_QUOTE_CLOSERS = {"«": "»", "„": "“”", "“": "”", '"': '"'}


# CLAUDE CODE: The restore fails closed: it takes a paragraph for narration only when it
# knows every dash and quotation mark in it, since speech_codes reads an unknown one as
# narration. Zero-width characters and BOMs are dropped before judging.
_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"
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
    that are no single paragraph), or None when the paragraphs are unknown (hard-wrapped
    without blank lines). A blank-line block of a hard-wrapped text is one paragraph only
    when no line after its first is indented or starts with a dash."""
    lines = text.split("\n")
    inner = [line.lstrip() for previous, line in zip(lines, lines[1:]) if previous.strip() and line.strip()]
    if sum(line[0].islower() for line in inner) <= HARD_WRAP_LOWER_SHARE * len(inner):
        return text, set()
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


def book_marks(text):
    """One value per non-space character of `text`, which has the book's lines: the number
    of its paragraph where the book's own marks make it narration
    (speaker_checks.speech_codes) outside every quotation of the paragraph, else None,
    as everywhere in a paragraph with an unknown mark.
    Chunking changes only whitespace, so a chunk's marks are a slice of its book part's."""
    from speaker_checks import NARRATION, speech_codes
    text = str(text or "")
    plain, ranges = _plain_chars(text)
    kept = [i for i, char in enumerate(plain) if char not in _ZERO_WIDTH]
    paragraphs = _paragraphs("".join(plain[i] for i in kept))
    marks = [None] * len(text)
    if paragraphs is not None:
        judged, several = paragraphs
        codes, start = speech_codes(judged), 0
        for paragraph, line in enumerate(judged.split("\n")):
            quoted = None if paragraph in several else _quoted_chars(line)
            if quoted is not None:
                for k, inside in enumerate(quoted, start):
                    if codes[k] == NARRATION and not inside:
                        first, end = ranges[kept[k]]
                        marks[first:end] = [paragraph] * (end - first)
            start += len(line) + 1
    return [mark for char, mark in zip(text, marks) if not char.isspace()]


def _word_paragraphs(source_text, marks):
    """For each word of words(source_text): its paragraph in `marks` (book_marks of the
    characters of source_text) when all of it is narration, else None."""
    values = iter(marks)
    by_char = [None if char.isspace() else next(values) for char in source_text]
    plain, ranges = _plain_chars(source_text)
    paragraphs = []
    for start, end, _ in _tokens(plain):
        found = [by_char[j] for i in range(start, end) for j in range(*ranges[i]) if not source_text[j].isspace()]
        paragraphs.append(None if None in found else found[0])
    return paragraphs


def _run_between_entries(src, out, owner, i1, i2, j):
    """(i1, i2, j) of the missing run src[i1:i2] moved to where word j of the reply starts or
    ends an entry (`owner` = the entry of each reply word), or None when it lies inside one.
    A run that begins or ends like the text beside it fits at several places: of "Он молчал."
    and "Он встал." a reply with only the second lacks "Он молчал" or "молчал. Он"."""
    for step in (1, -1):
        a, b, k = i1, i2, j
        while 0 < k < len(out) and owner[k - 1] == owner[k]:
            if step == 1 and b < len(src) and src[a] == src[b] == out[k]:
                a, b, k = a + 1, b + 1, k + 1
            elif step == -1 and a > 0 and src[a - 1] == src[b - 1] == out[k - 1]:
                a, b, k = a - 1, b - 1, k - 1
            else:
                break
        else:
            return a, b, k
    return None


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
    a run goes back with the speaker and instruct of the entry it came from, cut where
    that entry ends: the review drops whole short entries too, not only narration. With
    `book_passage`, the book's text of source_entries, each part goes back only when that
    takes the reply closer to it: a passage the source has twice and the book once does not.
    """
    if source_entries is None:
        src, spans, src_owner = words(source_text), word_spans(source_text), None
        if marks is None:
            marks = book_marks(source_text)
        elif len(marks) != len("".join(source_text.split())):
            raise ValueError("the marks are not those of the source text")
        paragraphs = _word_paragraphs(source_text, marks)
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
    book = None if book_passage is None else words(book_passage)
    restored_out, added_words = out, 0
    for difference in differences:
        (i1, i2), j = difference["src"], difference["out"][0]
        if difference["op"] != "missing":
            continue
        if src_owner is not None and (moved := _run_between_entries(src, out, owner, i1, i2, j)):
            i1, i2, j = moved
        if 0 < j < len(out) and owner[j - 1] == owner[j]:
            continue
        if f" {' '.join(src[i1:i2])} " in added or (src_owner is None and None in paragraphs[i1:i2]):
            continue
        position = owner[j] if j < len(out) else len(entries)
        parts = paragraphs if src_owner is None else src_owner
        cuts = [i1] + [i for i in range(i1 + 1, i2) if parts[i] != parts[i - 1]] + [i2]
        for a, b in zip(cuts, cuts[1:]):
            if book is not None:
                at = j + added_words
                longer = restored_out[:at] + src[a:b] + restored_out[at:]
                if word_distance(book, longer, language) >= word_distance(book, restored_out, language):
                    continue
                restored_out, added_words = longer, added_words + b - a
            end = spans[b - 1][1]
            while end < len(source_text) and source_text[end] in _CLOSING_PUNCTUATION:
                end += 1
            text = " ".join(strip_markup(source_text[spans[a][0]:end]).split()).strip(_EDGE_MARKS)
            if src_owner:
                original = source_entries[src_owner[a]]
                speaker, instruct = original.get("speaker", narrator), original.get("instruct", NARRATOR_INSTRUCT)
            else:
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


def carry_field(original_entries, new_entries, field):
    """Copy `field` from original entries to the new entries made from the same words.

    Each new entry takes the value of the original entry its first aligned word
    came from (or the previous new entry's value when none of its words align).
    """
    owner = []
    for i, entry in enumerate(original_entries):
        owner.extend([i] * len(words(entry.get("text", ""))))
    orig_words = [w for e in original_entries for w in words(e.get("text", ""))]
    new_lists = [words(e.get("text", "")) for e in new_entries]
    mapping = align_words(orig_words, [w for ws in new_lists for w in ws])
    position = 0
    value = original_entries[0].get(field) if original_entries else None
    for entry, ws in zip(new_entries, new_lists):
        first = next((mapping[k] for k in range(position, position + len(ws)) if k in mapping), None)
        if first is not None:
            value = original_entries[owner[first]].get(field)
        position += len(ws)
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
    ref_check.spell_numbers writes it in `language` (the TTS language setting).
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


def word_distance(source_words, out_words, language):
    """How many words of the two lists word_differences leaves different."""
    return sum(d[side][1] - d[side][0] for d in word_differences(source_words, out_words, language)
               for side in ("src", "out"))


def _in_finest_words(a, b, language):
    """Word lists a and b, with each part that is only written differently in the words of the
    side that has more of them ("людьми", "лекарствами" for a glued "людьмилекарствами")."""
    finest_a, finest_b, i, j = [], [], 0, 0
    for i1, i2, j1, j2, differs in _unequal_parts(a, b, language):
        part_a, part_b = a[i1:i2], b[j1:j2]
        if not differs:
            part_a = part_b = max(part_a, part_b, key=len)
        finest_a += a[i:i1] + part_a
        finest_b += b[j:j1] + part_b
        i, j = i2, j2
    return finest_a + a[i:], finest_b + b[j:]


def is_towards(source_words, before, after, language):
    """True when the change of word list `before` into `after` only takes it towards
    `source_words`: it takes away differences from the source and adds none.

    CLAUDE CODE: word_distance is a distance, so this is so when `after` lies on a shortest way
    from `before` to the source. Comparing where two alignments with the source differ would
    not tell: one difference can be aligned at several places ("да, да" for "да, да, да").
    The distances add up only when all three lists split their words the same way."""
    source_words, after = _in_finest_words(source_words, after, language)
    source_words, before = _in_finest_words(source_words, before, language)
    source_words, after = _in_finest_words(source_words, after, language)
    return (word_distance(before, after, language) + word_distance(source_words, after, language)
            <= word_distance(source_words, before, language))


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


def quoted_differences(source_text, entries, language):
    """(difference, message) for each of the word_differences between `source_text` and the
    text of `entries`; the message quotes both as written."""
    source_text = str(source_text or "")
    spans = word_spans(source_text)
    texts = [str(e.get("text", "")) for e in entries]
    written = [strip_markup(t[a:b]) for t in texts for a, b in word_spans(t)]
    for difference in word_differences(words(source_text), [w for t in texts for w in words(t)], language):
        (i1, i2), (j1, j2) = difference["src"], difference["out"]
        book = " ".join(strip_markup(source_text[spans[i1][0]:spans[i2 - 1][1]]).split())[:80] if i2 > i1 else ""
        reply = " ".join(written[j1:j2])[:80]
        if difference["op"] == "missing":
            yield difference, f"missing words: '{book}'"
        elif difference["op"] == "extra":
            yield difference, f"words not in the source: '{reply}'"
        else:
            yield difference, f"changed words: '{book}' -> '{reply}'"


def text_problems(source_text, entries, language):
    """The messages of quoted_differences, at most MAX_FEEDBACK_PROBLEMS (empty list = the
    same words)."""
    return [message for _, message in itertools.islice(quoted_differences(source_text, entries, language),
                                                       MAX_FEEDBACK_PROBLEMS)]
