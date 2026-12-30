"""CLAUDE CODE: Check that a rendered clip speaks its line, to the end.

A TTS model can end a clip before the end of its line (sampling can emit the
end-of-speech token early, more often on long lines). Whisper transcribes the
last seconds of each clip on the CPU while the GPU keeps rendering; a clip
whose last words are not heard fails its check, so the render retries it and
a final export refuses it until a new take passes or this one is accepted in the Editor.

Drama 3 clips get the whole-line check instead (whole=True, policy "whole_line"): Whisper hears the
whole clip, which also catches skipped words, repeated phrases and drawn-out
sounds or silences that keep the line's ending (whole_line_problem).
"""
import bisect
import collections
import difflib
import functools
import re
import string
import threading
import unicodedata
from dataclasses import dataclass, field, replace
from fractions import Fraction

import config_store
import ref_check
import spoken_forms

# Under the ending policy, lines with fewer words are not checked: they practically
# never end early, and Whisper is unreliable on sub-second clips. The whole-line
# policy checks every line with a word.
MIN_WORDS = 3
# The line's ending is its last TAIL_WORDS words. Whisper writes numbers as
# digits and mishears invented names, so words are compared fuzzily.
TAIL_WORDS = 4
TAIL_MATCH = 0.7
LAST_WORD_MATCH = 0.6
# Whisper sometimes returns only the last phrase of a window, so a clip that ends early in the first window is heard
# again in the second before it fails; any other result of the first window is final.
TAIL_WINDOWS_SECONDS = (20, 12)
# Whole-line check: share of the line's words that must be heard; most words
# heard (times the line's words, plus a few Whisper may add); and the slowest
# speech that is not drawn out (characters per second, plus slack for pauses).
WHOLE_MIN_COVERAGE = 0.85
MAX_EXTRA_WORDS = (1.25, 2)
MIN_CHARS_PER_SECOND = 5.0
SLACK_SECONDS = 3.0
# Words heard in one place that are not in the line: Drama 3 loops back to an
# earlier phrase or speaks a junk word (e.g. before an invented name). A run of
# REPEAT_RUN_WORDS such words fails the clip; inside the line, so does a single
# one of at least JUNK_WORD_LETTERS letters (Whisper's own slips are short
# function words, or a sign-off after the end of the clip). A single added number or negation is a protected word.
REPEAT_RUN_WORDS = 3
JUNK_WORD_LETTERS = 3
# Line words not heard in one place inside the line: a dropped phrase fails the
# clip even when coverage stays above WHOLE_MIN_COVERAGE (e.g. Drama 3 re-reads
# the text before a mid-sentence cut instead of the words after it, and Whisper
# writes the repeat once). Laughter ("ха-ха") that Whisper does not write and a
# hyphenated name heard as one word stay below DROPPED_RUN_LETTERS or match.
DROPPED_RUN_WORDS = 2
DROPPED_RUN_LETTERS = 8
# Heard words that say the letters of a stretch of the line with other word
# boundaries count as the line's words: a word glued in the book ("всякойпоследовательности"),
# "не правда" heard as "неправда", an invented name heard as several words. At most
# RESPLIT_LETTERS letters on either side may differ, fewer than a junk word
# (JUNK_WORD_LETTERS) or a dropped phrase (DROPPED_RUN_LETTERS) has.
RESPLIT_LETTERS = 2
# Heard words stand for the foreign words of a stretch (_without_foreign) while they have over the first share of their
# letters (fewer: words of them were dropped) and at most the second plus the third ("Skype": «скайпу», "x": «икс»;
# more: other words were added).
FOREIGN_LETTERS = (0.5, 1.5, 3)
# How like its French reading (_without_silent_ending) a foreign word is heard to count as heard.
FRENCH_MATCH = 0.7
# Units of a line (_units): an identifier joins letters and digits ("KRRJ-1211", "Альфа-Ро-25", "MP3", three digit
# groups or more: "8-800-555-35-35"); two digit groups are a pair of numbers, a code when they are no range ("12-12").
# Whisper cannot write an invented code reliably: it groups the digits its own way or loops on them. So an identifier
# is one unit, said by its letters and digits in order however they are grouped (_letters_span); one that was not
# heard as written makes the clip uncertain, not failed. Lines with one are heard with digits allowed
# (ref_check.transcribe); made to spell them, Whisper loops. A number is one unit too (spoken_forms.Num), said by its
# meaning or by its digits (spoken_forms.says_number); one with another meaning, or a number the line does not have,
# is a protected word.
_ID_TOKEN = re.compile(r"\(?[^\W_]+\)?(?:[-\u2010\u2011\u2013/.]\(?[^\W_]+\)?)*")
_ID_SEPARATOR = re.compile(r"[-\u2010\u2011\u2013/.]")
# A telephone number written with spaces: «8 916 123-45-67», "(212) 555-0134".
_PHONE = re.compile(r"(?<![\w.,-])(?:\+?\d{1,2}[ \u00a0-])?(?:\(\d{3,5}\)|\d{3,5})[ \u00a0](?:\d{2,3}-\d{2}-\d{2}|\d{3}-\d{4})"
                    r"(?![\w-])")
_DIGIT_PAIR = re.compile(r"\d+[-\u2010\u2011\u2013]\d+")
# Protected words (M10): a negation that the transcript lost or added, or a number that it says with another meaning,
# reverses or changes the sense of a line whose other words are all heard. Whisper cannot always tell such a word
# from its neighbours, so the clip is uncertain, not failed. English "n't" and "cannot" stand for "not".
NEGATIONS = {
    "ru": set("не ни нет нету без безо нельзя никто никого никому никем ником ничто ничего ничему ничем никогда нигде "
              "никуда ниоткуда никак никакой никакая никакое никакие никакого никакую никаких никаким никакими "
              "никакому ничей ничья ничье ничьи ничьего".split()),
    "en": {"not", "no", "never", "without", "nobody", "nothing", "none", "nor", "neither", "nowhere"}}
_NOT_CONTRACTION = {"en": re.compile(r"n['\u2019]t\b|\bcannot\b", re.IGNORECASE)}
# The negation that a word stands for: unstressed «ни» sounds as «не» (books mix them up: «кто бы не»), «нету» is «нет».
_NEGATION_FORMS = {"ru": {"ни": "не", "нету": "нет", "безо": "без"}}
# A negation glued to the word after it, as Russian writes «не» before many words and Whisper often does, or a
# negating prefix ("impossible", «безопасный»): it counts where the other text has that word without it
# (_NEGATION_REST_MATCH alike, a rest under _NEGATION_FUZZY_LETTERS letters the same) and at least
# _NEGATION_REST_LETTERS letters remain. {prefix: the negation it is}.
_NEGATION_PREFIXES = {"ru": {"не": "не", "ни": "не", "без": "без", "бес": "без"},
                      "en": {p: "not" for p in ("un", "in", "im", "il", "ir", "dis", "non")}}
_NEGATION_REST_LETTERS = 3
_NEGATION_REST_MATCH = 0.8
_NEGATION_FUZZY_LETTERS = 5
# The tokens of units in the compared words (_compared): no normalized word begins with these characters. A number
# that the transcript has and the line does not keeps _NUMBER and its key; the line's units are _UNIT and their place.
_NUMBER, _UNIT = "\x01", "\x02"
_WORD = re.compile(r"[^\W_]+(?:['\u2019\u02bc][^\W_]+)*")
# Kinds that do not come from the words heard: a second hearing cannot change them.
_NOT_HEARD = ("too long",)
# CLAUDE CODE: The project file of the hearings of identifiers confirmed for the book (M09): {identifier as the line
# writes it: [heard form, ...]}.
CONFIRMED_FILE = "recognition_variants.json"


def _words(text, language=None):
    """Normalized words of `text`."""
    return ref_check._normalize(text, language).split()


def check_result(outcome, kind, at=None):
    """A CheckResult: `outcome` "failed" (the clip is wrong) or "uncertain" (the check cannot tell, e.g. a misheard
    identifier), `kind` ("ends early", "misses words", "repeats words", "extra words", "too long", "identifier",
    "protected word", "latin word") and `at`, the index of the first line word involved (the line split at white
    space), or None."""
    return {"outcome": outcome, "kind": kind, "at": at}


@functools.lru_cache(maxsize=1 << 16)
def _ratio(a, b):
    """How alike two compared words are; a unit is like nothing but itself."""
    if a == b:
        return 1.0
    if a[:1] in (_NUMBER, _UNIT) or b[:1] in (_NUMBER, _UNIT):
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


@dataclass
class _Unit:
    """A word of a text, or one of its units: a number ("num", `num`), an identifier ("id", `key` its letters and
    digits), an "abbreviation" (`readings` as word lists) or an "acronym" (`key`). `token`: its word in the first
    alignment; `surface`: its normalized words as written; `tokens`: the whitespace-separated words of the text that
    it stands for; `maybe`: a number that may also be a word, "roman" (a Roman numeral, said as itself by the same
    letters: "MIX" by "mix") or "word" («семью», said as itself by a word like it: «семья»); `written`: an identifier
    as the line writes it."""
    kind: str
    token: str
    surface: list
    tokens: frozenset
    num: object = None
    key: str = ""
    readings: tuple = ()
    maybe: str = ""
    written: str = ""


def _gap(text):
    """What stands between two items of a text (spoken_forms.numbers)."""
    if text in ("-", "\u2010", "\u2011"):
        return ""
    text = text.strip()
    if not text:
        return ""
    if set(text) <= set("-\u2010\u2011\u2013\u2014 "):
        return "dash"
    return "comma" if text == "," else "stop"


def _number_token(num):
    """The compared word of a number: numbers with the same one say the same (spoken_forms.says_number)."""
    return _NUMBER + num.key + (f" {spoken_forms.written(num)}" if spoken_forms.written(num) else "")


def _digits_of(num):
    return re.sub(r"\D", "", num.digits) or str(num.value)


def _units(text, language, line):
    """(units of `text` in order, its whitespace tokens with stress marks taken out and stammers joined). `line`: the
    text of the line, whose identifiers are units; a transcript's weak zero ("oh") beside a number is a digit."""
    lang = config_store.LANGUAGE_CODES.get(language)
    tokens = [spoken_forms.unstammered(t.translate(ref_check.WITHOUT_STRESS).replace("+", ""))
              for t in str(text or "").split()]
    work = " ".join(tokens)
    starts, pos = [], 0
    for token in tokens:
        starts.append(pos)
        pos += len(token) + 1

    def owners(start, end):
        first = max(bisect.bisect_right(starts, start) - 1, 0)
        return frozenset(range(first, max(bisect.bisect_right(starts, max(start, end - 1)) - 1, first) + 1))

    spans = []

    def free(start, end):
        return all(end <= s or start >= e for s, e, *_ in spans)

    if line:
        spans += [(s, e, "id", None) for s, e in find_identifiers(work) if not _DIGIT_PAIR.fullmatch(work[s:e])]
    for s, e, num in spoken_forms.digit_numbers(work, language):
        if free(s, e):
            spans.append((s, e, "num", num))
    for form in spoken_forms.forms(work, language):
        if free(form.start, form.end):
            spans.append((form.start, form.end, form.kind, form))
    items, pos = [], 0

    def words_between(a, b):
        for m in _WORD.finditer(work, a, b):
            items.extend((m.start(), m.end(), "word", w, [w])
                         for w in ref_check._normalize(m.group(), language, spell=False).split())

    for s, e, kind, payload in sorted(spans, key=lambda span: span[0]):
        words_between(pos, s)
        items.append((s, e, kind, payload, ref_check._normalize(work[s:e], language, spell=False).split()))
        pos = e
    words_between(pos, len(work))
    if line:
        # A capital letter after a code, apart from it, is a letter of it ("MT-28 B"); English "I" is a word.
        joined = []
        for item in items:
            letter = work[item[0]:item[1]]
            if joined and joined[-1][2] == "id" and item[2] == "word" and len(letter) == 1 and letter.isupper() \
                    and not (lang == "en" and letter == "I") and not work[joined[-1][1]:item[0]].strip():
                joined[-1] = (joined[-1][0], item[1], "id", None, joined[-1][4] + item[4])
            else:
                joined.append(item)
        items = joined
    else:
        # A transcript has no pairs (spoken_forms.numbers): its two numbers joined by a dash are two units.
        items = [part for item in items for part in (
            [(item[0], item[1], "num", replace(item[3].parts[0], sign=item[3].sign), [_digits_of(item[3].parts[0])]),
             (item[1], item[1], "num", replace(item[3].parts[1], mark=item[3].mark, after_dash=True),
              [_digits_of(item[3].parts[1])])]
            if item[2] == "num" and item[3].kind == "pair" else [item])]
    gaps = [_gap(work[items[k - 1][1]:item[0]]) if k else "" for k, item in enumerate(items)]
    # A sign written short after a number («40 руб.») is read as its word.
    signs = spoken_forms.PROFILES[lang].mark_abbreviations if lang in spoken_forms.PROFILES else {}
    found = {first: (last, num) for first, last, num in spoken_forms.numbers(
        [payload if kind in ("word", "num") else surface[0] + "." if kind == "abbreviation" and len(surface) == 1
         and surface[0] + "." in signs else None for _, _, kind, payload, surface in items], gaps, lang, weak=not line)}
    units, k = [], 0
    while k < len(items):
        if k in found:
            last, num = found[k]
            chunk = items[k:last + 1]
            maybe = "word" if last == k and chunk[0][2] == "word" and chunk[0][3] in spoken_forms.AMBIGUOUS.get(
                lang, ()) else ""
            units.append(_Unit("num", _number_token(num), [w for item in chunk for w in item[4]],
                               owners(chunk[0][0], chunk[-1][1]), num=num, maybe=maybe))
            k = last + 1
            continue
        s, e, kind, payload, surface = items[k]
        tokens_of = owners(s, e)
        if kind in ("word", "num"):
            units.append(_Unit("word", payload, surface, tokens_of) if kind == "word" else
                         _Unit("num", _number_token(payload), surface, tokens_of, num=payload))
        elif kind == "roman":
            num = spoken_forms.Num(Fraction(payload.value))
            units.append(_Unit("num", _number_token(num), surface, tokens_of, num=num, maybe="roman"))
        elif kind == "abbreviation":
            readings = tuple(ref_check._normalize(r, language, spell=False).split() for r in payload.readings)
            units.append(_Unit(kind, " ".join(surface), surface, tokens_of, readings=readings))
        else:
            key = _identifier_key(work[s:e], language)
            units.append(_Unit(kind, _UNIT + key if kind == "id" else " ".join(surface), surface, tokens_of, key=key,
                               written=work[s:e] if kind == "id" else ""))
        k += 1
    return units, tokens


@dataclass
class _Placed:
    """A number or identifier of the line in the compared words: its `unit`, its `index` in them, whether the
    transcript `said` it, the transcript's tokens in its place (`heard`), and the confirmed hearing [identifier, heard
    form] by which alone it is said (`by`), None for none."""
    unit: _Unit
    index: int
    said: bool
    heard: frozenset
    by: list | None = None


@dataclass
class _Compared:
    """A line and a transcript as the checks compare them (_compared): the words of each, the tokens that each word
    stands for, which heard words were heard with other letters (_resplit), the line's numbers and identifiers
    (_Placed), the tokens of both texts, the language code, how many words the line may be heard as (its units by
    _most_words) and how many the transcript has."""
    exp: list
    exp_owners: list
    got: list
    got_owners: list
    misheard: list
    placed: list
    raw_line: list
    raw_heard: list
    lang: str | None
    most_words: int
    heard_units: int

    def at(self, index):
        """The line token of the line word `index`, None for none."""
        return min(self.exp_owners[index]) if 0 <= index < len(self.exp) and self.exp_owners[index] else None


def _boundaries(units):
    """Whether each place between units (0..len) is also one between whitespace tokens of the text."""
    return [k == 0 or k == len(units) or not (units[k - 1].tokens & units[k].tokens) for k in range(len(units) + 1)]


def _compared(expected, heard, language, confirmed=None):
    """The line and the transcript as the checks compare them (_Compared). Each unit of the line (a number, an
    identifier, an abbreviation, an acronym) takes the stretch of the transcript at its place in the alignment that
    says it (_span_saying); a number, identifier or acronym that is not said takes the heard words in its place that
    no neighbour has, which may be none. An abbreviation or acronym of the transcript that says line words counts as
    them. Then heard words that say a stretch of the line with other word boundaries are replaced by the line's
    words (_resplit). An identifier is also said by a hearing of it `confirmed` for the book ({identifier: [heard form,
    ...]}, _confirmed_span)."""
    lang = config_store.LANGUAGE_CODES.get(language)
    (line, raw_line), (said, raw_heard) = _units(expected, language, True), _units(heard, language, False)
    confirmed_keys = _confirmed_keys(confirmed, language)
    ops = _alignment([u.token for u in line], [u.token for u in said])
    bounds, line_bounds = _boundaries(said), _boundaries(line)
    anywhere = [True] * len(bounds)
    spans, said_by, after = {}, {}, 0
    for p, unit in enumerate(line):
        if unit.kind == "word":
            continue
        k, (tag, i1, i2, j1, j2) = next((k, op) for k, op in enumerate(ops) if op[1] <= p < op[2])
        if tag == "equal":
            q = j1 + p - i1
            spans[p] = (q, q + 1, True)
            # The line's number took an article ("the first") that the transcript has as a word of its own.
            if unit.kind == "num" and p == i1 and q - 1 >= after and k and ops[k - 1][0] in ("insert", "replace") \
                    and said[q - 1].kind == "word" and said[q - 1].token == unit.surface[0] != said[q].surface[0]:
                spans[p] = (q - 1, q + 1, True)
            # A number heard as itself may go on into the heard words after it ("26.0": "26 0").
            if unit.kind == "num" and p == i2 - 1 and k + 1 < len(ops) and ops[k + 1][0] in ("insert", "replace"):
                longer = _span_saying(unit, said, q, ops[k + 1][4], lang, anywhere, bounds)
                if longer and longer[0] == q:
                    spans[p] = (*longer, True)
        else:
            a, b = max(j1, after), max(j2, after)
            span = _span_saying(unit, said, a, b, lang, *_edges(said, bounds, line, line_bounds, p))
            if unit.kind == "id" and unit.key in confirmed_keys:
                known = _confirmed_span(confirmed_keys[unit.key], said, a, b, bounds, raw_heard, language)
                if known and (span is None or (known[0], -known[1]) < (span[0], -span[1])):
                    span, said_by[p] = known[:2], known[2]
            if span:
                spans[p] = (*span, True)
            elif unit.kind in ("num", "id", "acronym"):
                # The heard words in its place are those that its neighbours in the region do not have; while some
                # neighbour has none of them, its place is only where the trimmed words end.
                left = right = 0
                for word in line[i1:p]:
                    if a < b and _ratio(word.token, said[a].token) >= LAST_WORD_MATCH:
                        a, left = a + 1, left + 1
                    else:
                        break
                for word in reversed(line[p + 1:i2]):
                    if b > a and _ratio(word.token, said[b - 1].token) >= LAST_WORD_MATCH:
                        b, right = b - 1, right + 1
                    else:
                        break
                if left == p - i1 and right == i2 - p - 1:
                    spans[p] = (a, b, False)
                else:
                    spans[p] = (b, b, False) if right == i2 - p - 1 and left < p - i1 else (a, a, False)
        if p in spans:
            after = spans[p][1]
    _take_beside(spans, line, said, ops, raw_heard, lang)
    taken = {q for a, b, _ in spans.values() for q in range(a, b)}
    heard_as = {}
    for q, unit in enumerate(said):
        if unit.kind in ("abbreviation", "acronym") and q not in taken:
            tag, i1, i2, j1, j2 = next(op for op in ops if op[3] <= q < op[4])
            span = None if tag == "equal" else _span_saying(unit, line, i1, i2, lang, line_bounds, line_bounds)
            if span and all(line[r].kind == "word" for r in range(*span)):
                heard_as[q] = span
    exp, exp_owners, exp_letters, placed = [], [], [], []
    for p, unit in enumerate(line):
        span = spans.get(p)
        if unit.kind == "word" or span is None:
            for word in ([unit.token] if unit.kind == "word" else unit.surface):
                exp.append(word)
                exp_owners.append(unit.tokens)
                exp_letters.append(word)
            continue
        a, b, ok = span
        placed.append(_Placed(unit, len(exp), ok, frozenset().union(*(said[q].tokens for q in range(a, b))),
                              said_by.get(p) if ok else None))
        exp.append(_UNIT + str(p))
        exp_owners.append(unit.tokens)
        exp_letters.append(_UNIT + str(p))
    starts_at = {span[0]: p for p, span in spans.items() if span[1] > span[0]}
    inserts = collections.defaultdict(list)
    for p, span in spans.items():
        if span[0] == span[1]:
            inserts[span[0]].append(p)
    got, got_owners, got_letters, q = [], [], [], 0
    line_words = {w for unit in line for w in unit.surface}

    def add(word, tokens_of, letters=None):
        got.append(word)
        got_owners.append(tokens_of)
        got_letters.append(word if letters is None else letters)

    while q <= len(said):
        for p in inserts.get(q, ()):
            add(_UNIT + str(p), frozenset())
        if q == len(said):
            break
        if q in starts_at:
            p = starts_at[q]
            add(_UNIT + str(p), frozenset().union(*(said[r].tokens for r in range(*spans[p][:2]))))
            q = spans[p][1]
            continue
        unit = said[q]
        if q in heard_as:
            for r in range(*heard_as[q]):
                add(line[r].token, unit.tokens)
        elif unit.kind == "num" and not unit.num.weak and (
                not unit.maybe or unit.maybe == "roman" and unit.surface[0] not in line_words):
            add(_number_token(unit.num), unit.tokens, "".join(unit.surface))
        else:
            for word in ([unit.token] if unit.kind == "word" else unit.surface):
                add(word, unit.tokens)
        q += 1

    def keeps_meaning(i1, i2, j1, j2):
        return (not any(word.startswith(_NUMBER) for word in got[j1:j2])
                and _negations(exp[i1:i2], exp_owners[i1:i2], raw_line, lang, got[j1:j2])
                == _negations(got[j1:j2], got_owners[j1:j2], raw_heard, lang, exp[i1:i2]))

    got, got_owners, misheard = _resplit(exp, got, got_owners, exp_letters, got_letters, keeps_meaning)
    # Each unit is one compared word; the heard words in its place count, except in the place of an identifier not
    # heard: Whisper loops on a code that it cannot write.
    heard_more = sum(b - a - 1 for p, (a, b, ok) in spans.items()
                     if b > a and (ok or not _is_code(line[p])))
    return _Compared(exp, exp_owners, got, got_owners, misheard, placed, raw_line, raw_heard, lang,
                     len(exp) + sum(_most_words(line[p]) - 1 for p in spans), len(got) + heard_more)


def _take_beside(spans, line, said, ops, raw_heard, lang):
    """Make a number or code of the line not said when the transcript has, right beside its stretch and joined to it
    without punctuation, a weak zero ("room oh twelve") or a letter ("QX-4471 B", "QX-4471 bee": a capital letter, or
    beside a code a letter name) that no line word and no other unit takes; its stretch then takes that word too."""
    taken = {q for a, b, _ in spans.values() for q in range(a, b)}
    names = {name for name in _letter_names(lang) if len(name) > 1}

    def joined(q):
        return re.search(r"[^\W_]$", raw_heard[max(said[q].tokens)]) is not None

    def matched(q):
        tag, i1, i2, _, _ = next(op for op in ops if op[3] <= q < op[4])
        return tag == "equal" or any(word.kind == "word" and word.token == "".join(said[q].surface)
                                     for word in line[i1:i2])

    def letter(q, code):
        unit = said[q]
        if q in taken or matched(q):
            return False
        if unit.kind == "num":
            return unit.num.weak
        raw = re.sub(r"\W", "", raw_heard[min(unit.tokens)]) if len(unit.tokens) == 1 else ""
        # Letter names are often words ("are", "you", «же»): beside a plain number they stay words.
        return unit.kind == "word" and (code and unit.token in names or (
            len(raw) == 1 and raw.isupper() and not (lang == "en" and raw == "I")))

    for p, (a, b, ok) in list(spans.items()):
        if not ok or b == a or not (line[p].kind == "num" or _is_code(line[p])):
            continue
        code = _is_code(line[p])
        if a > 0 and joined(a - 1) and letter(a - 1, code):
            a -= 1
        if b < len(said) and joined(b - 1) and letter(b, code):
            b += 1
        if (a, b) != spans[p][:2]:
            spans[p] = (a, b, False)


def _is_code(unit):
    """Whether a unit is said only by its letters and digits: an identifier, an acronym or a code of two digit groups."""
    return unit.kind in ("id", "acronym") or unit.kind == "num" and unit.num.code


def _most_words(unit):
    """How many units of a transcript a unit of the line may be heard as: an identifier or acronym by its letters and
    digits one by one, a number by its words or by its digits with a word between its parts, an abbreviation by its
    longest reading."""
    if unit.kind in ("id", "acronym"):
        return len(unit.key)
    if unit.kind == "num":
        return max(1, len(unit.surface), _digit_count(unit.num))
    return max(map(len, unit.readings), default=1)


def _digit_count(num):
    if num.kind in ("pair", "time", "groups"):
        return sum(map(_digit_count, num.parts)) + len(num.parts) - 1
    return len(re.sub(r"\D", "", num.digits)) or 1


def _edges(said, bounds, line, line_bounds, p):
    """(starts, ends): where a stretch of the transcript that says the unit line[p] may begin and end (_span_saying):
    between heard tokens; anywhere on a side where the unit is glued to a word of the line («(0023)запустила»); inside
    a heard token whose part beyond it is the line's words beyond the unit, glued by the transcript
    ("КРР-Джей-двенадцать-одиннадцать-Ф" for "KRRJ-1211 (F)")."""
    starts = list(bounds) if line_bounds[p] else [True] * len(bounds)
    ends = list(bounds) if line_bounds[p + 1] else [True] * len(bounds)
    marks = [k for k, at in enumerate(bounds) if at]

    def same(heard, words):
        return len(heard) == len(words) and all(_ratio(h.token, w.token) >= LAST_WORD_MATCH for h, w in zip(heard, words))

    for e, at in enumerate(bounds):
        if at:
            continue
        n = bisect.bisect(marks, e)
        before, beyond = marks[n - 1], marks[n]
        if line_bounds[p + 1]:
            ends[e] = same(said[e:beyond], line[p + 1:p + 1 + beyond - e])
        if line_bounds[p]:
            starts[e] = e - before <= p and same(said[before:e], line[p - (e - before):p])
    return starts, ends


def _span_saying(unit, units, a, b, lang, starts, ends):
    """The stretch (start, end) of units[a:b] that says `unit`, None for none: the earliest that does, as long as it
    can be. `starts`, `ends`: whether a stretch may begin or end at each place (_boundaries)."""
    if unit.kind in ("id", "acronym"):
        return _letters_span(unit.key, units, a, b, lang, starts, ends)
    # A number in words is heard as at most one unit more than it has words (a word of it heard in two: «пятью-десятью»);
    # one in digits by its digits and a few words.
    if unit.kind == "num":
        digits = sum(c.isdigit() for w in unit.surface for c in w)
        longest = digits + len(unit.surface) + 6 if digits else len(unit.surface) + 1
    else:
        longest = max(map(len, unit.readings or [[]]), default=0) + 2
    # A number written in digits is said with as many digits (digit_window), or by one number of the same meaning.
    window = spoken_forms.digit_window(unit.num) if unit.kind == "num" and not unit.num.glued else None
    for start in range(a, b):
        if not starts[start]:
            continue
        found, digits, nums = None, 0, 0
        for end in range(start + 1, min(b, start + longest) + 1):
            last = units[end - 1]
            if last.kind == "num":
                nums += 1
                digits += spoken_forms.heard_digits(last.num)
            elif window and not (last.kind == "word" and spoken_forms.joins_digits(last.token, lang)):
                break   # no reading of digits has this word
            elif window:
                digits += spoken_forms.repeated_digit(last.token, lang)
            if ends[end] and (window is None or window[0] <= digits <= window[1]
                              or end - start == 1 and nums == 1 and last.num.key == unit.num.key) \
                    and _says(unit, units[start:end], lang):
                found = (start, end)
            if window and nums > 1 and digits > window[1]:
                break
        if found:
            return found
    return None


def _says(unit, stretch, lang):
    """Whether the units `stretch` of the other text say the number or abbreviation `unit`."""
    if unit.kind == "num":
        if unit.maybe and len(stretch) == 1 and stretch[0].kind != "num" and (
                stretch[0].token == unit.surface[0]
                or unit.maybe == "word" and _ratio(stretch[0].token, unit.surface[0]) >= LAST_WORD_MATCH):
            return True
        if not unit.num.digits and "".join(w for u in stretch for w in u.surface) == "".join(unit.surface):
            return True     # the same words with other boundaries («пятью-десятью»)
        heard = [u.num if u.kind == "num" else u.token if u.kind == "word" else None for u in stretch]
        if None not in heard and spoken_forms.says_number(unit.num, tuple(heard), lang):
            return True
        return len(stretch) > 1 and not unit.num.digits and _read_again(unit.num, stretch, lang)
    words = [w for u in stretch for w in u.surface]
    return any(len(reading) == len(words) and all(_ratio(x, y) >= (LAST_WORD_MATCH if len(reading) == 1 else 0.8)
                                                  for x, y in zip(reading, words))
               for reading in (*unit.readings, unit.surface))


def _read_again(num, stretch, lang):
    """Whether the words of a heard stretch, read again as one text of the line, are the number `num` in words:
    Whisper's comma inside a number («сто, двадцать») or a number that the transcript reads otherwise ("point five")."""
    return _words_say(num.key, tuple(w for u in stretch for w in u.surface), lang)


@functools.lru_cache(maxsize=1 << 14)
def _words_say(key, words, lang):
    if not all(re.fullmatch(r"[^\W\d_]+", w) for w in words):
        return False
    found = spoken_forms.numbers(list(words), [""] * len(words), lang)
    return len(found) == 1 and found[0][:2] == (0, len(words) - 1) and found[0][2].key == key


def _letters_span(key, units, a, b, lang, starts, ends):
    """The stretch (start, end) of units[a:b] that says the identifier or acronym `key`: its letters and digits in order
    (_letter_options); the earliest, as long as it can be (`starts`, `ends`: _span_saying). None for none."""
    for start in range(a, b):
        if not starts[start]:
            continue
        best, reach = None, {0}
        for end in range(start, b):
            reach = {p + len(o) for p in reach for o in _letter_options(units[end], lang) if o and key.startswith(o, p)}
            if ends[end + 1] and len(key) in reach:
                best = (start, end + 1)
            if not reach:
                break
        if best:
            return best
    return None


def _confirmed_span(hearings, units, a, b, bounds, raw_heard, language):
    """(start, end, [identifier, heard form]) of the stretch of units[a:b] that is one of the `hearings` (a value of
    _confirmed_keys), over whole tokens of the transcript `raw_heard`: the earliest, as long as it can be. None for none.
    CLAUDE CODE: By the text as heard (_hearing_key), never by its units: a hearing is no code whose digits are known, so
    one that differs in a digit, or in how its digits are joined, is another one."""
    longest = max(map(len, hearings))
    for start in range(a, b):
        if not bounds[start]:
            continue
        best = None
        for end in range(start + 1, b + 1):
            if not bounds[end]:
                continue
            key = _hearing_key(" ".join(raw_heard[min(units[start].tokens):max(units[end - 1].tokens) + 1]), language)
            if key in hearings:
                best = (start, end, hearings[key])
            if len(key) > longest:
                break
        if best:
            return best
    return None


@functools.lru_cache(maxsize=None)
def _letter_names(lang):
    return spoken_forms.letter_names(lang)


def _letter_options(unit, lang):
    """The letters and digits that a unit of a transcript may stand for in an identifier: a word itself or the letter
    it names, a number by its digits as written or its value, a plural with its "s"; one written with an ending only
    with it («9М»: a letter of a code that is also an ending)."""
    if unit.kind == "num":
        num = unit.num
        parts = num.parts if num.kind in ("pair", "groups", "time") else (num,)
        # CLAUDE CODE: A date or version written with dots or slashes is said by its digits; "2½" is not.
        if any(part.value is None or part.value.denominator != 1 and not re.fullmatch(r"\d+(?:[.,/]\d+)*", part.digits)
               for part in parts):
            return [""]
        digits = "".join(map(_digits_of, parts))
        if num.ending:
            return [digits + num.ending]
        return list(dict.fromkeys([digits + ("s" if num.mark == "s" else ""), "".join(unit.surface)]))
    if unit.kind != "word":
        return ["".join(unit.surface)]
    return [unit.token] + [_letter(letter, lang) for letter in _letter_names(lang).get(unit.token, ())]



def find_identifiers(text):
    """The character spans (start, end) of the identifiers of `text`, in order: a part of letters joined to digits
    that is no ending of the number ("MP3", "42B", «28Б»), a part of letters with a capital or of one or two letters
    beside a number part ("KR-12", «Альфа-Ро-25», «28-б»), three digit groups or more ("8-800-555-35-35"), or two
    that are no range ("12-12", "05-12"), and a telephone number written with spaces (_PHONE). A word beside a number ("mid-1980s", "10-year-old", «5-летний»), an ending
    ("21st", «5-ти») or a word glued to it («23РАССВЕТ») is no identifier."""
    text = str(text or "")
    phones = [m.span() for m in _PHONE.finditer(text)]
    spans = list(phones)
    for m in _ID_TOKEN.finditer(text):
        token, start, end = m.group(), m.start(), m.end()
        if any(s < end and start < e for s, e in phones):
            continue
        if not any(c.isdigit() for c in token) or not _is_identifier(token, text[end:end + 1] == "."):
            continue
        if token.startswith("(") and token.count("(") > token.count(")"):
            start += 1
        if token.endswith(")") and token.count(")") > token.count("("):
            end -= 1
        spans.append((start, end))
    return sorted(spans)


def _is_identifier(token, dot=False):
    """Whether a token of letters and digits joined by dashes, slashes or dots is an identifier (find_identifiers);
    `dot`: a dot follows it. A unit glued to a number («5км», «1941г.», spoken_forms.glued_unit) is none."""
    parts = [part.strip("()") for part in _ID_SEPARATOR.split(token)]
    parts = ["0" if spoken_forms.VULGAR_FRACTION.fullmatch(part) else part for part in parts]
    if all(part.isdigit() for part in parts):
        return len(parts) >= 3 or (len(parts) == 2 and bool(_DIGIT_PAIR.fullmatch(token.strip("()")))
                                   and not spoken_forms.is_range(*parts))
    for k, part in enumerate(parts):
        if not part or part.isdigit():
            continue
        if part.isalpha():
            after_number = k > 0 and parts[k - 1].isdigit()
            if not (after_number and spoken_forms.is_ending(part)) and (
                    any(c.isupper() for c in part) or (len(part) <= 2 and (after_number or k + 1 < len(parts)
                                                                           and parts[k + 1].isdigit()))):
                return True
            continue
        glued = re.fullmatch(r"\d+([^\W\d_]+)", part)
        if not (glued and (spoken_forms.is_ending(glued.group(1)) or len(glued.group(1)) >= 4
                           or spoken_forms.glued_unit(glued.group(1), dot and k + 1 == len(parts)))):
            return True
    return False


def _identifier_key(identifier, language):
    """The letters and digits of an identifier as one string, its letters as a transcript in `language` has them
    (Latin letters in Cyrillic for Russian, see ref_check._normalize)."""
    key = "".join(re.findall(r"[^\W_]", str(identifier))).lower().replace("\u0451", "\u0435")
    if language == "Russian":
        key = ref_check.latin_to_cyrillic(key)
    return re.sub(r"[\W_]", "", key)


# --- Hearings of identifiers confirmed for the book (M09) -----------------------------------------------------------
# CLAUDE CODE: Only an identifier (find_identifiers) gets a confirmed hearing, never an acronym or a number, whose words
# or digits the checks compare by their own rules.

def _hearing_key(text, language):
    """What makes two heard forms of an identifier the same: the letters, digits and signs ("%", "$") in order, letters
    as _identifier_key has them, and what stands between two digits ("12.11", "12 11" and "1211" are three forms).
    Other punctuation and spaces do not count. Empty for a form without letters and digits."""
    text = " ".join(text.lower().replace("\u0451", "\u0435").split())
    if language == "Russian":
        text = ref_check.latin_to_cyrillic(text)
    text = re.sub(r"\s*([^\w\s])\s*", r"\1", text)
    kept = "".join(c for n, c in enumerate(text)
                   if c.isalnum() or unicodedata.category(c)[0] == "S" or c in "%#"
                   or re.search(r"\d[\W_]*$", text[:n]) and re.match(r"[\W_]*\d", text[n:]))
    return kept if any(map(str.isalnum, kept)) else ""


def _confirmed_keys(confirmed, language):
    """{identifier key (_identifier_key): {_hearing_key: [identifier, heard form]}} of the hearings `confirmed`
    {identifier: [heard form, ...]} for the book."""
    keys = collections.defaultdict(dict)
    for identifier, forms in (confirmed or {}).items():
        for form in forms:
            if key := _hearing_key(form, language):
                keys[_identifier_key(identifier, language)].setdefault(key, [identifier, form])
    return keys


@functools.lru_cache(maxsize=1 << 14)
def _judged_by(expected, heard, language, whole, confirmed=(), all_heard=False):
    """(the CheckResult of judge, ((identifier, heard form), ...): the confirmed hearings by which alone the transcript
    says identifiers of the line), of hearings `confirmed` ((identifier, (heard form, ...)), ...)."""
    compared = _compared(expected, heard, language, dict(confirmed))
    return _verdict(compared, whole, all_heard=all_heard), tuple(dict.fromkeys(tuple(pl.by) for pl in compared.placed if pl.by))


def _frozen(confirmed):
    return tuple((identifier, tuple(forms)) for identifier, forms in confirmed.items())


def judge(expected, heard, language, whole, confirmed=None, all_heard=False):
    """The CheckResult of the stored transcript `heard` of a clip of `expected`, None when it passes, as its check
    judges it (`whole`: whole_line_problem, else ending_problem), with the hearings `confirmed` for the book. The clip's
    length is not stored, so "too long" is not judged: a take that its check passed or found uncertain is not too long.
    `all_heard`: ending_problem."""
    result = _judged_by(expected, heard, language, whole, _frozen(confirmed or {}), all_heard)[0]
    return result and dict(result)


def settled_check(text, check, confirmed):
    """The `check` (project.new_check) of a take of `text` as the hearings `confirmed` for the book make it: judged again
    from its transcript when it rests on a hearing that is not confirmed (any more), or is uncertain about an identifier
    and a confirmed hearing says one. Its "confirmed" lists the hearings that it rests on. The same object when nothing
    changes; an acceptance stays."""
    mine = check.get("confirmed", [])
    rests = any(form not in confirmed.get(identifier, ()) for identifier, form in mine)
    unsure = (check["state"], check["reason"]) == ("uncertain", "identifier")
    if not rests and not (unsure and confirmed):
        return check
    asked = text, check["heard"], check["language"], check["policy"] == "whole_line"
    all_heard = check.get("all_heard", False)
    result, relied = _judged_by(*asked, _frozen(confirmed), all_heard)
    if result and result["outcome"] == "failed":    # a confirmed hearing never makes a clip fail
        result, relied = _judged_by(*asked, all_heard=all_heard)
    relied = [list(pair) for pair in relied]
    if not rests and relied == mine:
        return check
    settled = {key: value for key, value in check.items() if key != "confirmed"}
    settled.update({"state": result["outcome"], "reason": result["kind"], "at": result["at"]} if result
                   else {"state": "passed", "reason": None, "at": None})
    return {**settled, "confirmed": relied} if relied else settled


def hearing_to_confirm(text, check, confirmed):
    """(the identifier as `text` writes it, the heard form) of the identifier that the `check` of a take of `text` is
    uncertain about, with the hearings `confirmed` for the book: the heard tokens in its place, as written (a Roman
    numeral is one only in capitals). None for any other check, when nothing was heard in its place, or when the take
    would not pass with that hearing confirmed too: only a clip that is uncertain about nothing else can confirm a
    hearing (a looped hearing would count its loop as repeated words then)."""
    if (check["state"], check["reason"]) != ("uncertain", "identifier"):
        return None
    heard, language, whole = check["heard"], check["language"], check["policy"] == "whole_line"
    compared = _compared(text, heard, language, confirmed)
    for pl in compared.placed:
        if pl.unit.kind == "id" and not pl.said and min(pl.unit.tokens) == check["at"] and pl.heard:
            identifier, form = pl.unit.written, " ".join(compared.raw_heard[t] for t in sorted(pl.heard))
            more = {**confirmed, identifier: [*confirmed.get(identifier, []), form]}
            passes = judge(text, heard, language, whole, more, check.get("all_heard", False)) is None
            return (identifier, form) if passes else None
    return None


def _letter(letter, lang):
    """A letter as a transcript in the language has it (a Latin letter in Cyrillic for Russian)."""
    return ref_check.latin_to_cyrillic(letter) if lang == "ru" else letter



def needs_check(text, policy):
    """Whether a clip of `text` is checked under `policy` (Route.check): the ending check needs MIN_WORDS words, the
    whole-line check one."""
    return len(_words(text)) >= (MIN_WORDS if policy == "ending" else 1)


def has_code(text):
    """Whether the line has an identifier (find_identifiers): it is heard with digits allowed."""
    return bool(find_identifiers(text))


def _ends_early(compared):
    """The CheckResult "ends early" when the transcript does not end with the line's last words (_ending_heard), None
    else. A unit of the line of which nothing was heard is no heard word: a clip cut before the number at the end of
    its line ends early."""
    inserted = {compared.exp[pl.index] for pl in compared.placed if not pl.heard}
    got = [word for word in compared.got if word not in inserted]
    if _ending_heard(compared.exp, got):
        return None
    return check_result("failed", "ends early", compared.at(_first_unheard_at_end(compared.exp, got)))


def _heard_from(compared):
    """The first line word that the ending check judges when the clip was longer than what was heard of it: the
    transcript of its last seconds is taken to begin
    as many line words before its longest stretch of line words as it has real heard words before that stretch."""
    inserted = {compared.exp[pl.index] for pl in compared.placed if not pl.heard}
    real = [word not in inserted for word in compared.got]
    blocks = []
    for op, i1, i2, j1, j2 in _alignment(compared.exp, compared.got):
        if op == "equal" and sum(real[j1:j2]):
            skip = real[j1:j2].index(True)
            blocks.append((sum(real[j1:j2]), i1 + skip, j1 + skip))
    if not blocks:
        return len(compared.exp)
    _, i1, j1 = max(blocks)
    return max(0, i1 - sum(real[:j1]))


def ending_problem(expected, heard, language=None, all_heard=False):
    """The CheckResult of the ending check of a clip whose last seconds are heard as `heard`, None when it passes:
    "ends early" (_ending_heard), else "identifier" and then "protected word" (uncertain, _problems) inside the heard
    part (_heard_from). Words before it are not judged. `all_heard`: those seconds are the whole clip, so `heard` begins
    at the line's first word and the whole line is judged."""
    return _verdict(_compared(expected, heard, language), whole=False, all_heard=all_heard)


def _verdict(compared, whole, too_long=False, all_heard=False):
    """The CheckResult of the whole-line check (whole_line_problem) or of the ending check (ending_problem)."""
    if whole:
        return _judged(compared, lambda c: _whole_line_problem(c, too_long))
    return _judged(compared, lambda c: _ends_early(c) or _uncertain(_problems(c, 0 if all_heard else _heard_from(c))))


def _judged(compared, problem):
    """The CheckResult of problem(compared), None when there is none or the line has no words. What makes the clip fail
    can be the spelling of foreign words ("latin word", uncertain): it is when the line and the transcript without them
    (_without_foreign) have no problem; a problem that they have is the result."""
    found = problem(compared) if compared.exp else None
    rest, left_out = _without_foreign(compared) if found and found["outcome"] == "failed" else (None, [])
    if rest is None or len(rest.exp) == len(compared.exp):
        return found
    if (left := problem(rest) if rest.exp else None) or not left_out:
        return left
    at = next((t for t in left_out if found["at"] is not None and t >= found["at"]), left_out[0])
    return check_result("uncertain", "latin word", at)


def _uncertain(problems):
    """The CheckResult of the first identifier, else the first protected word, of `problems` (_problems)."""
    for kind in ("identifier", "protected word"):
        found = next((problem for problem in problems if problem[1] == kind), None)
        if found:
            return check_result("uncertain", kind, found[0])
    return None


def _first_unheard_at_end(exp, got):
    """The line word after the last one that the transcript has as it is."""
    ends = [i2 for op, i1, i2, j1, j2 in _alignment(exp, got) if op == "equal"]
    return min(max(ends, default=0), len(exp) - 1)


def _ending_heard(exp, got):
    """Whether the compared transcript `got` ends with the last words of the compared line `exp`: the line's last word
    among the last three heard words (Whisper may add a word or two at the end), and its last TAIL_WORDS words like a
    run of the last heard words."""
    if not exp:
        return True
    if not got:
        return False
    tail = exp[-TAIL_WORDS:]
    recent = got[-(len(tail) + 2):]
    if max(_ratio(tail[-1], w) for w in recent[-3:]) < LAST_WORD_MATCH:
        return False
    target = " ".join(tail)
    best = 0.0
    for size in range(max(1, len(tail) - 1), len(tail) + 2):
        for start in range(max(1, len(recent) - size + 1)):
            best = max(best, difflib.SequenceMatcher(None, target, " ".join(recent[start:start + size])).ratio())
    return best >= TAIL_MATCH


def _resplit(exp, got, owners, exp_letters, got_letters, keeps_meaning):
    """(`got`, `owners`: the tokens of each word, `misheard`: whether each word stands for heard letters that differ
    from it) with every stretch whose letters differ from those of its stretch of `exp` only in word boundaries
    (RESPLIT_LETTERS) replaced by the line's words, which stand for all tokens of the stretch. A stretch with other
    letters is taken only when keeps_meaning(i1, i2, j1, j2) says it has the line's negations and no number: "did" is
    no "didn't"."""
    out, out_owners, misheard = [], [], []
    for op, i1, i2, j1, j2 in _alignment(exp, got):
        if op == "replace":
            line, heard = "".join(exp_letters[i1:i2]), "".join(got_letters[j1:j2])
            same = sum(block.size for block in
                       difflib.SequenceMatcher(None, line, heard, autojunk=False).get_matching_blocks())
            if (len(line) - same <= RESPLIT_LETTERS and len(heard) - same <= RESPLIT_LETTERS
                    and (line == heard or keeps_meaning(i1, i2, j1, j2))):
                out += exp[i1:i2]
                out_owners += [frozenset().union(*owners[j1:j2])] * (i2 - i1)
                misheard += [line != heard] * (i2 - i1)
                continue
        out += got[j1:j2]
        out_owners += owners[j1:j2]
        misheard += [False] * (j2 - j1)
    return out, out_owners, misheard


def _alignment(exp, got):
    """Word alignment of the line `exp` and the transcript `got` (difflib opcodes)."""
    return difflib.SequenceMatcher(None, exp, got, autojunk=False).get_opcodes()


def _coverage(exp, got, ops):
    """Share of the words `exp` that are heard in `got` (fuzzy per word, in order); ops = _alignment."""
    matched = 0
    for op, i1, i2, j1, j2 in ops:
        if op == "equal":
            matched += i2 - i1
        elif op == "replace":
            matched += sum(_ratio(exp[i1 + k], got[j1 + k]) >= LAST_WORD_MATCH
                           for k in range(min(i2 - i1, j2 - j1)))
    return matched / len(exp)


def _inserted_runs(exp, got, ops):
    """Stretches of heard words that stand for no word of the line:
    [(unmatched heard words, how many of them are insertions, inside the line, the line word before which they
    stand)].

    A heard word that fuzzily matches a line word of the same differing stretch
    is a mishearing; in a stretch where line words are missing too, as many
    unmatched heard words count as substitutes for them, not as insertions.
    """
    runs = []
    for op, i1, i2, j1, j2 in ops:
        if op not in ("insert", "replace"):
            continue
        unmatched = [w for w in got[j1:j2] if not any(_ratio(w, e) >= LAST_WORD_MATCH for e in exp[i1:i2])]
        missing = sum(not any(_ratio(e, w) >= LAST_WORD_MATCH for w in got[j1:j2]) for e in exp[i1:i2])
        if len(unmatched) > missing:
            runs.append((unmatched, len(unmatched) - missing, i1 < len(exp), i1))
    return runs


def _dropped_runs(exp, got, ops):
    """Runs of consecutive line words, before the line's end, that are not heard
    (no fuzzy match among the heard words of the same differing stretch, not even
    as one joined word) and are long enough to be a dropped phrase: [(index of its first word, its words)]."""
    runs = []
    for op, i1, i2, j1, j2 in ops:
        if op not in ("delete", "replace") or i2 >= len(exp):
            continue
        heard = got[j1:j2]
        run = []
        for k, word in enumerate(exp[i1:i2] + [None]):
            if word is not None and not any(_ratio(word, w) >= LAST_WORD_MATCH for w in heard):
                run.append(word)
                continue
            joined = "".join(run)
            if (len(run) >= DROPPED_RUN_WORDS and len(joined) >= DROPPED_RUN_LETTERS
                    and not any(_ratio(joined, w) >= LAST_WORD_MATCH for w in heard)):
                runs.append((i1 + k - len(run), run))
            run = []
    return runs


def _first_missing(exp, got, ops):
    """The first line word that the transcript does not have, not even fuzzily, None for none."""
    for op, i1, i2, j1, j2 in ops:
        if op == "delete":
            return i1
        if op == "replace":
            for k in range(i2 - i1):
                if k >= j2 - j1 or _ratio(exp[i1 + k], got[j1 + k]) < LAST_WORD_MATCH:
                    return i1 + k
    return None


def whole_line_problem(expected, heard, seconds, language=None):
    """What is wrong with a clip of `seconds` whose whole transcript is `heard` for the line `expected`: a CheckResult,
    None when it speaks the line. Failed, the first of "ends early", "misses words", "repeats words", "extra words",
    "too long" (the words outside its units, and each unit as one word); else uncertain, "identifier" for an identifier
    not heard as written, then "protected word" (_problems)."""
    too_long = seconds > len(ref_check._normalize(expected, language)) / MIN_CHARS_PER_SECOND + SLACK_SECONDS
    return _verdict(_compared(expected, heard, language), True, too_long)


def _whole_line_problem(compared, too_long):
    exp, got = compared.exp, compared.got
    early = _ends_early(compared)
    if early:
        return early
    ops = _alignment(exp, got)
    dropped = _dropped_runs(exp, got, ops)
    if dropped or _coverage(exp, got, ops) < WHOLE_MIN_COVERAGE:
        missing = dropped[0][0] if dropped else _first_missing(exp, got, ops)
        return check_result("failed", "misses words", compared.at(missing))
    factor, extra = MAX_EXTRA_WORDS
    if compared.heard_units > factor * compared.most_words + extra:
        return check_result("failed", "repeats words")
    runs = _inserted_runs(exp, got, ops)
    line_words = set(exp)
    for words, count, inside, before in runs:
        if count >= REPEAT_RUN_WORDS and sum(w in line_words for w in words) * 2 >= len(words):
            return check_result("failed", "repeats words", compared.at(min(before, len(exp) - 1)))
    for words, count, inside, before in runs:
        junk = [w for w in words if not _is_protected(w, compared.lang)]
        if inside and (count >= REPEAT_RUN_WORDS or max(map(len, junk), default=0) >= JUNK_WORD_LETTERS):
            return check_result("failed", "extra words", compared.at(before))
    if too_long:
        return check_result("failed", "too long")
    return _uncertain(_problems(compared))


def _is_protected(word, lang):
    """Whether a compared heard word is a number or a negation, which are never extra words."""
    return word.startswith(_NUMBER) or word in NEGATIONS.get(lang, ()) or word in _NEGATION_FORMS.get(lang, ())


def _without_foreign(compared):
    """(`compared` without the line's foreign words that were heard otherwise and without what was heard in their place,
    the line tokens of these words, without a word heard as French says it (_without_silent_ending)). Foreign words are written in letters that the language's transcripts write in its
    own alphabet (spoken_forms.Profile.foreign_letters: the Latin words of a Russian line): Whisper's spelling of them
    cannot be told from other words.
    What was heard in their place: the words of the same differing stretch between the line words around them that were
    heard, no number and no negation, as many as they can be by their letters (FOREIGN_LETTERS); at the end of the line
    only when they end alike (_ends_alike): a clip cut inside its last word ends early."""
    c, prof = compared, spoken_forms.PROFILES.get(compared.lang)
    if prof is None or not prof.foreign_letters:
        return c, []
    least, most, slack = FOREIGN_LETTERS
    exp_out, got_out, known = set(), set(), set()

    def leave_out(words, a, b):
        line, heard, places = "".join(c.exp[i] for i in words), "", []
        for j in range(a, b):
            if not c.got[j].startswith(_UNIT) and not _is_protected(c.got[j], c.lang):
                if len(heard + c.got[j]) > most * len(line) + slack:
                    break
                heard, places = heard + c.got[j], [*places, j]
        last = c.exp[words[-1]]
        spoken = _without_silent_ending(" ".join(c.raw_line[t] for t in sorted(c.exp_owners[words[-1]])))
        if len(heard) > least * len(line) and (words[-1] < len(c.exp) - 1 or _ends_alike(line, last, heard, prof)
                                               or spoken and _ends_alike(line.removesuffix(last) + spoken, spoken, heard,
                                                                         prof)):
            exp_out.update(words)
            got_out.update(places)
            if spoken and len(words) == 1 and _ends_alike(spoken, spoken, heard, prof) \
                    and _ratio(spoken, heard) >= FRENCH_MATCH:
                known.update(words)

    for op, i1, i2, j1, j2 in _alignment(c.exp, c.got):
        words, a = [], j1
        for i in range(i1, i2) if op == "replace" else ():
            if c.exp[i][:1] != _UNIT and any(re.search(prof.foreign_letters, c.raw_line[t]) for t in c.exp_owners[i]):
                words.append(i)
                continue
            j = next((j for j in range(a, j2) if _ratio(c.exp[i], c.got[j]) >= LAST_WORD_MATCH), None)
            if j is not None:
                if words:
                    leave_out(words, a, j)
                words, a = [], j + 1
        if words:
            leave_out(words, a, j2)

    def kept(values, out):
        return [value for n, value in enumerate(values) if n not in out]

    return replace(c, exp=kept(c.exp, exp_out), exp_owners=kept(c.exp_owners, exp_out), got=kept(c.got, got_out),
                   got_owners=kept(c.got_owners, got_out), misheard=kept(c.misheard, got_out),
                   placed=[replace(pl, index=pl.index - sum(i < pl.index for i in exp_out)) for pl in c.placed],
                   most_words=c.most_words - len(exp_out), heard_units=c.heard_units - len(got_out)), \
        [min(c.exp_owners[i]) for i in sorted(exp_out - known)]


def _without_silent_ending(word):
    """The Latin `word` in Cyrillic (ref_check.latin_to_cyrillic) as French says it, when it ends in consonants that are
    not said there ("Peugeot", "Renault", "Bordeaux"); "" for any other word."""
    word = word.strip(string.punctuation + "«»“”„…").lower()
    said = re.sub(r"(?<=[aeiouy])t$|(?<=eau)x$|(?<=au)(?:lt|x)$", "", word)
    if said == word:
        return ""
    return ref_check.latin_to_cyrillic(re.sub(r"g(?=[ei])", "j", re.sub(r"e?au", "o", said)))


def _ends_alike(line, last_word, heard, prof):
    """Whether `heard` spells the foreign words `line` to the end of their `last_word`: the last consonants of both are in
    one group (Profile.foreign_sounds), a vowel after it in `line`, but for a silent "e", is heard as one, and `heard` has
    more consonants than the words before the last one."""
    group = {letter: n for n, letters in enumerate(prof.foreign_sounds) for letter in letters}
    said, spelled = ([k for k, letter in enumerate(word) if letter in group] for word in (heard, line))
    if not said or not spelled:
        return not said and not spelled
    in_last = sum(letter in group for letter in last_word)
    return (group[heard[said[-1]]] == group[line[spelled[-1]]]
            and (said[-1] < len(heard) - 1 or not line[spelled[-1] + 1:].strip("е"))
            and (len(said) > len(spelled) - in_last or not in_last))


def _negations(words, owners, raw, lang, others=()):
    """The negations said by the compared `words` (with the whitespace tokens `owners` of each, `raw` the tokens), by
    the one that each stands for (_NEGATION_FORMS): the words of NEGATIONS; "not" for a token with "n't" or "cannot"
    none of whose words is "not"; a word that begins with a negation or a negating prefix (_NEGATION_PREFIXES) glued
    to a word that the words `others` of the other text have without it ("неспособных" for "способных", "impossible"
    for "possible"; a short rest only as it is: "until" is no "till")."""
    forms = _NEGATION_FORMS.get(lang, {})
    listed = NEGATIONS.get(lang, set())
    found = collections.Counter(forms.get(w, w) for w in words if w in listed or w in forms)
    for w in words:
        if w in listed or w in forms:
            continue
        for prefix, negation in _NEGATION_PREFIXES.get(lang, {}).items():
            rest = w[len(prefix):] if w.startswith(prefix) else ""
            if len(rest) >= _NEGATION_REST_LETTERS and any(
                    rest == o or len(rest) >= _NEGATION_FUZZY_LETTERS and _ratio(rest, o) >= _NEGATION_REST_MATCH
                    for o in others):
                found[negation] += 1
                break
    contraction = _NOT_CONTRACTION.get(lang)
    if contraction:
        for t in frozenset().union(*owners) if owners else ():
            if contraction.search(raw[t]) and not any(w == "not" and t in o for w, o in zip(words, owners)):
                found["not"] += 1
    return found


def _begins_at(compared, i1, i2, j2, start):
    """Where the first words of a transcript, got[:j2], heard as other words than the line's exp[i1:i2], begin in the
    line: at `start` (_heard_from) or before it, since they may be fewer words than the line has there ("haircut" for
    "hair cut"): where exp[..:i2] has the most of their letters in order, so that no letter heard is left without its
    word («абелыми» begins at «а» of «а не белыми»). `i1` when no stretch has most of them."""
    heard = "".join(compared.got[:j2])
    _, most, slack = FOREIGN_LETTERS
    best, begins = LAST_WORD_MATCH * len(heard), i1
    for k in range(start, i1 - 1, -1):
        words = "".join(compared.exp[k:i2])
        if k < start and len(words) > most * len(heard) + slack:
            break
        found = sum(block.size for block in difflib.SequenceMatcher(None, words, heard, autojunk=False)
                    .get_matching_blocks())
        if found > best:
            best, begins = found, k
    return begins


def _problems(compared, start=0):
    """The identifiers and protected words of the line that the transcript does not say alike, from the line word
    `start` on, in line order: [(line token, "identifier" or "protected word", line tokens, heard tokens)]. A number
    or identifier of the line not said (a code pair not said is an identifier), a number of the transcript that the
    line does not have, and a negation lost or added in its place (_negations); in a stretch that reaches back over
    `start`, the line's negations count from where the transcript begins (_begins_at)."""
    c, found = compared, []
    for pl in c.placed:
        unit = pl.unit
        if pl.said or pl.index < start:
            continue
        kind = "identifier" if _is_code(unit) else "protected word"
        found.append((min(unit.tokens), kind, unit.tokens, pl.heard))
    for op, i1, i2, j1, j2 in _alignment(c.exp, c.got):
        if op == "equal" or (i2 if i2 > i1 else i1 + 1) <= start:
            continue
        if j1 == 0 and i1 < start:
            i1 = _begins_at(c, i1, i2, j2, start)
        at = c.at(min(i1, len(c.exp) - 1))
        found += [(at, "protected word", frozenset(), c.got_owners[j]) for j in range(j1, j2)
                  if c.got[j].startswith(_NUMBER)]
        mine = _negations(c.exp[i1:i2], c.exp_owners[i1:i2], c.raw_line, c.lang, c.got[j1:j2])
        theirs = _negations(c.got[j1:j2], c.got_owners[j1:j2], c.raw_heard, c.lang, c.exp[i1:i2])
        if mine != theirs:
            line_tokens = frozenset().union(*(o for w, o in zip(c.exp[i1:i2], c.exp_owners[i1:i2])
                                              if _negations([w], [o], c.raw_line, c.lang, c.got[j1:j2])))
            heard_tokens = frozenset().union(*(o for w, o in zip(c.got[j1:j2], c.got_owners[j1:j2])
                                               if _negations([w], [o], c.raw_heard, c.lang, c.exp[i1:i2])))
            found.append((min(line_tokens) if line_tokens else at, "protected word", line_tokens, heard_tokens))
    return sorted(found, key=lambda problem: problem[0] if problem[0] is not None else -1)


_STATE_ORDER = ("uncertain", "missing", "extra", "similar", "same", "before")


def compare_words(expected, heard, language=None, whole=True, confirmed=None, all_heard=False):
    """Word-by-word comparison of a line with the transcript of its clip, for review, as the check compares them
    (_compared), so what made the check fail or be uncertain is what is marked. `whole`: the transcript is of the
    whole clip (the whole-line check), else of its last seconds (the ending check), which judges only its heard part
    (_heard_from): the words before it are "before", unless they are the whole clip (`all_heard`, ending_problem).
    `confirmed`: the hearings confirmed for the book.

    Returns (line, heard): lists of [word as written, state]. States: "same" (a number or identifier said in any
    of its forms too); "similar" (a fuzzy match, e.g. a misheard name); "missing" (a line word not heard); "extra"
    (heard, not in the line); "uncertain" (an identifier or protected word not heard alike, and the heard words in its
    place); "before" (words before the first match, or before the heard part of the ending check); "" for a token
    with no letters or digits.
    """
    exp_display, got_display = str(expected or "").split(), str(heard or "").split()
    compared = _compared(expected, heard, language, confirmed)
    exp, exp_owner, got, got_owner = compared.exp, compared.exp_owners, compared.got, compared.got_owners
    exp_state, got_state = ["missing"] * len(exp), ["extra"] * len(got)
    ops = _alignment(exp, got)
    for op, i1, i2, j1, j2 in ops:
        if op == "equal":
            for k in range(i2 - i1):
                exp_state[i1 + k] = got_state[j1 + k] = "similar" if compared.misheard[j1 + k] else "same"
        elif op == "replace":
            for k in range(min(i2 - i1, j2 - j1)):
                if _ratio(exp[i1 + k], got[j1 + k]) >= LAST_WORD_MATCH:
                    exp_state[i1 + k] = got_state[j1 + k] = "similar"
    start = 0 if whole or all_heard else _heard_from(compared)
    exp_state[:start] = ["before"] * start
    first_heard = min((j1 + max(0, start - i1) for op, i1, i2, j1, j2 in ops if op == "equal" and i2 > start),
                      default=len(got))
    got_state[:first_heard if start else 0] = ["before"] * (first_heard if start else 0)
    for states in (exp_state, got_state):
        first = next((n for n, s in enumerate(states) if s in ("same", "similar")), 0)
        states[:first] = ["before"] * first
    problems = _problems(compared, start)
    unsure_line = frozenset().union(*(line_tokens for _, _, line_tokens, _ in problems))
    unsure_heard = frozenset().union(*(heard_tokens for _, _, _, heard_tokens in problems))

    def per_token(display, owner, states, unsure):
        merged = [set() for _ in display]
        for n, state in enumerate(states):
            for token in owner[n]:
                if token < len(merged):
                    merged[token].add(state)
        for token in unsure:
            merged[token].add("uncertain")
        return [[word, next((s for s in _STATE_ORDER if s in found), "")]
                for word, found in zip(display, merged)]

    return (per_token(exp_display, exp_owner, exp_state, unsure_line),
            per_token(got_display, got_owner, got_state, unsure_heard))



def hears_again(result):
    """Whether a second hearing could change `result` (a CheckResult), what the first one of a take found: every failed
    or uncertain one whose kind comes from the words heard."""
    return result is not None and result["kind"] not in _NOT_HEARD


def second_verdict(first, ok, heard, result):
    """(ok, heard, CheckResult) of a take that the first hearing found `first` (a CheckResult) and the second hearing
    (ok, heard, result): a pass of the second passes the take; the same kind twice, or one that is measured (_NOT_HEARD),
    is that result; another kind is uncertain, since the hearings cannot tell what is wrong, and nothing renders it
    again."""
    if ok:
        return True, heard, None
    if result["kind"] == first["kind"] or result["kind"] in _NOT_HEARD:
        return False, heard, result
    return False, heard, check_result("uncertain", result["kind"], result["at"])


class WholeClipTranscript(str):
    """A transcript of all of its clip that the ending check heard (ending_problem, `all_heard`): the clip was no longer
    than the window. Keep that with a stored transcript (chunk["check"]["all_heard"])."""


def check_clip(path, text, language, whole=False, decoding="default"):
    """(ok, transcript heard, CheckResult or None when ok) for a clip of `text`, spoken in
    `language` (a name in config_store.LANGUAGE_CODES).

    whole=False hears the clip's last seconds and checks only its ending (ending_problem); a clip that ends early in
    the first window is heard again in the second (TAIL_WINDOWS_SECONDS), and any other result is final. The transcript
    of a window that covers the clip is a WholeClipTranscript.
    whole=True hears the whole clip (whole_line_problem). `decoding`: ref_check.DECODINGS."""
    import soundfile as sf

    seconds = sf.info(path).duration
    digits, code = has_code(text), config_store.LANGUAGE_CODES[language]
    if whole:
        heard = ref_check.transcribe(path, language=code, last_seconds=None, digits=digits, decoding=decoding)
        result = whole_line_problem(text, heard, seconds, language)
        return result is None, heard, result
    heard, result, all_heard = "", None, False
    for n, window in enumerate(TAIL_WINDOWS_SECONDS):
        if n and seconds <= window:
            break  # this window would hear the same audio again
        all_heard = seconds <= window
        heard = ref_check.transcribe(path, language=code, last_seconds=window, digits=digits, decoding=decoding)
        result = ending_problem(text, heard, language, all_heard)
        if result is None or result["kind"] != "ends early":
            break
    return result is None, WholeClipTranscript(heard) if all_heard else heard, result


@dataclass(frozen=True)
class CheckJob:
    """The check of one take of a line: the line `uid`, its clip `path` (relative to the data root, as
    chunk["audio_path"]), the `take` (the line's clip_version), the engine of the `route` that rendered it with
    `render_sig`, the `language` it is heard in and the `policy` of that route (routing.Route.check: "ending" or
    "whole_line"). Its result, failure or cancel applies only to a line that still has this take, path and render_sig.
    `file`: where the checker reads the clip; `threads`: ref_check.set_cpu_threads while lines are rendered;
    `second_hearing`: tts.check_second_hearing;
    `rank`: its place in the queue (ClipChecker.submit); `batch`: the render's _Batch (project.py), or None."""
    uid: str
    path: str
    take: str
    route: str
    language: str
    policy: str
    render_sig: str | None
    text: str
    file: str = ""
    threads: int = 0
    second_hearing: bool = False
    rank: int = 1
    batch: object = field(default=None, compare=False, repr=False)


# The ranks of the queue: the clip of a line rendered on its own, those of batch renders and Check Clips, and the clips
# that nobody heard, which a start or turning the checks on queues: a render never waits behind thousands of them.
LINE_RANK, BATCH_RANK, QUEUE_RANK = 0, 1, 2


class ClipChecker:
    """Checks submitted clips (CheckJob) one at a time on a background thread.

    on_result(job, ok, heard, error, result, hearings)
    receives each result (result: the CheckResult of a clip that is not ok), with error set (and ok None) when the
    check itself could not run. on_busy(True) is called when the first clip is submitted, on_busy(False)
    when none is left without a result.
    CLAUDE CODE: The first hearing decides, unless its job has `second_hearing`: then a take that it finds wrong
    (hears_again) is heard a second time with the second decoding settings right away, as part of the same check
    (second_verdict; `hearings` 2), and only a defect heard twice is rendered again. A drop of such a job before the
    second hearing leaves the take unheard (ok None), since its first hearing alone is no verdict.
    confirmed_fn() gives the hearings of identifiers confirmed for the book: a take that passes with them (settled_check)
    is not heard a second time. Its result stays the one without them.
    rendering_fn(): whether lines are rendered now. Only then a job is limited to its `threads`: with nothing beside it
    a check may use all cores.
    """

    def __init__(self, on_result, check_fn=check_clip, on_busy=lambda busy: None, confirmed_fn=dict,
                 rendering_fn=lambda: True):
        self._on_result = on_result
        self._on_busy = on_busy
        self._check_fn = check_fn
        self._confirmed_fn = confirmed_fn
        self._rendering_fn = rendering_fn
        self._cond = threading.Condition()
        self._queue = []        # the jobs not begun, guarded by _cond
        self._hearing = None    # the job being checked
        self._dropped = False   # whether the job being checked was dropped (drop_pending)
        self._pending = 0
        self._thread = None

    def submit(self, job, rank=BATCH_RANK):
        """Queue a clip after those of its rank and of lower ones, before those of higher ones."""
        with self._cond:
            ahead = sum(waiting.rank <= rank for waiting in self._queue)
            self._queue.insert(ahead, replace(job, rank=rank))
            self._change_pending(1)
            self._cond.notify_all()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="clip-check", daemon=True)
                self._thread.start()

    def _change_pending(self, change):
        """Caller holds _cond."""
        before, self._pending = self._pending, self._pending + change
        if bool(before) != bool(self._pending):
            self._on_busy(bool(self._pending))

    def _run(self):
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._queue)
                job = self._hearing = self._queue.pop(0)
                self._dropped = False
            try:
                try:
                    if job.threads:
                        ref_check.set_cpu_threads(job.threads if self._rendering_fn() else 0)
                    ok, heard, result, hearings = self._hear(job)
                    error = None
                except Exception as e:
                    ok, heard, result, error, hearings = None, "", None, str(e), 1
                self._on_result(job, ok, heard, error, result, hearings)
            except Exception as e:
                print(f"Clip check result could not be saved: {e}")
            finally:
                with self._cond:
                    self._hearing = None
                    self._change_pending(-1)
                    self._cond.notify_all()

    def _hear(self, job):
        """(ok, heard, CheckResult, hearings) of the take of `job`: one hearing, or two (second_verdict)."""
        whole = job.policy == "whole_line"
        ok, heard, result = self._check_fn(job.file, job.text, job.language, whole, decoding="default")
        if ok or not job.second_hearing or not hears_again(result):
            return ok, heard, result, 1
        if result["kind"] == "identifier" and judge(job.text, heard, job.language, whole, self._confirmed_fn(),
                                                    isinstance(heard, WholeClipTranscript)) is None:
            return ok, heard, result, 1
        with self._cond:
            if self._dropped:
                return None, "", None, 1
        again = self._check_fn(job.file, job.text, job.language, whole, decoding="second")
        return (*second_verdict(result, *again), 2)

    def wait(self, cancel_check=None, mine=lambda job: True):
        """Wait until every submitted clip for whose job mine(job) is true is checked; False when cancel_check() fires
        first."""
        with self._cond:
            while self._hearing and mine(self._hearing) or any(map(mine, self._queue)):
                if cancel_check and cancel_check():
                    return False
                self._cond.wait(0.5)
        return True

    def jobs(self) -> list:
        """The jobs of the clips that have no result yet, the one being heard included."""
        with self._cond:
            return ([self._hearing] if self._hearing else []) + self._queue

    def drop_pending(self, mine=lambda job: True):
        """Take the clips whose check has not begun and for whose job mine(job) is true off the queue;
        returns their jobs. The clip being heard, when mine(job), gets no second hearing (_hear)."""
        with self._cond:
            if self._hearing and mine(self._hearing):
                self._dropped = True
            dropped = [job for job in self._queue if mine(job)]
            self._queue = [job for job in self._queue if not mine(job)]
            if dropped:
                self._change_pending(-len(dropped))
                self._cond.notify_all()
        return dropped
