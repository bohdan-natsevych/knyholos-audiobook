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
import difflib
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
# A code that joins letters and digits ("KRRJ-1211", "Альфа-Ро-25") or digit groups
# ("HG-245-12-12"). Lines with one are heard with digits allowed (ref_check.transcribe),
# and their digits are left out of the comparison on both sides: Whisper groups a code's
# digits its own way ("AL-141-0-CVI-55-(0023)" -> "АЛ-10410CVI-550023", "Эхо-эхо 71").
_CODE = re.compile(r"[^\W\d_]-?\d|\d-\d")


def _words(text, language=None, codes=False):
    """Normalized words of `text`; codes=True (a line with a code, see has_code) leaves digits out."""
    text = re.sub(r"\d+", " ", str(text or "")) if codes else text
    return ref_check._normalize(text, language).split()


def _ratio(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


@dataclass
class _Unit:
    """A word of a text, or a written form with its readings (spoken_forms.forms), as normalized words: `options`
    [[word, ...], ...] with the written form first, `choice` the one taken, `tokens` the indexes of the text's
    whitespace-separated words that it stands for."""
    options: list
    tokens: frozenset
    choice: int = 0

    @property
    def words(self):
        return self.options[self.choice]


def _units(text, language):
    """The units of `text` in order: its written forms with their readings in `language`, the rest word by word."""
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

    for form in spoken_forms.forms(text, language):
        plain(pos, form.start)
        options = []
        for reading in form.readings:
            words = ref_check._normalize(reading, language).split()
            if words and words not in options:
                options.append(words)
        if options:
            units.append(_Unit(options, tokens(form.start, form.end)))
        pos = form.end
    plain(pos, len(text))
    return units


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
class _Compared:
    """A line and a transcript as the checks compare them (_prepared): the words of each, the tokens that each word
    stands for, and which heard words were heard with other letters (_resplit)."""
    exp: list
    exp_owners: list
    got: list
    got_owners: list
    misheard: list


def _prepared(expected, heard, language):
    """The line and the transcript as the checks compare them (_Compared): each written form in the reading said
    (_choose_readings), and heard words that say a stretch of the line with other word boundaries replaced by the
    line's words (_resplit)."""
    codes = has_code(expected)
    if codes:
        expected, heard = re.sub(r"\d+", " ", str(expected or "")), re.sub(r"\d+", " ", str(heard or ""))
    line, said = _units(expected, language), _units(heard, language)
    _choose_readings(line, said)
    exp, exp_owners = _flat(line)
    got, got_owners = _flat(said)
    got, got_owners, misheard = _resplit(exp, got, got_owners)
    return _Compared(exp, exp_owners, got, got_owners, misheard)


def heard_words(heard):
    """A transcript as normalized words, for comparing two takes of a line."""
    return _words(heard or "")


def needs_check(text, policy):
    """Whether a clip of `text` is checked under `policy` (Route.check): the ending check needs MIN_WORDS words, the
    whole-line check one."""
    return len(_words(text)) >= (MIN_WORDS if policy == "ending" else 1)


def has_code(text):
    return bool(_CODE.search(str(text or "")))


def ending_heard(expected, heard, language=None):
    """True when the transcript `heard` ends with the last words of `expected`.

    The line's last word must be among the last three heard words (Whisper may
    add a word or two at the end), and its last TAIL_WORDS words must match a
    run of the last heard words. `language` (the setting's name) spells out the
    line's numbers the way Whisper writes them.
    """
    compared = _prepared(expected, heard, language)
    return _ending_heard(compared.exp, compared.got)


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


def _resplit(exp, got, owners):
    """(`got`, `owners`: the tokens of each word, `misheard`: whether each word stands for heard letters that differ
    from it) with every stretch that differs from its stretch of `exp` only in word boundaries (RESPLIT_LETTERS)
    replaced by the line's words, which stand for all tokens of the stretch."""
    out, out_owners, misheard = [], [], []
    for op, i1, i2, j1, j2 in _alignment(exp, got):
        if op == "replace":
            line, heard = "".join(exp[i1:i2]), "".join(got[j1:j2])
            same = sum(block.size for block in
                       difflib.SequenceMatcher(None, line, heard, autojunk=False).get_matching_blocks())
            if len(line) - same <= RESPLIT_LETTERS and len(heard) - same <= RESPLIT_LETTERS:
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
    [(unmatched heard words, how many of them are insertions, inside the line)].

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
            runs.append((unmatched, len(unmatched) - missing, i1 < len(exp)))
    return runs


def _dropped_runs(exp, got, ops):
    """Runs of consecutive line words, before the line's end, that are not heard
    (no fuzzy match among the heard words of the same differing stretch, not even
    as one joined word) and are long enough to be a dropped phrase."""
    runs = []
    for op, i1, i2, j1, j2 in ops:
        if op not in ("delete", "replace") or i2 >= len(exp):
            continue
        heard = got[j1:j2]
        run = []
        for word in exp[i1:i2] + [None]:
            if word is not None and not any(_ratio(word, w) >= LAST_WORD_MATCH for w in heard):
                run.append(word)
                continue
            joined = "".join(run)
            if (len(run) >= DROPPED_RUN_WORDS and len(joined) >= DROPPED_RUN_LETTERS
                    and not any(_ratio(joined, w) >= LAST_WORD_MATCH for w in heard)):
                runs.append(run)
            run = []
    return runs


def whole_line_problem(expected, heard, seconds, language=None):
    """Why a clip of `seconds` whose whole transcript is `heard` does not speak
    `expected`: "ends early", "misses words", "repeats words", "extra words", "too long", or ""."""
    compared = _prepared(expected, heard, language)
    exp, got = compared.exp, compared.got
    if not exp:
        return ""
    if not _ending_heard(exp, got):
        return "ends early"
    ops = _alignment(exp, got)
    if _coverage(exp, got, ops) < WHOLE_MIN_COVERAGE or _dropped_runs(exp, got, ops):
        return "misses words"
    factor, extra = MAX_EXTRA_WORDS
    if len(got) > factor * len(exp) + extra:
        return "repeats words"
    runs = _inserted_runs(exp, got, ops)
    line_words = set(exp)
    if any(count >= REPEAT_RUN_WORDS and sum(w in line_words for w in words) * 2 >= len(words)
           for words, count, _ in runs):
        return "repeats words"
    if any(inside and (count >= REPEAT_RUN_WORDS or max(map(len, words)) >= JUNK_WORD_LETTERS)
           for words, count, inside in runs):
        return "extra words"
    if seconds > len(ref_check._normalize(expected, language)) / MIN_CHARS_PER_SECOND + SLACK_SECONDS:
        return "too long"
    return ""


_STATE_ORDER = ("missing", "extra", "similar", "same", "before")


def compare_words(expected, heard, language=None):
    """Word-by-word comparison of a line with the transcript of its clip's end, for review.

    Returns (line, heard): lists of [word as written, state]. States: "same";
    "similar" (a fuzzy match, e.g. a misheard name); "missing" (a line word not
    heard); "extra" (heard, not in the line); "before" (words before the first
    match: the transcript covers only the clip's last seconds); "" for a token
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

    def per_token(display, owner, states):
        merged = [set() for _ in display]
        for n, state in enumerate(states):
            for token in owner[n]:
                merged[token].add(state)
        return [[word, next((s for s in _STATE_ORDER if s in found), "")]
                for word, found in zip(display, merged)]

    return per_token(exp_display, exp_owner, exp_state), per_token(got_display, got_owner, got_state)


def check_clip(path, text, language, whole=False):
    """(ok, transcript heard, reason it failed or "") for a clip of `text`, spoken in
    `language` (a name in config_store.LANGUAGE_CODES).

    whole=False hears the clip's last seconds and checks only its ending;
    whole=True hears the whole clip (whole_line_problem)."""
    import soundfile as sf

    seconds = sf.info(path).duration
    digits, code = has_code(text), config_store.LANGUAGE_CODES[language]
    if whole:
        heard = ref_check.transcribe(path, language=code, last_seconds=None, digits=digits)
        reason = whole_line_problem(text, heard, seconds, language)
        return not reason, heard, reason
    heard = ""
    for n, window in enumerate(TAIL_WINDOWS_SECONDS):
        if n and seconds <= window:
            break  # this window would hear the same audio again
        heard = ref_check.transcribe(path, language=code, last_seconds=window, digits=digits)
        if ending_heard(text, heard, language):
            return True, heard, ""
    return False, heard, "ends early"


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

    on_result(job, ok, heard, error, reason)
    receives each result, with error set (and ok None) when the check itself
    could not run. on_busy(True) is called when the first clip is submitted, on_busy(False)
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
                    ok, heard, reason = self._check_fn(job.file, job.text, job.language, job.policy == "whole_line")
                    error = None
                except Exception as e:
                    ok, heard, reason, error = None, "", "", str(e)
                self._on_result(job, ok, heard, error, reason)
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
