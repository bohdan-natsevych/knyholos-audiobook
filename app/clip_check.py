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
import threading
from dataclasses import dataclass, field, replace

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
# Whisper sometimes returns only the last phrase of a window, so a clip that
# fails in the first window is heard again in the second before it fails.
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
# function words, or a sign-off after the end of the clip).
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
# A written form ("1941", "Dr.", «т. е.») is compared in the reading that the transcript says where it stands
# (spoken_forms), looked for up to READING_SLACK words around its place, in up to READING_ROUNDS rounds.
READING_SLACK = 2
READING_ROUNDS = 3
# An identifier joins letters and digits ("KRRJ-1211", "Альфа-Ро-25", "MP3") or digit groups ("HG-245-12-12",
# "12-12"); two digit groups that are a range ("10-12") are numbers (spoken_forms.is_range). Whisper cannot write an
# invented code reliably: it groups the digits its own way or loops on them ("AL-141-0-CVI-55-(0023)" ->
# "АЛ-10410CVI-550023"). So each identifier is compared as one unit (identifier_matches), and one that was not heard
# as the line writes it makes the clip uncertain, not failed. Lines with one are heard with digits allowed
# (ref_check.transcribe); made to spell them, Whisper loops.
_CODE = re.compile(r"[^\W\d_]-?\d|\d-\d")
_ID_PART = r"\(?[^\W_]+\)?"
_IDENTIFIER = re.compile(rf"{_ID_PART}(?:[-\u2010\u2011\u2013/.]{_ID_PART})*")
_TWO_GROUPS = re.compile(r"(\d+)\s?[-\u2013\u2014]\s?(\d+)")
# Protected words (M10): a negation that the transcript lost or added, or a number that it says with another meaning,
# reverses or changes the sense of a line whose other words are all heard. Whisper cannot always tell such a word
# from its neighbours, so the clip is uncertain, not failed. English "n't" and "cannot" stand for "not"; numbers are
# compared by what they mean (number_values), so digits and words, any case form and a year in pairs say the same.
NEGATIONS = {"ru": {"не", "ни", "нет"}, "en": {"not", "no", "never"}}
_NOT_CONTRACTION = {"en": re.compile(r"n['\u2019]t\b|\bcannot\b", re.IGNORECASE)}
# The negation that a word stands for: unstressed «ни» sounds as «не» (books mix them up: «кто бы не»), «нету» is «нет».
_NEGATION_FORMS = {"ru": {"ни": "не", "нету": "нет"}}
# A negation glued to the word after it, as Russian writes «не» before many words and Whisper often does: it counts
# where the other text has that word without it (_NEGATION_REST_MATCH alike) and at least _NEGATION_REST_LETTERS
# letters remain.
_NEGATION_PREFIXES = {"ru": ("не", "ни")}
_NEGATION_REST_LETTERS = 3
_NEGATION_REST_MATCH = 0.8
# A word between two numbers that makes them a range ("ten to twelve", «от десяти до двенадцати»).
_RANGE_WORDS = {"en": {"to"}, "ru": {"до"}}
_DASH_TOKEN = re.compile(r"^[-\u2010-\u2015]+$")
# Punctuation after or before a token that ends a number. Whisper puts a comma inside a number too («десяти, тысяч»):
# a scale word after a comma still takes the number before it (_resolved).
_BREAK_AFTER = re.compile(r"[,.;:!?\u2026)\]\u00bb\"\u201d]$")
_BREAK_BEFORE = re.compile(r"^[(\[\u00ab\"\u201c]")


def _words(text, language=None):
    """Normalized words of `text`."""
    return ref_check._normalize(text, language).split()


def check_result(outcome, kind, at=None):
    """A CheckResult: `outcome` "failed" (the clip is wrong) or "uncertain" (the check cannot tell, e.g. a misheard
    identifier), `kind` ("ends early", "misses words", "repeats words", "extra words", "too long", "identifier",
    "protected word") and `at`, the index of the first line word involved (the line split at white space), or None."""
    return {"outcome": outcome, "kind": kind, "at": at}


def _ratio(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


@dataclass
class _Unit:
    """A word of a text, or a written form with its readings (spoken_forms.forms), as normalized words: `options`
    [[word, ...], ...] with the written form first, `choice` the one taken, `tokens` the indexes of the text's
    whitespace-separated words that it stands for; `identifier` the text of an identifier, `value` and `glued` what a
    number means and the word glued to it (spoken_forms.Form)."""
    options: list
    tokens: frozenset
    choice: int = 0
    identifier: str | None = None
    value: tuple | None = None
    glued: str = ""

    @property
    def words(self):
        return self.options[self.choice]


def _units(text, language, identifiers=False):
    """The units of `text` in order: its written forms with their readings in `language`, the rest word by word;
    with `identifiers`, each identifier (find_identifiers) as one word that stands for it (_IDENTIFIER_WORD)."""
    text = str(text or "")
    starts = [m.start() for m in re.finditer(r"\S+", text)]

    def tokens(start, end):
        first = max(bisect.bisect_right(starts, start) - 1, 0)
        return frozenset(range(first, max(bisect.bisect_left(starts, end) - 1, first) + 1))

    units, pos = [], 0

    def plain(start, end):
        for m in re.finditer(r"\S+", text[start:end]):
            units.extend(_Unit([[word]], tokens(start + m.start(), start + m.end()))
                         for word in ref_check._normalize(m.group(), language).split())

    spans = find_identifiers(text) if identifiers else []
    items = [(start, end, None) for start, end in spans] + [(form.start, form.end, form)
                                                           for form in spoken_forms.forms(text, language, spans)]
    for start, end, form in sorted(items, key=lambda item: item[0]):
        plain(pos, start)
        if form is None:
            units.append(_Unit([[_IDENTIFIER_WORD + str(len(units))]], tokens(start, end), identifier=text[start:end]))
        else:
            options = []
            for reading in form.readings:
                words = ref_check._normalize(reading, language).split()
                if words and words not in options:
                    options.append(words)
            if options:
                units.append(_Unit(options, tokens(start, end), value=form.value, glued=form.glued))
        pos = end
    plain(pos, len(text))
    return units


# The word that stands for an identifier in the compared words: no normalized word has it.
_IDENTIFIER_WORD = "\x00"


def _flat(units):
    """(words, the tokens of each word) of `units` as they are chosen."""
    words, owners = [], []
    for unit in units:
        words += unit.words
        owners += [unit.tokens] * len(unit.words)
    return words, owners


def _choose_readings(line, heard):
    """Give each unit of the line and of the transcript that has readings the one that the other text says at its
    place (_readings_said). A choice on one side moves the alignment of the other, so this goes a few rounds."""
    for _ in range(READING_ROUNDS):
        changed = False
        for mine, other in ((line, heard), (heard, line)):
            for unit, choice in zip(mine, _readings_said(mine, _flat(other)[0])):
                if unit.choice != choice:
                    unit.choice, changed = choice, True
        if not changed:
            return


def _readings_said(units, other):
    """The reading of each unit that the words `other` say where the unit stands (in its stretch of the alignment,
    READING_SLACK words wider), each of its words like a word there (LAST_WORD_MATCH); the most of the words, else
    the written form."""
    words, starts = [], []
    for unit in units:
        starts.append(len(words))
        words += unit.words
    ops = _alignment(words, other)
    choices = []
    for unit, start in zip(units, starts):
        if len(unit.options) < 2:
            choices.append(unit.choice)
            continue
        lo, hi = _position(ops, start), _position(ops, start + len(unit.words), end=True)
        window = other[max(0, lo - READING_SLACK):hi + READING_SLACK]
        scores = [_fit(option, window) for option in unit.options]
        best = max(range(len(scores)), key=lambda k: (scores[k], -k))
        choices.append(best if scores[best] else 0)
    return choices


def _position(ops, p, end=False):
    """Where the word position `p` of the first sequence of `ops` (difflib opcodes) falls in the second; `end`: as
    the end of a stretch."""
    for op, i1, i2, j1, j2 in ops:
        if (i1 < p <= i2) if end else (i1 <= p < i2):
            return j1 + (p - i1) if op == "equal" else (j2 if end else j1)
    return ops[-1][4] if ops else 0


def _fit(option, window):
    """How well the words `option` stand in a row among `window`: the sum of their likeness to the words there
    at the best place, 0 when one of them is not like its word there."""
    best = 0.0
    for start in range(len(window) - len(option) + 1):
        ratios = [_ratio(word, heard) for word, heard in zip(option, window[start:])]
        if min(ratios) >= LAST_WORD_MATCH:
            best = max(best, sum(ratios))
    return best


@dataclass
class _HeardIdentifier:
    """An identifier of the line as the transcript has it: its `text`, the `at` token of the line, its word `index`
    in the compared line words, whether it was `heard` as written, and the heard `tokens` that stand for it."""
    text: str
    at: int
    index: int
    heard: bool
    tokens: frozenset


@dataclass
class _Compared:
    """A line and a transcript as the checks compare them (_prepared): the words of each, the tokens that each word
    stands for, which heard words were heard with other letters (_resplit), the line's identifiers, and the stretches
    that _resplit replaced which have the line's letters with other word boundaries, as (line tokens, heard tokens)."""
    exp: list
    exp_owners: list
    got: list
    got_owners: list
    misheard: list
    identifiers: list
    rejoined: list

    def at(self, index):
        """The line token of the line word `index`, None for none."""
        return min(self.exp_owners[index]) if 0 <= index < len(self.exp) and self.exp_owners[index] else None


def _prepared(expected, heard, language, confirmed=()):
    """The line and the transcript as the checks compare them (_Compared): each written form in the reading said
    (_choose_readings), each identifier with the heard words that stand for it (_place_identifiers), and heard words
    that say a stretch of the line with other word boundaries replaced by the line's words (_resplit)."""
    line, said = _units(expected, language, identifiers=True), _units(heard, language)
    _choose_readings(line, said)
    exp, exp_owners = _flat(line)
    got, got_owners = _flat(said)
    identifiers = _place_identifiers(line, exp, got, got_owners, language, confirmed)
    lang = config_store.LANGUAGE_CODES.get(language)
    raw_line, raw_heard = str(expected or "").split(), str(heard or "").split()

    def keeps_meaning(i1, i2, j1, j2):
        return (_negations(exp[i1:i2], exp_owners[i1:i2], raw_line, lang, got[j1:j2])
                == _negations(got[j1:j2], got_owners[j1:j2], raw_heard, lang, exp[i1:i2])
                and [n.value for n in spoken_forms.parse_numbers(exp[i1:i2], lang)]
                == [n.value for n in spoken_forms.parse_numbers(got[j1:j2], lang)])

    got_after, got_owners_after, misheard, stretches = _resplit(exp, got, got_owners, keeps_meaning)
    rejoined = [(frozenset().union(*exp_owners[i1:i2]), frozenset().union(*got_owners[j1:j2]))
                for i1, i2, j1, j2 in stretches if "".join(exp[i1:i2]) == "".join(got[j1:j2])]
    return _Compared(exp, exp_owners, got_after, got_owners_after, misheard, identifiers, rejoined)


def _place_identifiers(line, exp, got, owners, language, confirmed):
    """Find in `got` (with `owners`, both changed in place) the heard words of each identifier of the `line` units and
    put the identifier's word there instead (_HeardIdentifier, in line order). They are the stretch of its place in
    the alignment that says it (identifier_matches), else that stretch without the heard words of the other line
    words there, which may be none."""
    ops, lang = _alignment(exp, got), config_store.LANGUAGE_CODES.get(language)
    confirmed_keys = {_plain_key(_words(form, language), lang) for form in confirmed}
    found, places, index, after = [], [], 0, 0
    for unit in line:
        p, index = index, index + len(unit.words)
        if unit.identifier is None:
            continue
        _, i1, i2, j1, j2 = next(op for op in ops if op[1] <= p < op[2])
        j1 = max(j1, after)
        span = _span_saying(_identifier_key(unit.identifier, language), got, j1, max(j1, j2), lang, confirmed_keys)
        heard = span is not None
        if not heard:
            a, b = j1, max(j1, j2)
            for word in exp[i1:p]:
                if a < b and _ratio(word, got[a]) >= LAST_WORD_MATCH:
                    a += 1
                else:
                    break
            for word in reversed(exp[p + 1:i2]):
                if b > a and _ratio(word, got[b - 1]) >= LAST_WORD_MATCH:
                    b -= 1
                else:
                    break
            span = (a, b)
        places.append((span, exp[p]))
        found.append(_HeardIdentifier(unit.identifier, min(unit.tokens), p, heard,
                                      frozenset().union(*owners[span[0]:span[1]])))
        after = span[1]
    for (a, b), word in reversed(places):
        tokens = frozenset().union(*owners[a:b])
        got[a:b], owners[a:b] = [word], [tokens]
    return found


def _span_saying(target, got, start, end, lang, confirmed_keys):
    """The longest stretch (a, b) of got[start:end] that says the identifier key `target`, None for none. Each
    heard word says at least one letter or digit, so no longer stretch is tried."""
    for size in range(min(end - start, len(target)), 0, -1):
        for a in range(start, end - size + 1):
            if _says_identifier(target, got[a:a + size], lang, confirmed_keys):
                return a, a + size
    return None


def find_identifiers(text):
    """The character spans (start, end) of the identifiers of `text` (_CODE), in order."""
    spans = []
    for m in _IDENTIFIER.finditer(str(text or "")):
        token, start, end = m.group(), m.start(), m.end()
        if not _CODE.search(token):
            continue
        groups = _TWO_GROUPS.fullmatch(token.strip("()"))
        if groups and spoken_forms.is_range(*groups.groups()):
            continue
        if token.startswith("(") and token.count("(") > token.count(")"):
            start += 1
        if token.endswith(")") and token.count(")") > token.count("("):
            end -= 1
        spans.append((start, end))
    return spans


def identifier_matches(identifier, heard, language, confirmed=()):
    """Whether the transcript `heard` says the `identifier`: its letters and digits in order in any spoken form
    (letter names, digits one by one, number groups), whatever the punctuation and spacing, or `heard` is one of the
    `confirmed` hearings of it (M09)."""
    lang = config_store.LANGUAGE_CODES.get(language)
    return _says_identifier(_identifier_key(identifier, language), _words(heard, language), lang,
                            {_plain_key(_words(form, language), lang) for form in confirmed})


def _identifier_key(identifier, language):
    """The letters and digits of an identifier as one string, its letters as a transcript in `language` has them
    (Latin letters in Cyrillic for Russian, see ref_check._normalize)."""
    key = "".join(re.findall(r"[^\W_]", str(identifier))).lower().replace("\u0451", "\u0435")
    if language == "Russian":
        key = ref_check.latin_to_cyrillic(key)
    return re.sub(r"[\W_]", "", key)


def _says_identifier(target, words, lang, confirmed_keys=frozenset()):
    """Whether the normalized heard `words` say the identifier key `target` (identifier_matches)."""
    if not words or not target:
        return False
    if _plain_key(words, lang) in confirmed_keys:
        return True
    segments = _spoken_segments(words, lang)

    @functools.lru_cache(maxsize=None)
    def says(i, p):
        if i == len(segments):
            return p == len(target)
        return any(option and target.startswith(option, p) and says(i + 1, p + len(option)) for option in segments[i])

    return says(0, 0)


def _spoken_segments(words, lang):
    """For each heard word, or number said in words, the letters and digits that it may stand for in an identifier:
    its digits, its own letters, or the letter it names."""
    names = spoken_forms.letter_names(lang)
    numbers = {number.first: number for number in spoken_forms.parse_numbers(words, lang)}
    segments, n = [], 0
    while n < len(words):
        options = {words[n]} | {_letter(letter, lang) for letter in names.get(words[n], ())}
        number = numbers.get(n)
        if number is not None and number.digits is not None:
            options = ({number.digits} | options) if number.first == number.last else {number.digits}
            n = number.last + 1
        else:
            n += 1
        segments.append(tuple(options))
    return segments


def _letter(letter, lang):
    """A letter as a transcript in the language has it (a Latin letter in Cyrillic for Russian)."""
    return ref_check.latin_to_cyrillic(letter) if lang == "ru" else letter


def _plain_key(words, lang):
    """Heard words as one string of letters and digits, numbers said in words as their digits."""
    numbers = {number.first: number for number in spoken_forms.parse_numbers(words, lang)}
    key, n = "", 0
    while n < len(words):
        number = numbers.get(n)
        if number is not None and number.digits is not None:
            key, n = key + number.digits, number.last + 1
        else:
            key, n = key + words[n], n + 1
    return key


def heard_words(heard):
    """A transcript as normalized words, for comparing two takes of a line."""
    return _words(heard or "")


def needs_check(text, policy):
    """Whether a clip of `text` is checked under `policy` (Route.check): the ending check needs MIN_WORDS words, the
    whole-line check one."""
    return len(_words(text)) >= (MIN_WORDS if policy == "ending" else 1)


def has_code(text):
    """Whether the line has an identifier (find_identifiers): it is heard with digits allowed."""
    return bool(find_identifiers(text))


def ending_heard(expected, heard, language=None):
    """True when the transcript `heard` ends with the last words of `expected`.

    The line's last word must be among the last three heard words (Whisper may
    add a word or two at the end), and its last TAIL_WORDS words must match a
    run of the last heard words. `language` (the setting's name) spells out the
    line's numbers the way Whisper writes them.
    """
    compared = _prepared(expected, heard, language)
    return _ending_heard(compared.exp, compared.got)


def ending_problem(expected, heard, language=None, confirmed=()):
    """The CheckResult of the ending check of a clip whose last seconds are heard as `heard`, None when it passes:
    "ends early" (ending_heard), else "identifier" (uncertain) for an identifier among the line's last TAIL_WORDS
    words that was not heard as written, then "protected word" (uncertain, protected_problem) inside the heard part:
    from the first line word that the transcript has as it is. Words before the ending are not judged otherwise."""
    compared = _prepared(expected, heard, language, confirmed)
    exp, got = compared.exp, compared.got
    if not exp:
        return None
    if not _ending_heard(exp, got):
        return check_result("failed", "ends early", compared.at(_first_unheard_at_end(exp, got)))
    misheard = next((i for i in compared.identifiers if not i.heard and i.index >= len(exp) - TAIL_WORDS), None)
    if misheard:
        return check_result("uncertain", "identifier", misheard.at)
    protected = _protected(compared, expected, heard, language, ending=True)
    return check_result("uncertain", "protected word", protected[0][0]) if protected else None


def _first_unheard_at_end(exp, got):
    """The line word after the last one that the transcript has as it is."""
    ends = [i2 for op, i1, i2, j1, j2 in _alignment(exp, got) if op == "equal"]
    return min(max(ends, default=0), len(exp) - 1)


def _ending_heard(exp, got):
    """ending_heard for normalized word lists."""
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
            best = max(best, _ratio(target, " ".join(recent[start:start + size])))
    return best >= TAIL_MATCH


def _resplit(exp, got, owners, keeps_meaning):
    """(`got`, `owners`: the tokens of each word, `misheard`: whether each word stands for heard letters that differ
    from it, the stretches replaced as (i1, i2, j1, j2)) with every stretch that differs from its stretch of `exp`
    only in word boundaries (RESPLIT_LETTERS) replaced by the line's words, which stand for all tokens of the stretch.
    A stretch with other letters is taken only when keeps_meaning(i1, i2, j1, j2) says it has the line's negations and
    numbers: "did" is no "didn't", "eight" no "eighty"."""
    out, out_owners, misheard, stretches = [], [], [], []
    for op, i1, i2, j1, j2 in _alignment(exp, got):
        if op == "replace":
            line, heard = "".join(exp[i1:i2]), "".join(got[j1:j2])
            same = sum(block.size for block in
                       difflib.SequenceMatcher(None, line, heard, autojunk=False).get_matching_blocks())
            if (len(line) - same <= RESPLIT_LETTERS and len(heard) - same <= RESPLIT_LETTERS
                    and (line == heard or keeps_meaning(i1, i2, j1, j2))):
                out += exp[i1:i2]
                out_owners += [frozenset().union(*owners[j1:j2])] * (i2 - i1)
                misheard += [line != heard] * (i2 - i1)
                stretches.append((i1, i2, j1, j2))
                continue
        out += got[j1:j2]
        out_owners += owners[j1:j2]
        misheard += [False] * (j2 - j1)
    return out, out_owners, misheard, stretches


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


def whole_line_problem(expected, heard, seconds, language=None, confirmed=()):
    """What is wrong with a clip of `seconds` whose whole transcript is `heard` for the line `expected`: a CheckResult,
    None when it speaks the line. Failed, the first of "ends early", "misses words", "repeats words", "extra words",
    "too long" (the words outside identifiers, their numbers included); else uncertain, "identifier" for an
    identifier not heard as written (`confirmed`: hearings of identifiers confirmed for the book), then "protected
    word" (protected_problem)."""
    compared = _prepared(expected, heard, language, confirmed)
    exp, got = compared.exp, compared.got
    if not exp:
        return None
    if not _ending_heard(exp, got):
        return check_result("failed", "ends early", compared.at(_first_unheard_at_end(exp, got)))
    ops = _alignment(exp, got)
    dropped = _dropped_runs(exp, got, ops)
    if dropped or _coverage(exp, got, ops) < WHOLE_MIN_COVERAGE:
        return check_result("failed", "misses words",
                            compared.at(dropped[0][0] if dropped else _first_missing(exp, got, ops)))
    factor, extra = MAX_EXTRA_WORDS
    if len(got) > factor * len(exp) + extra:
        return check_result("failed", "repeats words")
    runs = _inserted_runs(exp, got, ops)
    line_words = set(exp)
    for words, count, inside, before in runs:
        if count >= REPEAT_RUN_WORDS and sum(w in line_words for w in words) * 2 >= len(words):
            return check_result("failed", "repeats words", compared.at(min(before, len(exp) - 1)))
    for words, count, inside, before in runs:
        if inside and (count >= REPEAT_RUN_WORDS or max(map(len, words)) >= JUNK_WORD_LETTERS):
            return check_result("failed", "extra words", compared.at(before))
    if seconds > len(ref_check._normalize(expected, language)) / MIN_CHARS_PER_SECOND + SLACK_SECONDS:
        return check_result("failed", "too long")
    misheard = next((i for i in compared.identifiers if not i.heard), None)
    if misheard:
        return check_result("uncertain", "identifier", misheard.at)
    protected = _protected(compared, expected, heard, language)
    return check_result("uncertain", "protected word", protected[0][0]) if protected else None


@dataclass
class _NumberItem:
    """A number of a text (_number_items): `value` ("num", Decimal) or ("range", Decimal, Decimal), the whitespace
    `tokens` it stands for, its `first` and `last` word in the words read, whether it is a `weak` zero ("oh"), and how
    it is joined to the number before it: `link` "space" (nothing between), "dash", "to" (_RANGE_WORDS), "comma" (only
    a comma between) or "apart";
    `scale`: it is one word such as "thousand", which multiplies a number in digits before it ("5 тысяч")."""
    value: tuple
    tokens: frozenset
    first: int
    last: int
    weak: bool = False
    link: str = "apart"
    scale: bool = False


# The word that stands for a written form, an identifier or a number in digits among the words read for numbers.
_NO_NUMBER_WORD = "\x01"


def _number_items(text, language, skip_tokens=frozenset()):
    """The numbers of `text` in order (_NumberItem): numbers in digits by what the book writes (Form.value), numbers in
    words by spoken_forms.parse_numbers, the number words of other forms (an abbreviation such as «тыс.», a word in
    capitals such as «ТЫСЯЧ») and of a word glued to a number included; identifiers, the whitespace tokens
    `skip_tokens` and a weak zero that stands apart from other numbers are left out."""
    text, lang = str(text or ""), config_store.LANGUAGE_CODES.get(language)
    raw = text.split()
    words, owners, items = [], [], []
    for unit in _units(text, language, identifiers=True):
        said = [option for option in unit.options if all(spoken_forms.number_word(w, lang) for w in option)]
        if unit.value is not None:
            items.append(_NumberItem(unit.value, unit.tokens, len(words), len(words)))
        if unit.value is None and unit.identifier is None and said:
            words += said[0]
            owners += [unit.tokens] * len(said[0])
        elif unit.value is not None or unit.identifier is not None or len(unit.options) > 1:
            words.append(_NO_NUMBER_WORD)
            owners.append(unit.tokens)
            glued = ref_check._normalize(unit.glued, language).split()
            words += glued
            owners += [unit.tokens] * len(glued)
        else:
            words += unit.words
            owners += [unit.tokens] * len(unit.words)
    breaks = set()
    for k, tokens in enumerate(owners):
        t = min(tokens) if tokens else 0
        if (k == 0 or owners[k - 1] != tokens) and (
                (t > 0 and _BREAK_AFTER.search(raw[t - 1])) or (t < len(raw) and _BREAK_BEFORE.match(raw[t]))):
            breaks.add(k)
    for number in spoken_forms.parse_numbers(words, lang, breaks):
        entry = spoken_forms.number_word(words[number.first], lang)
        scale = number.first == number.last and entry is not None and entry.kind == "mult"
        items.append(_NumberItem(("num", number.value), frozenset().union(*owners[number.first:number.last + 1]),
                                 number.first, number.last, weak=number.weak, scale=scale))
    items = sorted((item for item in items if not item.tokens & skip_tokens), key=lambda item: item.first)
    _link(items, words, raw, breaks, lang)
    items = [item for n, item in enumerate(items) if not item.weak or item.link == "space"
             or (n + 1 < len(items) and items[n + 1].link == "space")]
    _link(items, words, raw, breaks, lang)
    return items


def _link(items, words, raw, breaks, lang):
    """Set how each item is joined to the one before it (_NumberItem.link)."""
    for before, item in zip(items, items[1:]):
        between = words[before.last + 1:item.first]
        if item.first in breaks:
            gap = raw[max(before.tokens):min(item.tokens)] if before.tokens and item.tokens else []
            item.link = "comma" if not between and len(gap) == 1 and gap[0].endswith(",") else "apart"
        elif not between:
            gap = raw[max(before.tokens) + 1:min(item.tokens)] if before.tokens and item.tokens else []
            same = before.tokens & item.tokens
            dash = any(_DASH_TOKEN.match(token) for token in gap) or any(
                re.search(r"\w[-\u2010-\u2015]\w", raw[t]) for t in same)
            item.link = "dash" if dash else "space"
        elif len(between) == 1 and between[0] in _RANGE_WORDS.get(lang, ()) and before.last + 1 not in breaks:
            item.link = "to"
        else:
            item.link = "apart"


def _whole(value):
    """The digits of a whole number value, None for a fraction or a range."""
    return str(int(value[1])) if value[0] == "num" and value[1] == int(value[1]) else None


def _resolved(items):
    """`items` with a number and a scale word after it made one number, and two whole numbers joined by a dash or a
    range word, the first the smaller, made one range."""
    out = []
    for item in items:
        before = out[-1] if out else None
        if before and item.scale and item.link in ("space", "comma") and before.value[0] == "num" and not before.scale:
            out[-1] = replace(before, value=("num", before.value[1] * item.value[1]),
                              tokens=before.tokens | item.tokens, last=item.last)
        elif (before and item.link in ("dash", "to") and before.value[0] == "num" and item.value[0] == "num"
                and _whole(before.value) and _whole(item.value) and before.value[1] < item.value[1]):
            out[-1] = replace(before, value=("range", before.value[1], item.value[1]),
                              tokens=before.tokens | item.tokens, last=item.last)
        else:
            out.append(item)
    return out


def number_values(text, language):
    """The numbers of `text` in order, outside identifiers: ("num", Decimal) or ("range", Decimal, Decimal). Digits mean
    what the book writes («1,5» is 1.5 in Russian, «40,000» one number, «10-12» a range), number words are read in any
    case form («сорока двух», «полутора», "one point five", "ten to twelve")."""
    return [item.value for item in _resolved(_number_items(text, language))]


def _says_numbers(a, i, b, j):
    """How many items of `a` from i and of `b` from j say the same number, (n, m), None when they do not: the same
    value, a range and its two numbers, or a whole number (each number of a range) said in parts whose digits make it
    ("nineteen forty-one" for 1941, "two one four" for 214)."""
    x = a[i].value
    if x == b[j].value:
        return 1, 1
    if x[0] == "range" and j + 1 < len(b) and (b[j].value, b[j + 1].value) == (("num", x[1]), ("num", x[2])):
        return 1, 2
    parts = [_whole(x)] if x[0] == "num" else [_whole(("num", x[1])), _whole(("num", x[2]))]
    if None in parts:
        return None

    def take(p, k):
        if p == len(parts):
            return k - j
        digits, n = "", k
        while n < len(b):
            d = _whole(b[n].value)
            if d is None or (n > k and b[n].link in ("apart", "comma")):
                return None
            digits, n = digits + d, n + 1
            if not parts[p].startswith(digits):
                return None
            if digits == parts[p]:
                return take(p + 1, n)
        return None

    m = take(0, j)
    return (1, m) if m and m > len(parts) - (x[0] == "range") else None


def _first_unsaid(line, heard):
    """(index in `line` or None, index in `heard` or None) of the first number that the other list does not say,
    None when both say the same numbers."""
    i = j = 0
    while i < len(line) and j < len(heard):
        step = _says_numbers(line, i, heard, j)
        if step is None:
            back = _says_numbers(heard, j, line, i)
            step = back and back[::-1]
        if step is None:
            return i, j
        i, j = i + step[0], j + step[1]
    if i < len(line) or j < len(heard):
        return (i if i < len(line) else None), (j if j < len(heard) else None)
    return None


def _negations(words, owners, raw, lang, others=()):
    """The negations said by the compared `words` (with the whitespace tokens `owners` of each, `raw` the tokens), by
    the one that each stands for (_NEGATION_FORMS): the words of NEGATIONS; "not" for a token with "n't" or "cannot"
    none of whose words is "not"; a word that begins with a negation (_NEGATION_PREFIXES) glued to a word that the
    words `others` of the other text have without it ("неспособных" for "способных", "неправда" for "не правда")."""
    forms = _NEGATION_FORMS.get(lang, {})
    found = collections.Counter(forms.get(w, w) for w in words if w in NEGATIONS.get(lang, ()) or w in forms)
    for w in words:
        prefix = next((p for p in _NEGATION_PREFIXES.get(lang, ()) if w.startswith(p)), None)
        rest = w[len(prefix):] if prefix else ""
        if len(rest) >= _NEGATION_REST_LETTERS and any(_ratio(rest, o) >= _NEGATION_REST_MATCH for o in others):
            found[forms.get(prefix, prefix)] += 1
    contraction = _NOT_CONTRACTION.get(lang)
    if contraction:
        for t in frozenset().union(*owners) if owners else ():
            if contraction.search(raw[t]) and not any(w == "not" and t in o for w, o in zip(words, owners)):
                found["not"] += 1
    return found


def _protected(compared, expected, heard, language, ending=False):
    """The protected words of the line that the transcript does not say alike (protected_problem), in line order:
    [(line token, line tokens involved, heard tokens involved)]. `ending`: only the part of the line from its first
    word that the transcript has as it is (the ending check hears only the line's last seconds)."""
    lang = config_store.LANGUAGE_CODES.get(language)
    exp, got = compared.exp, compared.got
    if not exp:
        return []
    raw_line, raw_heard = str(expected or "").split(), str(heard or "").split()
    ops = _alignment(exp, got)
    start = 0
    if ending:
        start = next((n for n, op in enumerate(ops) if op[0] == "equal"), len(ops))
        if start == len(ops):
            return []
    found = []
    for op, i1, i2, j1, j2 in ops[start:]:
        if op == "equal":
            continue
        mine = _negations(exp[i1:i2], compared.exp_owners[i1:i2], raw_line, lang, got[j1:j2])
        theirs = _negations(got[j1:j2], compared.got_owners[j1:j2], raw_heard, lang, exp[i1:i2])
        if mine != theirs:
            line_tokens = frozenset().union(*(o for w, o in zip(exp[i1:i2], compared.exp_owners[i1:i2])
                                              if _negations([w], [o], raw_line, lang, got[j1:j2])))
            heard_tokens = frozenset().union(*(o for w, o in zip(got[j1:j2], compared.got_owners[j1:j2])
                                               if _negations([w], [o], raw_heard, lang, exp[i1:i2])))
            at = min(line_tokens) if line_tokens else compared.at(min(i1, len(exp) - 1))
            found.append((at, line_tokens, heard_tokens))
    # Heard words that have the letters of line words with other word boundaries say their numbers: "один из" for a
    # book's «одиниз». Words heard with other letters keep their own (_resplit took them only with the same numbers).
    heard_skip = frozenset().union(*(i.tokens for i in compared.identifiers), *(h for _, h in compared.rejoined))
    line_numbers = _resolved(_number_items(expected, language))
    heard_numbers = _resolved(_number_items(heard, language, heard_skip))
    taken = set()
    for line_tokens, heard_tokens in compared.rejoined:
        for k, n in enumerate(line_numbers):
            if k not in taken and n.tokens <= line_tokens:
                taken.add(k)
                heard_numbers.append(replace(n, tokens=heard_tokens))
    heard_numbers.sort(key=lambda n: min(n.tokens))
    if ending:
        first_line = compared.at(ops[start][1])
        first_heard = min(compared.got_owners[ops[start][3]], default=0)
        line_numbers = [n for n in line_numbers if min(n.tokens) >= first_line]
        heard_numbers = [n for n in heard_numbers if min(n.tokens) >= first_heard]
    unsaid = _first_unsaid(line_numbers, heard_numbers)
    if unsaid:
        i, j = unsaid
        line_tokens = line_numbers[i].tokens if i is not None else frozenset()
        heard_tokens = heard_numbers[j].tokens if j is not None else frozenset()
        at = min(line_tokens) if line_tokens else _line_token_of(compared, ops, min(heard_tokens))
        found.append((at, line_tokens, heard_tokens))
    return sorted(found, key=lambda problem: problem[0])


def _line_token_of(compared, ops, heard_token):
    """The line token where the heard token `heard_token` stands in the alignment `ops`."""
    g = next((n for n, owners in enumerate(compared.got_owners) if heard_token in owners), len(compared.got))
    for op, i1, i2, j1, j2 in ops:
        if j1 <= g < j2:
            return compared.at(min(i1 + (g - j1) if op == "equal" else i1, len(compared.exp) - 1))
    return compared.at(len(compared.exp) - 1)


def protected_problem(expected, heard, language):
    """The line token (CheckResult "at") of the first protected word of `expected` whose meaning the transcript `heard`
    loses, None when it keeps them all: a line negation not heard alike in its place, a heard negation that the line
    does not have, or numbers (number_values, outside identifiers) that do not say the same."""
    problems = _protected(_prepared(expected, heard, language), expected, heard, language)
    return problems[0][0] if problems else None


_STATE_ORDER = ("uncertain", "missing", "extra", "similar", "same", "before")


def compare_words(expected, heard, language=None, whole=True):
    """Word-by-word comparison of a line with the transcript of its clip, for review, as the check compares them
    (_prepared), so what made the check fail or be uncertain is what is marked. `whole`: the transcript is of the
    whole clip (the whole-line check), else of its last seconds (the ending check), whose protected words are judged
    only from the first line word heard as it is (_protected).

    Returns (line, heard): lists of [word as written, state]. States: "same";
    "similar" (a fuzzy match, e.g. a misheard name); "missing" (a line word not
    heard); "extra" (heard, not in the line); "uncertain" (an identifier not heard
    as written, and the heard words that stand for it; a protected word not heard alike,
    and the heard words in its place); "before" (words before the
    first match: the transcript covers only the clip's last seconds); "" for a token
    with no letters or digits.
    """
    exp_display, got_display = str(expected or "").split(), str(heard or "").split()
    compared = _prepared(expected, heard, language)
    exp, exp_owner, got, got_owner = compared.exp, compared.exp_owners, compared.got, compared.got_owners
    exp_state, got_state = ["missing"] * len(exp), ["extra"] * len(got)
    for op, i1, i2, j1, j2 in _alignment(exp, got):
        if op == "equal":
            for k in range(i2 - i1):
                exp_state[i1 + k] = got_state[j1 + k] = "similar" if compared.misheard[j1 + k] else "same"
        elif op == "replace":
            for k in range(min(i2 - i1, j2 - j1)):
                if _ratio(exp[i1 + k], got[j1 + k]) >= LAST_WORD_MATCH:
                    exp_state[i1 + k] = got_state[j1 + k] = "similar"
    for states in (exp_state, got_state):
        first = next((n for n, s in enumerate(states) if s in ("same", "similar")), 0)
        states[:first] = ["before"] * first
    for identifier in compared.identifiers:
        if not identifier.heard:
            word = exp[identifier.index]
            exp_state[identifier.index] = "uncertain"
            got_state[:] = ["uncertain" if got[j] == word else state for j, state in enumerate(got_state)]
    protected = _protected(compared, expected, heard, language, ending=not whole)
    unsure_line = frozenset().union(*(line_tokens for _, line_tokens, _ in protected))
    unsure_heard = frozenset().union(*(heard_tokens for _, _, heard_tokens in protected))

    def per_token(display, owner, states, unsure):
        merged = [set() for _ in display]
        for n, state in enumerate(states):
            for token in owner[n]:
                merged[token].add(state)
        for token in unsure:
            merged[token].add("uncertain")
        return [[word, next((s for s in _STATE_ORDER if s in found), "")]
                for word, found in zip(display, merged)]

    return (per_token(exp_display, exp_owner, exp_state, unsure_line),
            per_token(got_display, got_owner, got_state, unsure_heard))


def check_clip(path, text, language, whole=False):
    """(ok, transcript heard, CheckResult or None when ok) for a clip of `text`, spoken in
    `language` (a name in config_store.LANGUAGE_CODES).

    whole=False hears the clip's last seconds and checks only its ending (ending_problem);
    whole=True hears the whole clip (whole_line_problem)."""
    import soundfile as sf

    seconds = sf.info(path).duration
    digits, code = has_code(text), config_store.LANGUAGE_CODES[language]
    if whole:
        heard = ref_check.transcribe(path, language=code, last_seconds=None, digits=digits)
        result = whole_line_problem(text, heard, seconds, language)
        return result is None, heard, result
    heard, result = "", None
    for n, window in enumerate(TAIL_WINDOWS_SECONDS):
        if n and seconds <= window:
            break  # this window would hear the same audio again
        heard = ref_check.transcribe(path, language=code, last_seconds=window, digits=digits)
        result = ending_problem(text, heard, language)
        if result is None:
            return True, heard, None
    return False, heard, result


@dataclass(frozen=True)
class CheckJob:
    """The check of one take of a line: the line `uid`, its clip `path` (relative to the data root, as
    chunk["audio_path"]), the `take` (the line's clip_version), the engine of the `route` that rendered it with
    `render_sig`, the `language` it is heard in and the `policy` of that route (routing.Route.check: "ending" or
    "whole_line"). Its result, failure or cancel applies only to a line that still has this take, path and render_sig.
    `file`: where the checker reads the clip; `threads`: ref_check.set_cpu_threads (0 leaves PyTorch's setting);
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
    rank: int = 1
    batch: object = field(default=None, compare=False, repr=False)


# The ranks of the queue: the clip of a line rendered on its own, those of batch renders and Check Clips, and the clips
# that nobody heard, which a start or turning the checks on queues: a render never waits behind thousands of them.
LINE_RANK, BATCH_RANK, QUEUE_RANK = 0, 1, 2


class ClipChecker:
    """Checks submitted clips (CheckJob) one at a time on a background thread.

    on_result(job, ok, heard, error, result)
    receives each result (result: the CheckResult of a clip that is not ok), with error set (and ok None) when the
    check itself could not run. on_busy(True) is called when the first clip is submitted, on_busy(False)
    when none is left without a result.
    """

    def __init__(self, on_result, check_fn=check_clip, on_busy=lambda busy: None):
        self._on_result = on_result
        self._on_busy = on_busy
        self._check_fn = check_fn
        self._cond = threading.Condition()
        self._queue = []        # the jobs not begun, guarded by _cond
        self._hearing = None    # the job being checked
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
            try:
                try:
                    if job.threads:
                        ref_check.set_cpu_threads(job.threads)
                    ok, heard, result = self._check_fn(job.file, job.text, job.language, job.policy == "whole_line")
                    error = None
                except Exception as e:
                    ok, heard, result, error = None, "", None, str(e)
                self._on_result(job, ok, heard, error, result)
            except Exception as e:
                print(f"Clip check result could not be saved: {e}")
            finally:
                with self._cond:
                    self._hearing = None
                    self._change_pending(-1)
                    self._cond.notify_all()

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
        returns their jobs."""
        with self._cond:
            dropped = [job for job in self._queue if mine(job)]
            self._queue = [job for job in self._queue if not mine(job)]
            if dropped:
                self._change_pending(-len(dropped))
                self._cond.notify_all()
        return dropped
