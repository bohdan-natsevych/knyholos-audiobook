import collections
import contextlib
import functools
import os
import itertools
import json
import subprocess
import threading
import zipfile
import re
import time
import uuid
import hashlib
import logging
from dataclasses import dataclass, replace
from datetime import datetime
from typing import NamedTuple
import numpy as np
import soundfile as sf
import clip_check
import config_store
import drama3_tts
import exports
import failed_parts
import paths
import routing
import script_check
import script_stages
import text_integrity
import voice_assets
from utils import (MissingBookError, ProjectFileError, atomic_json_write, file_sha256, get_speaker, load_speaker_lines,
                   lines_lock, project_book, read_book, read_json_list, read_json_object, read_lines, read_narration,
                   read_voices, replace_with_retries, save_narration, source_id, wait_while_in_use)
from book_structure import HEADING, SCENE_BREAK
from jobs import JobCancelled, JobRegistry, dropped_when
from render_request import (MIN_TEXT_CHARS, DirectionTooLong, configured_seed, draw_seed, engine_input, render_request,
                            segments_for, split_in_two, split_long_text, text_budget)
from spoken_forms import spoken_text
from tts import TTSEngine, sanitize_filename
from pydub import AudioSegment

MAX_CHUNK_CHARS = 500
# CLAUDE CODE: Silence between the parts of a line that is rendered in parts (_LineRoutes.requests).
PART_JOIN_PAUSE_MS = 300


@functools.lru_cache(maxsize=1024)
def _digest(path, size, mtime_ns):
    """SHA-256 of a file. CLAUDE CODE: The size and time are only the key of the cache: the page asks for the
    signatures of all lines every few seconds."""
    return file_sha256(path)


class ReferenceInUse(OSError):
    """The reference clip of a voice cannot be read now, so nobody can tell which clips it made."""


def _is_structural_text(text):
    """Check if text is a title, chapter heading, dedication, or other structural fragment."""
    stripped = text.strip()
    if not stripped:
        return True
    # Very short and not a full sentence (no sentence-ending punctuation)
    if len(stripped) < 80 and not stripped[-1] in '.!?':
        return True
    return False


# CLAUDE CODE: chunk["check"] = {"state", "take", "reason", "heard", "accepted"} belongs to one take of the line: "take" is
# the clip_version of the clip that it is about, and a check of another take counts as never made.
# "pending" / "checking": a job of the ClipChecker hears it (or it waits for the voice settings, _waiting_checks), never
# otherwise (_settle_checks); "passed" / "failed" / "uncertain": what was heard (for the last two "reason" is the kind of
# the clip_check.CheckResult and "at" the index of the first line word involved; "language" and "policy" are those it was
# heard in and by, which its review compares by; "all_heard" (only when true) that "heard" is of the whole clip although
# the ending check heard it (clip_check.WholeClipTranscript); "confirmed" [[identifier, heard form]] the confirmed
# hearings that the verdict rests on, _settle_hearings); "unverified": nobody heard it (checks off, the checker could not
# run, or its check did not end; "error" says why the checker could not run); "exempt": the policy of its route does not
# check such a line. "accepted" {"take", "at", "note", "state"} is the user's word that this take may go into a final,
# given while its check was in "state". The render's outcome is the row's "status".
HEARD_WRONG = ("failed", "uncertain")
CHECKS_OFF = "the clip checks are off"
NOT_CHECKED = "its check did not end"
# What the log of a job says while its clips are heard, and at most how often.
CHECKS_GO_ON = "The clip checks go on: {} clip(s) still wait"
CHECKS_LOG_SECONDS = 60


def new_check(state, take, reason=None, **fields):
    return {"state": state, "take": take, "reason": reason, "heard": None, "accepted": None, **fields}


def take_check(chunk):
    """The check of the line's current take, None when it has none."""
    check = chunk.get("check")
    return check if check and check["take"] == chunk.get("clip_version") else None


def check_state(chunk):
    check = take_check(chunk)
    return check["state"] if check else "unverified"


def check_satisfied(chunk):
    """Whether the check that the line's current take needs is satisfied: it passed, its route does not check it,
    or the user accepted this take. Whether it matters for a final is said by check_blocks.
    CLAUDE CODE: An acceptance given to a clip that nobody had heard does not cover a later "failed" or "uncertain" of
    the take; one given to a failed or uncertain clip stays through every later result."""
    check = take_check(chunk)
    if not check:
        return False
    if check["state"] in ("passed", "exempt"):
        return True
    accepted = check.get("accepted") or {}
    return accepted.get("take") == check["take"] and (check["state"] not in HEARD_WRONG
                                                      or accepted.get("state") in HEARD_WRONG)


def check_blocks(chunk, checks_on):
    """Whether the check of the current take of a rendered line keeps it out of a final: the one rule for the exports,
    the project status, the results of renders and the page, which gets it with each line. With tts.check_clips off
    (`checks_on` false) every clip counts as checked, whatever its check says."""
    return checks_on and not check_satisfied(chunk)


def check_failed(chunk, checks_on):
    """True for a line whose take a failed check keeps out of a final: retries and "Record the rest" render it again (an
    "uncertain" one is left to the user)."""
    return check_state(chunk) == "failed" and check_blocks(chunk, checks_on)


def check_problem(chunk):
    """Why the check of a take that blocks (check_blocks) is not satisfied, for the user."""
    check = take_check(chunk) or {}
    state = check.get("state", "unverified")
    if state in ("failed", "uncertain"):
        return check.get("reason") or state
    if state == "unverified":
        return f"not checked: {check.get('reason') or 'the clip was never checked'}"
    return "not checked yet"


def _make_chunk(speaker, text, instruct, pause_after=None):
    """Build a chunk dict, omitting pause_after when None for clean JSON."""
    chunk = {"speaker": speaker, "text": text, "instruct": instruct}
    if pause_after is not None:
        chunk["pause_after"] = pause_after
    return chunk


def group_into_chunks(script_entries, max_chars=MAX_CHUNK_CHARS, text_limit=None):
    """Group consecutive entries by same speaker into chunks up to max_chars.

    `text_limit(speaker, instruct)`, when given, caps a chunk's text further (at
    least MIN_TEXT_CHARS): what the TTS input allows beside what the engine adds.
    An entry longer than its limit is split at sentence or clause boundaries.
    A scene break record ends the current chunk and sets scene_break_after on
    it; a heading record becomes its own chunk with "heading": true. Text is
    never merged across either. A chunk has the "src" of all its entries as a list. Entries marked
    "fallback" are not merged with others, and their chunks have the mark.
    """
    chunks = []
    current = None

    def flush():
        nonlocal current
        if current is not None:
            chunks.append(current)
            current = None

    for entry in script_entries:
        structure = entry.get("structure")
        if structure == SCENE_BREAK:
            flush()
            if chunks:
                chunks[-1]["scene_break_after"] = True
            continue
        if structure == HEADING:
            flush()
            heading = _make_chunk(get_speaker(entry), entry.get("text", ""), entry.get("instruct", ""))
            heading["heading"] = True
            if entry.get("chapter_numeral"):
                heading["chapter_numeral"] = True
            chunks.append(heading)
            continue

        speaker = get_speaker(entry)
        instruct = entry.get("instruct", "")
        limit = max_chars if text_limit is None else max(MIN_TEXT_CHARS, min(max_chars, text_limit(speaker, instruct)))
        pieces = split_long_text(entry.get("text", ""), limit) or [""]
        for n, text in enumerate(pieces):
            # Only the last piece of an entry carries the entry's pause_after.
            pause_after = entry.get("pause_after") if n == len(pieces) - 1 else None
            # Don't merge structural text (titles, chapter headings, dedications)
            if (current is not None and speaker == current["speaker"] and instruct == current["instruct"]
                    and bool(entry.get("fallback")) == bool(current.get("fallback"))
                    and not _is_structural_text(current["text"]) and not _is_structural_text(text)
                    and len(current["text"]) + 1 + len(text) <= limit):
                current["text"] = current["text"] + " " + text
                # Last merged entry's pause_after wins
                if pause_after is not None:
                    current["pause_after"] = pause_after
            else:
                flush()
                current = _make_chunk(speaker, text, instruct, pause_after)
                if entry.get("fallback"):
                    current["fallback"] = True
            if "src" in entry and entry["src"] not in current.setdefault("src", []):
                current["src"].append(entry["src"])
    flush()
    return chunks


def _new_uid():
    return uuid.uuid4().hex[:12]


logger = logging.getLogger(__name__)


class _LineRoutes:
    """The routes and render signatures of lines for one set of voice settings and settings. Each
    speaker is resolved once and each reference file looked at once, so make a new one for every pass."""

    def __init__(self, voice_config, config):
        self._voice_config, self._config = voice_config, config
        self._voices = {}       # {speaker: (canonical speaker, Route), or why it has none}
        self._digests = {}      # {ref_audio of a voice: its _digest, or the OSError of a clip that cannot be read}

    def voice(self, chunk):
        """(the speaker whose voice reads the line, its routing.Route). Raises RouteError."""
        speaker = get_speaker(chunk)
        if speaker not in self._voices:
            try:
                self._voices[speaker] = (routing.canonical_speaker(speaker, self._voice_config),
                                         routing.resolve(speaker, self._voice_config, self._config))
            except routing.RouteError as e:
                self._voices[speaker] = e.reason
        found = self._voices[speaker]
        if isinstance(found, str):
            raise routing.RouteError(speaker, found)
        return found

    def signature(self, chunk):
        """Hash of everything that decides how the line's clip sounds: what the engine gets for each part of the
        line, the engine, its model and language, the content of the voice's reference, and the seed that the
        settings give (a random one is the same whatever was drawn). Raises RouteError and ReferenceInUse."""
        canonical, route = self.voice(chunk)
        voice = self._voice_config[canonical]
        # CLAUDE CODE: Hashed into every stored render_sig: a renamed key makes the clips of all books stale.
        payload = {
            "sent": [engine_input(request, route) for request in self.requests(chunk, drawn_seed=0)],
            "engine": route.engine,
            "provider": route.provider.split(":")[0],   # without its address
            "model": route.model_id,
            "language": route.language,
            "voice": {"reference": self._reference_digest(voice["ref_audio"]), "transcript": voice["ref_text"]}
            if voice["type"] == "clone" else voice["voice"],
            "seed": configured_seed(voice, self._config["tts"]["batch_seed"])[0],
        }
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def is_current(self, chunk, while_in_use=True):
        """True when the line's clip is what a render would make now; `while_in_use` when nobody can tell
        (ReferenceInUse). Never for a line without a word, which nothing renders."""
        if not script_check.has_word(chunk.get("text", "")):
            return False
        try:
            return chunk.get("render_sig") == self.signature(chunk)
        except routing.RouteError:
            return False
        except ReferenceInUse:
            return while_in_use

    def requests(self, chunk, attempt=0, drawn_seed=None, split=False):
        """The render_request.RenderRequest of each part of a line, in their order: one, unless its text is too long
        for one pass of the engine (segments_for). With `split` each of these is cut in two again. Raises RouteError."""
        canonical, route = self.voice(chunk)
        request = render_request(chunk, self._voice_config[canonical], route, self._config["tts"]["batch_seed"],
                                 attempt, drawn_seed)
        texts = segments_for(request, route, get_speaker(chunk))
        if split:
            texts = [half for text in texts for half in split_in_two(text)]
        return [replace(request, text=text) for text in texts]

    def snapshot(self, chunk, order):
        """The line as a render takes it now (RowSnapshot)."""
        row = RowSnapshot(chunk["uid"], chunk.get("text", ""), chunk.get("instruct", ""), chunk["speaker"], self, order,
                          chapter_numeral=bool(chunk.get("chapter_numeral")))
        try:
            row.canonical, row.route = self.voice(chunk)
            row.render_sig = self.signature(chunk)
        except (routing.RouteError, ReferenceInUse) as e:
            row.error = str(e)
        return row

    def read_references(self, in_use=()):
        """Read every reference clip now, and wait a moment for one that another program holds; returns self.
        Call it before _chunks_lock is taken: nothing waits for a clip after that. Those of `in_use` (references_in_use
        of an earlier pass) are not waited for again."""
        wait = True
        for voice in self._voice_config.values():
            path = voice.get("ref_audio") if isinstance(voice, dict) and voice.get("type") == "clone" else None
            if path and path not in self._digests:
                self._read_reference(path, wait and path not in in_use)
                wait = wait and not isinstance(self._digests[path], PermissionError)
        return self

    def references_in_use(self):
        """The reference clips that could not be read."""
        return {path for path, digest in self._digests.items() if isinstance(digest, OSError)}

    def in_use(self, chunk):
        """True when nobody can tell whether the line's clip is current (ReferenceInUse)."""
        try:
            self.signature(chunk)
        except ReferenceInUse:
            return True
        except routing.RouteError:
            pass
        return False

    def _read_reference(self, path, wait):
        file = paths.data_path(path)

        def read():
            st = os.stat(file)
            return _digest(file, st.st_size, st.st_mtime_ns)
        try:
            self._digests[path] = wait_while_in_use(read) if wait else read()
        except OSError as e:
            self._digests[path] = e

    def _reference_digest(self, path):
        if path not in self._digests:
            self._read_reference(path, wait=False)
        digest = self._digests[path]
        if isinstance(digest, OSError):
            raise ReferenceInUse(f"the reference clip {path} cannot be read now ({digest}): close what uses it and try again")
        return digest


# How the render of a line ended (ProjectManager.generate_chunk_audio).
RENDERED, FAILED, INVALIDATED = "rendered", "failed", "invalidated"
# Why a line got nothing from its render: INVALIDATED.
LINE_EDITED = "the line was edited"
VOICE_CHANGED = "its voice or the settings were changed"
NEWER_CLIP = "another render gave the line a newer clip"
LINE_DELETED = "the line was deleted"
INVALIDATED_REASONS = (LINE_EDITED, VOICE_CHANGED, NEWER_CLIP, LINE_DELETED)


@dataclass(eq=False)
class RowSnapshot:
    """A line as one render of it took it. What that render makes belongs to the line only while the line, its
    voice and the settings still give `render_sig` (ProjectManager._outdated)."""
    uid: str
    text: str
    instruct: str
    speaker: str
    lines: _LineRoutes              # of the voices and settings that the render works with
    order: int                      # a take that began later has a higher one
    canonical: str = ""             # the speaker whose voice reads the line
    route: routing.Route | None = None
    render_sig: str | None = None   # None: nothing renders its voice, `error` says why
    error: str | None = None
    chapter_numeral: bool = False

    def content(self):
        return {"text": self.text, "instruct": self.instruct, "speaker": self.speaker,
                "chapter_numeral": self.chapter_numeral}

    def same_content(self, chunk):
        return (self.text, self.instruct, self.speaker) == (
            chunk.get("text", ""), chunk.get("instruct", ""), get_speaker(chunk))


class _Batch:
    """The clip checks of one render job or, with `asked`, of a check that the user started, which hears also while the checks are off.
    What they said, also of clips whose lines have another clip or are gone by now: `submitted` {audio_path}, of these
    `passed` {audio_path}, `failed` {audio_path: the CheckResult with "heard", the words heard} (failed or uncertain),
    `errors` {audio_path: why the check could not run} and `heard_twice` {audio_path}, those that got a second hearing
    (clip_check.ClipChecker)."""

    def __init__(self, asked=False):
        self.submitted, self.passed, self.failed, self.errors, self.heard_twice = set(), set(), {}, {}, set()
        self.asked = asked
        self.switched_off = False   # the checks were switched off while one of them waited (drop_checks)

    def unheard(self):
        """The clips that TinyASR has not heard (yet): their check could not run, was dropped or still goes on."""
        return self.submitted - self.passed - self.failed.keys()

    def pending(self):
        return self.unheard() - self.errors.keys()


@dataclass(eq=False)
class _RenderEnd:
    """What the render of a line made: the chunk fields of a clip or of a failure, None when it made nothing."""
    row: RowSnapshot
    fields: dict | None = None


def chunk_text_limit(voice_config, config):
    """CLAUDE CODE: text_limit for group_into_chunks when the engine of clone voices has a
    limit (Route.max_input_chars): the longest text that is one segment (render_request.segments_for)
    with the line's direction, so each line is one generation pass. Speakers without a voice
    yet count as clone voices (persona voices are). None for an engine without a limit."""
    clone = routing.clone_route(config)
    if clone.max_input_chars is None:
        return None
    lines = _LineRoutes(voice_config, config)

    def text_limit(speaker, instruct):
        voice, route = {}, clone
        try:
            voice = voice_config.get(routing.canonical_speaker(speaker, voice_config)) or {}
            route = lines.voice({"speaker": speaker})[1]
        except routing.RouteError:
            pass
        # The seed takes no room, and that of a voice without a route may be no number.
        budget = text_budget(render_request({"instruct": instruct}, {**voice, "seed": -1}, route, None), route)
        return MAX_CHUNK_CHARS * 100 if budget is None else budget
    return text_limit


def _grouped(entries, voice_config, config):
    """The script's `entries` grouped into the lines of chunks.json."""
    return group_into_chunks(entries, max_chars=config["tts"]["max_chunk_chars"],
                             text_limit=chunk_text_limit(voice_config, config))


def editor_lines(root_dir, config):
    """[{"speaker", "text"}] of the lines of chunks.json; before there are any, of those that the script
    becomes. Writes nothing. Raises ProjectFileError for a file that cannot be used."""
    lines = load_speaker_lines(root_dir)
    try:
        if not lines or read_lines(os.path.join(root_dir, "chunks.json")):
            return lines
    except FileNotFoundError:
        pass
    entries = read_json_list(os.path.join(root_dir, "annotated_script.json"))
    voice_config = read_voices(os.path.join(root_dir, "voice_config.json"))
    return [{"speaker": row["speaker"], "text": row["text"]} for row in _grouped(entries, voice_config, config)]


class ExportBlocked(Exception):
    """An export that is refused, or whose file cannot be made or is not whole."""


class ExportPlan(NamedTuple):
    """What an export of the lines as they are now would find (ProjectManager.export_plan)."""
    spoken: list        # _spoken_lines
    problems: list      # (line, why): those that a preview leaves out too
    lines_digest: str   # text_integrity.lines_digest of all lines
    unchecked: list     # (line, why): the "done" lines whose check blocks (check_blocks)
    pauses: tuple       # ProjectManager._load_pause_defaults

    def lines(self, allow_partial):
        """The lines of a preview; those of a final are all with text, or none while it is refused."""
        if not allow_partial:
            return [] if self.problems or self.unchecked else self.spoken
        missing = {id(c) for c, _ in self.problems}
        return [c for c in self.spoken if id(c) not in missing]

    def timeline(self, allow_partial):
        return _timeline_of(self.lines(allow_partial), self.pauses)


def _spoken_lines(chunks):
    """The lines that an export reads: those with a word (script_check.has_word). A scene break behind a line without
    one stands behind the line before it."""
    spoken = []
    for chunk in chunks:
        if script_check.has_word(chunk.get("text", "")):
            spoken.append(chunk)
        elif chunk.get("scene_break_after") and spoken:
            spoken[-1] = {**spoken[-1], "scene_break_after": True}
    return spoken


def _timeline_of(lines, pauses):
    """The exports.timeline_digest of these lines, None without any."""
    return exports.timeline_digest(lines, [
        _pause_between(*pair, pauses) for pair in itertools.pairwise(lines)]) if lines else None


def _pause_between(chunk, following, pauses):
    """The silence in ms between two lines; `pauses`: ProjectManager._load_pause_defaults."""
    between_speakers, same_speaker, scene_break = pauses
    if chunk.get("pause_after") is not None:
        return int(chunk["pause_after"])
    if chunk.get("scene_break_after"):
        return scene_break
    return same_speaker if following["speaker"] == chunk["speaker"] else between_speakers


# CLAUDE CODE: How much longer or shorter than its timeline an export may be, in seconds: half a second and what the
# encoder adds, measured with ffmpeg at 16 to 48 kHz (libmp3lame up to 33 ms, aac nothing).
_LENGTH_TOLERANCE = {"mp3": 0.535, "m4b": 0.5}
# CLAUDE CODE: Of the files that an export works on: without loss, small where a track is silent, and as long as a book
# can be (36 bits of frames, 432 hours at 44.1 kHz; a WAV ends at 4 GB, 13.5 hours).
_LOSSLESS = {"channels": 1, "format": "FLAC", "subtype": "PCM_16"}
_CHANGED_MEANWHILE = "The book changed during the export, so its result is outdated: export again."


# What an engine says to show that it works (ProjectManager.test_clip).
TEST_LINE = {"Russian": "Это проверка голоса.", "English": "This is a test of the voice."}


class NotAccepted(Exception):
    """There is no acceptance of that take to take back."""


class LineGone(Exception):
    """No line has the uid that a request names: it was deleted, or its script was replaced."""

    def __init__(self):
        super().__init__("This line is no longer in the script, so nothing was changed. Load the lines again.")


class HearingRefused(Exception):
    """A hearing that cannot be confirmed or taken back (ProjectManager.confirm_hearing, take_back_hearing): `why`."""

    def __init__(self, why):
        super().__init__(f"Nothing was changed: {why}.")
        self.why = why


class AcceptRefused(Exception):
    """Lines whose take cannot be accepted (ProjectManager.accept_clips): `refused` {uid: why}."""

    def __init__(self, refused):
        super().__init__(f"{len(refused)} line(s) cannot be accepted: {next(iter(refused.values()))}")
        self.refused = refused


# CLAUDE CODE: Part of chunks_tag: code changes take effect only with a restart.
_PROCESS_TAG = uuid.uuid4().hex
# CLAUDE CODE: Longest time a clip check result waits in memory for a chunks.json write.
CHECK_RESULT_SAVE_SECONDS = 60
# CLAUDE CODE: How many recently sent chunk lists chunk_list_changes can diff against
# (one per window of the page is enough; one that is further behind gets the whole list).
CHUNK_LISTS_KEPT = 8
_CLIP_NAME = re.compile(r"voiceline_([^_]+)_.*\.wav")


class _LinesLock:
    """Held for every read and write of chunks.json, by one thread of all processes at a time.
    CLAUDE CODE: A script or review process replaces the lines at its end (utils.lines_lock): without the lock a read
    before that and its write after it would bring the old lines back."""
    def __init__(self, chunks_path):
        self._chunks_path = chunks_path
        self._thread_lock = threading.Lock()
        self._process_lock = None

    def __enter__(self):
        self._thread_lock.acquire()
        try:
            process_lock = lines_lock(self._chunks_path)
            process_lock.__enter__()
            self._process_lock = process_lock
        except BaseException:
            self._thread_lock.release()
            raise

    def __exit__(self, *error):
        try:
            self._process_lock.__exit__(*error)
        finally:
            self._thread_lock.release()

    def in_process(self):
        """For what this process keeps in memory about the lines, when the file cannot be had."""
        return self._thread_lock


class ProjectManager:
    def __init__(self, root_dir, job_listener=None):
        """`job_listener`: gets (who, message) of each line that a job of this project logs."""
        self.root_dir = root_dir
        self.jobs = JobRegistry(job_listener)
        self.script_path = os.path.join(root_dir, "annotated_script.json")
        self.chunks_path = os.path.join(root_dir, "chunks.json")
        self.voicelines_dir = os.path.join(root_dir, "voicelines")
        self.voice_config_path = os.path.join(root_dir, "voice_config.json")
        self.text_check_path = os.path.join(root_dir, text_integrity.CHECK_FILE)
        self.confirmed_path = os.path.join(root_dir, clip_check.CONFIRMED_FILE)
        self.config_path = paths.config_path()
        self.exports = exports.Exports(root_dir)

        # Ensure voicelines dir exists
        os.makedirs(self.voicelines_dir, exist_ok=True)

        self.engine = None
        self._engine_lock = threading.Lock()
        self._chunks_lock = _LinesLock(self.chunks_path)
        # CLAUDE CODE: {uid: _RenderEnd} of the lines whose clip was stored as soon as the engine rendered
        # it; it is recorded in chunks.json with the rest of their batch (guarded by _chunks_lock).
        self._unsaved_clips = {}
        # CLAUDE CODE: The RowSnapshot of each line that a render works on, once per render; and the numbers
        # that say which take of a line began last (guarded by _chunks_lock).
        self._rendering = set()
        self._orders = itertools.count(1)
        # CLAUDE CODE: The uids of the lines of a batch render that no model call has taken up yet.
        self._queued = set()
        # CLAUDE CODE: {uid: (clip_version, order of its take)} of the clips recorded since the app started.
        self._clip_orders = {}
        # CLAUDE CODE: Clips that lost their line or never got it, deleted once chunks.json names them no more
        # (_delete_dropped).
        self._dropped_clips = set()
        # CLAUDE CODE: (audio_path, clip_bytes) of the lines that were "done" when they were last read or written:
        # chunks_tag looks for damage among these clips.
        self._done_clips = frozenset()
        # CLAUDE CODE: The reference clips that the last _refresh could not read (_LineRoutes.references_in_use).
        self._references_in_use = frozenset()
        # CLAUDE CODE: Check results for clips already in chunks.json: {(uid, clip_version): [job, ok, heard,
        # error, CheckResult or None, reported, hearings]}. _read_chunks applies them to every read, so readers see them at
        # once; the file gets them with its next write, at the latest CHECK_RESULT_SAVE_SECONDS
        # after the first one (save_check_results), instead of a ~5 MB write per result. Results
        # lost in a crash leave the checks of their takes "checking", and resume_interrupted_checks checks them again.
        self._unsaved_checks = {}
        # CLAUDE CODE: The _RenderEnd of each render that ended while chunks.json could not be read or
        # written, in the order of their ends. They reach readers and the file as _unsaved_checks do; in the
        # file such a line is "generating", with its old clip, until then.
        self._unsaved_ends = []
        self._unsaved_version = 0   # part of chunks_tag: counts what was added to these two
        self._save_timer = None
        # CLAUDE CODE: {uid: clip_version} of the clips an earlier run left unchecked whose check cannot
        # be queued while config.json or voice_config.json is damaged; refresh_stale queues them once
        # both can be read (guarded by _chunks_lock).
        self._waiting_checks = {}
        # CLAUDE CODE: {version: (uids in order, {uid: row digest})} of the chunk lists
        # chunk_list_changes saw last, oldest first.
        self._sent_chunk_lists = {}
        self._sent_chunk_lists_lock = threading.Lock()
        # CLAUDE CODE: The checks of rendered clips (clip_check.py), on a background thread.
        self._check_job_running = None   # the job of the clips that wait for their check
        self.clip_checker = clip_check.ClipChecker(self._apply_check_result, on_busy=self._checks_busy,
                                                   confirmed_fn=lambda: self._readable_hearings() or {})

    def engine_and_settings(self):
        """(the shared TTS engine, the settings it was made from), made anew when config.json has
        other settings; the engine is None when that fails. Raises ConfigError for a config.json
        that cannot be used.
        CLAUDE CODE: A render takes both here and uses these settings for the route, the signature
        and the check of its lines, so that they are those of its clips, also while Settings are
        being saved. The lock is held for milliseconds: an engine loads its models on first use."""
        with self._engine_lock:
            config = self._load_config()
            if self.engine is None or self.engine.config != config:
                self.engine = self._create_engine(config)
            return self.engine, config

    def test_clip(self, engine_name, path):
        """Write a short WAV to `path` as this engine (routing.Route.engine) makes one for the project: a line in a voice
        that it renders, or for "qwen_design" a new voice. A voice whose lines a render would refuse is passed over. The
        project keeps nothing of it. Raises what the render raises, and RuntimeError without a voice that can be used."""
        engine, config = self.engine_and_settings()
        if engine is None:
            raise RuntimeError("the TTS engine cannot be made with these settings: see the log of Knyholos")
        text = TEST_LINE[config["language"]]
        if engine_name == "qwen_design":
            engine.design_to(path, "A calm voice of middle age.", text, config["language"], -1)
            return
        voices = self._load_voice_config()
        if engine_name == "qwen_custom":    # a preset voice needs nothing of the project
            voices = {**voices, "(test)": {"type": "custom", "voice": "Ryan"}}
        lines, refused = _LineRoutes(voices, config), []
        for speaker in voices:
            line = {"speaker": speaker, "text": text, "instruct": ""}
            try:
                canonical, route = lines.voice(line)
            except routing.RouteError:
                continue
            if canonical != speaker or route.engine != engine_name:
                continue
            if reason := engine.reference_error(speaker, voices):
                refused.append(str(routing.RouteError(speaker, reason)))
                continue
            try:
                requests = lines.requests(line)
            except DirectionTooLong as e:
                refused.append(str(e))
                continue
            engine.generate_voice(requests[0], speaker, voices, path)
            return
        if refused:
            raise RuntimeError(f"no voice of the project can be rendered by {engine_name}: {'; '.join(refused)}")
        raise RuntimeError(f"the project has no voice yet that {engine_name} can render: give a speaker one on Voices")

    def get_engine(self):
        """The engine of engine_and_settings."""
        return self.engine_and_settings()[0]

    def reset_engine(self, change_settings=None):
        """Drop the shared TTS engine and its models. True when there was one. `change_settings` is
        called first and may write config.json.
        CLAUDE CODE: Both in one step, else a render in between makes an engine that is dropped."""
        with self._engine_lock:
            if change_settings:
                change_settings()
            had_engine, self.engine = self.engine is not None, None
            return had_engine

    @staticmethod
    def _create_engine(config):
        try:
            engine = TTSEngine(config)
            print(f"TTS engine initialized (clone_engine={config['tts']['clone_engine']})")
            return engine
        except Exception as e:
            print(f"Failed to initialize TTS engine: {e}")
            return None

    def _load_config(self):
        """The settings (config_store.effective). Raises ConfigError for a config.json that cannot
        be used. CLAUDE CODE: So work that marks lines or has rendered clips reads it once,
        before that, and hands it on: a file damaged meanwhile then cannot stop it half way."""
        return config_store.effective(self.config_path)

    # --- Clip checks --------------------------------------------------------
    # CLAUDE CODE: A rendered clip is "done" with the check of its take (see above new_check): "checking" until TinyASR
    # has heard it (its ending or the whole line: Route.check), "exempt" when the route does not check such a line, and
    # "unverified" while tts.check_clips (default on) is off, which then blocks nothing (check_blocks).

    def checks_on(self):
        """tts.check_clips as it is now, also for a render that began before it was switched. While config.json cannot
        be used nothing says that the checks are off."""
        try:
            return self._load_config()["tts"]["check_clips"]
        except (ProjectFileError, OSError):
            return True

    def _clip_fields(self, text, audio_path, render_sig, request, route):
        """Chunk fields for a freshly rendered clip and whether it must be checked; `text` is what is spoken of the
        line (spoken_text), `request` the RenderRequest that made it, `route` the routing.Route of its voice.

        CLAUDE CODE: clip_version is new for every rendered clip, and it is the take that its check belongs to; the
        page puts it in the audio URL so the browser fetches a clip again only after it was re-rendered."""
        take = uuid.uuid4().hex[:12]
        if not clip_check.needs_check(text, route.check):
            check = new_check("exempt", take)
        elif not self.checks_on():
            check = new_check("unverified", take, CHECKS_OFF)
        else:
            check = new_check("checking", take)
        return {"status": "done", "audio_path": audio_path, "error": None, "render_sig": render_sig, "check": check,
                "clip_version": take, "clip_seed": request.seed, "clip_seed_source": request.seed_source}, \
            check["state"] == "checking"

    @staticmethod
    def _check_job(chunk, route):
        """The check of the current take of a line (its chunk), rendered by `route`, as _submit_checks takes it."""
        return clip_check.CheckJob(uid=chunk["uid"], path=chunk["audio_path"], take=chunk["clip_version"],
                                   route=route.engine, language=route.language, policy=route.check,
                                   render_sig=chunk.get("render_sig"), text=spoken_text(chunk, route.language))

    def _submit_checks(self, jobs, batch=None, rank=clip_check.BATCH_RANK):
        """Queue clips (_check_job) for the clip check. `batch` is the _Batch that they belong to; `rank`: see
        clip_check.LINE_RANK. Call it in the hold of _chunks_lock in which their lines got "checking", so that
        no read finds such a check without its job (_settle_checks). None is queued when the checks were switched off
        meanwhile: _settle_checks makes these clips unverified."""
        if not (batch and batch.asked or self.checks_on()):
            return
        for job in jobs:
            if batch:
                batch.submitted.add(job.path)
            self.clip_checker.submit(replace(job, batch=batch, file=os.path.join(self.root_dir, job.path)), rank)

    def _checks_busy(self, busy):
        """The clips that wait for their check are one job, from the first until none is left."""
        if busy:
            self._check_job_running = self.jobs.adopt("clip_check")
        else:
            job, self._check_job_running = self._check_job_running, None
            self.jobs.finish(job, "cancelled" if job.cancel.is_set() else "succeeded")

    def cancel_checks(self):
        """Drop all clip checks that have not begun, when their job (clip_check) is cancelled."""
        self._release_unchecked(self.clip_checker.drop_pending())

    def drop_checks(self):
        """The checks were switched off: drop those that have not begun, and let nothing wait for the one that has."""
        with self._chunks_lock.in_process():    # a check that is being queued is in the queue then
            self._waiting_checks = {}
            for job in self.clip_checker.jobs():
                if job.batch:
                    job.batch.switched_off = True
            if checks := self._check_job_running:
                checks.log("The clip checks were switched off.")
                self.jobs.cancel(checks.id)
            dropped = self.clip_checker.drop_pending()
        self._release_unchecked(dropped)

    def _release_unchecked(self, jobs):
        """The clips whose check was dropped are unverified (NOT_CHECKED): the queue of the next start takes them up."""
        for job in jobs:
            self._apply_check_result(job, None, "", None)

    def _say_checks_go_on(self):
        """A clip was heard: a line of the job of the queue (clip_check), when its last one is CHECKS_LOG_SECONDS old."""
        job, left = self._check_job_running, len(self.clip_checker.jobs()) - 1
        if job and left and time.time() - job.last_sign >= CHECKS_LOG_SECONDS:
            job.log(CHECKS_GO_ON.format(left))

    def _apply_check_result(self, job, ok, heard, error, result=None, hearings=1):
        """Store a check result on the take that it heard, while the line still has that take (an edit does not end
        it); `ok` None without an error is a check that was dropped, `result` the CheckResult of a clip that is not ok,
        `hearings` how many times TinyASR heard it (clip_check.ClipChecker).
        A clip whose batch is still rendering gets it in its batch's fields (_unsaved_clips),
        any other in _unsaved_checks."""
        if ok is not None or error is not None:
            self._say_checks_go_on()
        with self._chunks_lock.in_process():
            if job.batch:
                if error is not None:
                    job.batch.errors[job.path] = error
                elif ok is False:
                    job.batch.failed[job.path] = {**result, "heard": heard}
                elif ok:
                    job.batch.passed.add(job.path)
                if hearings > 1:
                    job.batch.heard_twice.add(job.path)
            unsaved = self._unsaved_clips.get(job.uid)
            if unsaved is not None and self._is_checked_clip(unsaved.fields, job):
                self._set_check_result(unsaved.fields, job, ok, heard, error, result, f"line {job.uid}",
                                       hearings=hearings)
                return
            if not os.path.exists(self.chunks_path):
                return
            kept = self._unsaved_checks.get((job.uid, job.take))
            if ok is None and kept and kept[1] is not None:
                return      # a check that did not end or could not run leaves what one before it heard
            self._unsaved_checks[job.uid, job.take] = [job, ok, heard, error, result, False, hearings]
            self._unsaved_version += 1
            self._save_later()

    def _save_later(self):
        """Have _unsaved_checks and _unsaved_ends written to chunks.json soon; caller holds _chunks_lock
        or its in_process()."""
        if self._save_timer is None:
            self._save_timer = threading.Timer(CHECK_RESULT_SAVE_SECONDS, self._save_unsaved)
            self._save_timer.daemon = True
            self._save_timer.start()

    def _save_unsaved(self):
        with self._chunks_lock.in_process():
            self._save_timer = None
        try:
            self.save_check_results()
        except OSError as e:
            print(f"The ends of renders and clip checks are not saved yet: {e}")
            with self._chunks_lock.in_process():
                self._save_later()

    # --- The ends of renders --------------------------------------------------
    # CLAUDE CODE: Every take has a file of its own, and its row names it in the same write that gives the
    # row its render_sig: whatever stops in between leaves the row with its old clip, whose sound is unchanged.

    def _lines_now(self):
        """_LineRoutes of the saved voices and settings; None while one of them cannot be read."""
        try:
            return _LineRoutes(self._load_voice_config(), self._load_config())
        except (ProjectFileError, OSError):
            return None

    def _outdated(self, chunk, row, lines):
        """Why nothing that a render of `row` (RowSnapshot) made belongs to its line any more, None while it does.
        `chunk` is the line now (None: deleted), `lines` is _lines_now; while that is None, or the reference of
        the voice cannot be read, the voices and settings of the render count. Caller holds _chunks_lock."""
        if chunk is None:
            return LINE_DELETED
        try:
            render_sig = (lines or row.lines).signature(chunk)
        except routing.RouteError:
            render_sig = None
        except ReferenceInUse:
            return self._outdated(chunk, row, None) if lines else None
        same_content = row.same_content(chunk)
        if render_sig != row.render_sig or (render_sig is None and not same_content):
            return VOICE_CHANGED if same_content else LINE_EDITED
        version, order = self._clip_orders.get(row.uid, (None, 0))
        if order > row.order and (chunk.get("clip_version"), chunk.get("render_sig")) == (version, render_sig):
            return NEWER_CLIP
        return None

    def _apply_end(self, chunk, end, lines):
        """Give the line what its render made, unless that is outdated: returns why (_outdated). A line that is
        left "generating" is released (_release). Caller holds _chunks_lock.
        CLAUDE CODE: An end that waits (_unsaved_ends) is applied to each new read of the file, so this keeps
        nothing that would change the outcome of the next time."""
        clip = (end.fields or {}).get("audio_path")
        why = self._outdated(chunk, end.row, lines)
        if why is None and end.fields:
            if clip:
                if chunk.get("audio_path") not in (None, clip):
                    self._dropped_clips.add(chunk["audio_path"])
                self._clip_orders[end.row.uid] = end.fields["clip_version"], end.row.order
            chunk.update(end.fields)
            return None
        if clip:
            self._dropped_clips.add(clip)
        if chunk is not None and chunk.get("status") == "generating":
            self._release(chunk, lines, self._rendering_uids())
        return why

    def _rendering_uids(self):
        """The uids of the lines that a render works on; caller holds _chunks_lock or its in_process()."""
        return {row.uid for row in self._rendering}

    def _release(self, chunk, lines, rendering):
        """Give a line that is left "generating", and that no render works on (`rendering`: _rendering_uids), the status
        of its clip (_clip_status). While nobody can tell whether the clip that it has is current (`lines` None: the
        voices or the settings cannot be read, or the reference of its voice is in use) it stays "generating", and
        _refresh releases it. Returns whether it was released. Caller holds _chunks_lock.
        CLAUDE CODE: A render that did not get to a line takes nothing from it: a cancelled render of every line leaves
        every current clip done."""
        if chunk.get("status") != "generating" or chunk["uid"] in rendering:
            return False
        if (lines is None or lines.in_use(chunk)) and self._is_intact(chunk.get("audio_path"), chunk.get("clip_bytes")):
            return False
        chunk["status"] = self._clip_status(chunk, lines) if lines else "pending"
        return True

    def _end_renders(self, ends, on_recorded=None):
        """The renders of these lines (_RenderEnd) have ended: record what they made, by the rule of _outdated.
        Returns {uid: why} of the lines that get nothing of it. While chunks.json cannot be read or written, the
        ends wait in _unsaved_ends. on_recorded(that dict) is called in the same hold of the lock, for the checks of
        the clips (_submit_checks).
        CLAUDE CODE: They get there in the hold of the lock in which the write failed: an edit or a check result
        that waits for the lock must find them."""
        ends, outdated, error = list(ends), {}, None
        if not ends:
            return outdated
        try:
            with self._chunks_lock:
                self._forget_renders(ends)
                dropped = set(self._dropped_clips)
                try:
                    chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
                    by_uid, lines = {c["uid"]: c for c in chunks}, self._lines_now()
                    for end in ends:
                        if why := self._apply_end(by_uid.get(end.row.uid), end, lines):
                            outdated[end.row.uid] = why
                    if chunks:
                        self._write_lines(chunks, clean_up=lines is not None)
                    else:
                        # The clips that waited before stay: the file may come back, and names them.
                        self._delete_dropped(chunks, self._dropped_clips - dropped)
                except (OSError, ProjectFileError) as e:
                    error, self._dropped_clips = e, dropped
                    self._keep_ends(ends, outdated)
                if on_recorded:
                    on_recorded(outdated)
        except OSError as e:    # the lines are locked by another process
            error = e
            with self._chunks_lock.in_process():
                self._forget_renders(ends)
                self._keep_ends(ends, outdated)
                if on_recorded:
                    on_recorded(outdated)
        if error:
            print(f"The ends of {len(ends)} render(s) are not saved yet: {error}")
        return outdated

    def _keep_ends(self, ends, outdated):
        """Have these ends wait in _unsaved_ends; caller holds _chunks_lock or its in_process(). What the lines in
        `outdated` got nothing of is not for them later either: they were reported so, and their clip has no check."""
        for end in ends:
            if end.row.uid in outdated and end.fields:
                if end.fields.get("audio_path"):
                    self._dropped_clips.add(end.fields["audio_path"])
                end.fields = None
        self._unsaved_ends.extend(ends)
        self._unsaved_version += 1
        self._save_later()

    def _forget_renders(self, ends):
        """No render works on these lines any more; caller holds _chunks_lock or its in_process().
        CLAUDE CODE: In one step with their ends: a check result in between finds the clip in neither place."""
        for end in ends:
            self._rendering.discard(end.row)
            if self._unsaved_clips.get(end.row.uid) is end:
                del self._unsaved_clips[end.row.uid]

    def _write_lines(self, chunks, clean_up=True):
        """Write the lines that _read_chunks returned in this hold of _chunks_lock, with what was changed in
        them. What waited in memory is in the file then. Without `clean_up` the _dropped_clips wait for the next
        write: when the voices could not be read, _delete_dropped would try that for as long again."""
        self._settle_hearings(chunks)       # a line that is "done" again by this change
        atomic_json_write(chunks, self.chunks_path)
        if self._save_timer is not None:
            self._save_timer.cancel()
            self._save_timer = None
        self._unsaved_checks.clear()
        self._unsaved_ends.clear()
        self._done_clips = self._clips_of_done(chunks)
        if clean_up:
            self._delete_dropped(chunks)

    def _delete_dropped(self, chunks, clips=None):
        """Delete those of the _dropped_clips (or of `clips`, some of them) that neither the lines nor the voices
        name; `chunks` are the lines that chunks.json has now. A clip that a player holds, or whose users cannot
        be read, is tried again after the next write. Returns the number deleted.
        CLAUDE CODE: Only files that are directly in voicelines/: a line can name any path as its clip, since a
        request (restore) or a damaged file can."""
        clips = set(self._dropped_clips if clips is None else clips)
        if not clips:
            return 0
        try:
            used = voice_assets.references(self.root_dir)
        except (ProjectFileError, OSError):
            return 0
        # CLAUDE CODE: By file name only: no two clips have the same one, and clip_key of every line takes too long here.
        def file_name(path):
            return re.split(r"[\\/]", path)[-1].lower()

        named = {file_name(c["audio_path"]) for c in chunks if c.get("audio_path")}
        # The real path of a file takes long too, and most clips are those of a line.
        kept = {clip for clip in clips if file_name(clip) in named}
        self._dropped_clips -= kept
        deleted, folder = 0, os.path.normcase(os.path.realpath(self.voicelines_dir))
        for clip in sorted(clips - kept):
            path = os.path.realpath(os.path.join(self.root_dir, clip))      # also of a short Windows name
            name = os.path.basename(path)
            if os.path.normcase(os.path.dirname(path)) == folder and os.path.isfile(path) \
                    and name.lower() not in named and voice_assets.clip_key(self.root_dir, f"voicelines/{name}") not in used:
                try:
                    os.remove(path)
                    deleted += 1
                except OSError:
                    continue
            self._dropped_clips.discard(clip)
        return deleted

    def remove_render_leftovers(self):
        """Delete what a render or an export of an earlier run of the app left when it was stopped: their temporary
        files and folders, and clips of lines that name another one. A clip whose line is gone stays: Undo may bring
        the line back. Call it as resume_interrupted_checks, while no export runs. Returns the number of clips deleted.
        Raises OSError, with every clip left, while ends of renders wait that cannot be written, and ProjectFileError for
        a damaged list of exports, after the clips."""
        deleted = self._remove_render_leftovers()
        self.exports.remove_leftovers()
        return deleted

    def _remove_render_leftovers(self):
        with self._chunks_lock:
            if self._rendering:
                return 0
            for name in os.listdir(self.root_dir):
                if name.startswith(("temp_batch_", "temp_chunk_")) and name.endswith(".wav"):
                    _remove_unless_in_use(os.path.join(self.root_dir, name))
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
            if chunks and self._unsaved_ends:
                self._write_lines(chunks)       # until then the file names the clips of before
            uids = {c["uid"] for c in chunks}
            for name in os.listdir(self.voicelines_dir):
                match = _CLIP_NAME.fullmatch(name)
                if match and match[1] in uids:
                    self._dropped_clips.add(f"voicelines/{name}")
            return self._delete_dropped(chunks)

    def _merge_unsaved(self, chunks):
        """Apply _unsaved_ends and _unsaved_checks to `chunks` (just read from chunks.json); caller
        holds _chunks_lock."""
        if not self._unsaved_ends and not self._unsaved_checks:
            return
        by_uid, lines = {c.get("uid"): c for c in chunks}, self._lines_now()
        for end in self._unsaved_ends:
            self._apply_end(by_uid.get(end.row.uid), end, lines)
        self._apply_unsaved_checks(by_uid)

    def _apply_unsaved_checks(self, by_uid):
        """Apply _unsaved_checks to the lines {uid: chunk}; caller holds _chunks_lock."""
        for (uid, _), entry in self._unsaved_checks.items():
            job, ok, heard, error, result, reported, hearings = entry
            chunk = by_uid.get(uid)
            if chunk is None or not self._is_checked_clip(chunk, job):
                continue
            line = f"line #{chunk.get('id', 0) + 1} ({chunk.get('speaker', '')})"
            self._set_check_result(chunk, job, ok, heard, error, result, line, report=not reported, hearings=hearings)
            entry[5] = True

    def save_check_results(self):
        """Write what waits in memory (_unsaved_checks, _unsaved_ends) to chunks.json now:
        call it before the file is copied. An unreadable chunks.json has no lines to write
        them to; they stay in memory in case the file is repaired."""
        with self._chunks_lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            if not self._unsaved_checks and not self._unsaved_ends:
                return
            if not os.path.exists(self.chunks_path):
                # The other clips that were dropped stay: the file may come back, and names them.
                clips = {end.fields["audio_path"] for end in self._unsaved_ends
                         if end.fields and end.fields.get("audio_path")}
                self._dropped_clips |= clips
                self._unsaved_checks.clear()
                self._unsaved_ends.clear()
                self._delete_dropped([], clips)
                return
            try:
                self._write_lines(self._read_chunks())
            except ProjectFileError as e:
                print(f"Clip check results are not saved: {e}")
            except OSError:
                self._save_later()
                raise

    @staticmethod
    def _is_checked_clip(fields, job):
        """True when `fields` (a chunk) still have the take that `job` heard.
        CLAUDE CODE: A re-render of an unchanged line keeps the render_sig, never the clip_version."""
        return (fields.get("audio_path") == job.path
                and fields.get("render_sig") == job.render_sig
                and fields.get("clip_version") == job.take)

    def _set_check_result(self, fields, job, ok, heard, error, result, line, report=True, hearings=1):
        """Give the take of `fields` (_is_checked_clip) what its check found, heard `hearings` times, as the confirmed
        hearings make it. The row's status stays: it is that of the render. An acceptance of the take stays too, and a
        check that was dropped or could not run does not undo one that was heard."""
        check = take_check(fields) or new_check("pending", fields["clip_version"])
        if ok is None and check["state"] in ("passed", "failed", "uncertain", "exempt"):
            return
        if error is not None:
            # A check that cannot run (e.g. the model cannot be downloaded) leaves the clip unverified.
            if report:
                print(f"Clip check could not run for {line}: {error}")
            found = {"state": "unverified", "reason": error, "error": error}
        elif ok is None:
            found = {"state": "unverified", "reason": NOT_CHECKED}
        elif ok:
            found = {"state": "passed", "reason": None, "heard": heard, "language": job.language, "policy": job.policy,
                     "hearings": hearings}
        else:
            found = {"state": result["outcome"], "reason": result["kind"], "at": result["at"], "heard": heard,
                     "language": job.language, "policy": job.policy, "hearings": hearings}
        if isinstance(found.get("heard"), clip_check.WholeClipTranscript):
            found.update(heard=str(found["heard"]), all_heard=True)
        heard_row = {"text": job.text, "status": "done", "clip_version": check["take"],
                     "check": {**new_check(None, check["take"]), "accepted": check.get("accepted"), **found}}
        self._settle_hearings([heard_row])
        fields["check"] = found = heard_row["check"]
        if report and found["state"] in HEARD_WRONG:
            print(f"Clip check: {line} {found['reason']} ({found['state']}); heard '...{heard[-80:]}'")

    def resume_interrupted_checks(self):
        """Queue the checks of the current takes that nobody has heard (_unheard): the queue lives only in memory, and
        a stop, a cancel or checks that were off leave them so. While the settings they need cannot be read, they wait
        (_waiting_checks). Raises ConfigError for a config.json that cannot be used.
        Call at startup, after an open and when the checks are turned on, before anything is rendered. Returns the
        number queued; the clip_check job shows them and its cancel drops them."""
        if not os.path.exists(self.chunks_path):
            return 0
        with self._chunks_lock:
            self._waiting_checks = {c["uid"]: c["clip_version"] for c in self._read_chunks() if self._unheard(c)}
        return self._resume_waiting_checks()

    @staticmethod
    def _unheard(chunk):
        """Whether the queue of a start takes up the check of the line's take: a "done" line with a take
        (clip_version) whose check is "pending", "checking" or "unverified" and not satisfied.
        CLAUDE CODE: Not one whose checker could not run: it would fail again at every start; a check that the user starts takes it."""
        return (chunk.get("status") == "done" and bool(chunk.get("audio_path"))
                and check_state(chunk) in ("pending", "checking", "unverified") and not check_satisfied(chunk)
                and not (take_check(chunk) or {}).get("error"))

    def _resume_waiting_checks(self):
        """resume_interrupted_checks for the clips in _waiting_checks that still wait. With checks off none is queued.
        Call it before _chunks_lock is taken (_LineRoutes.read_references)."""
        config = self._load_config()
        lines, unreadable = None, None
        try:
            lines = _LineRoutes(self._load_voice_config(), config).read_references(self._references_in_use)
        except (ProjectFileError, OSError) as e:
            unreadable = e
        with self._chunks_lock:
            queued = {(job.uid, job.take) for job in self.clip_checker.jobs()}
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
            waiting, self._waiting_checks = self._waiting_checks, {}
            stuck = [c for c in chunks if c["uid"] in waiting and c.get("clip_version") == waiting[c["uid"]]
                     and self._unheard(c) and (c["uid"], c["clip_version"]) not in queued]
            if not stuck or not config["tts"]["check_clips"]:
                return 0
            if lines is None:
                # CLAUDE CODE: Only the voice says whether a clip is current and what its check hears.
                self._waiting_checks = {c["uid"]: c["clip_version"] for c in stuck}
                print(f"{len(stuck)} clip check(s) wait for the voice settings: {unreadable}")
                return 0
            jobs, changed = self._unheard_check_jobs(stuck, lines)
            if changed:
                try:
                    self._write_lines(chunks)
                except OSError:
                    self._waiting_checks = waiting
                    raise
            self._submit_checks(jobs, rank=clip_check.QUEUE_RANK)
        if jobs and (job := self._check_job_running):
            job.log(f"{len(jobs)} clip(s) wait for their check: clips that nobody heard yet")
        return len(jobs)

    def _unheard_check_jobs(self, chunks, lines):
        """(the checks of these lines' takes, which nothing waits for, whether a line was changed), by `lines`
        (_LineRoutes of now, read_references done). Only a clip that is current and intact is heard, by the policy of
        its route, which is the route that made it; the check of a line that this policy does not check is "exempt".
        A line whose voice's reference is in use waits in _waiting_checks; an outdated one is left to refresh_stale.
        Caller holds _chunks_lock."""
        jobs, changed = [], False
        for chunk in chunks:
            if lines.in_use(chunk):
                self._waiting_checks[chunk["uid"]] = chunk["clip_version"]
                continue
            if not lines.is_current(chunk) or not self._is_intact(chunk["audio_path"], chunk.get("clip_bytes")):
                continue
            route, changed = lines.voice(chunk)[1], True
            if not clip_check.needs_check(spoken_text(chunk, route.language), route.check):
                chunk["check"] = new_check("exempt", chunk["clip_version"])
                continue
            chunk["check"] = self._with_state(chunk, "checking")
            jobs.append(self._check_job(chunk, route))
        return jobs, changed

    @staticmethod
    def _with_state(chunk, state, reason=None):
        """The check of the line's take with this state and nothing heard; an acceptance of the take stays."""
        accepted = (take_check(chunk) or {}).get("accepted")
        return {**new_check(state, chunk["clip_version"], reason), "accepted": accepted}

    def reset_interrupted_renders(self):
        """Lines that an earlier run of the app left "generating" get the status of their clips (_release); those
        that cannot be judged now wait for _refresh. Call it as resume_interrupted_checks. Returns the number released."""
        if not os.path.exists(self.chunks_path):
            return 0
        lines = self._lines_now()
        if lines is not None:
            lines.read_references(self._references_in_use)
        with self._chunks_lock:
            chunks, rendering = self._read_chunks(), self._rendering_uids()
            released = [c for c in chunks if self._release(c, lines, rendering)]
            if released:
                self._write_lines(chunks)
        return len(released)

    def reset_after_open(self):
        """Forget what is in memory about the project that was open: call it after
        project_store.open_revision, while nothing renders and no clip is being checked."""
        with self._chunks_lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            self._unsaved_clips.clear()
            self._unsaved_checks.clear()
            self._unsaved_ends.clear()
            self._unsaved_version += 1
            self._dropped_clips.clear()
            self._done_clips = frozenset()
            self._clip_orders.clear()
            self._waiting_checks = {}
        with self._sent_chunk_lists_lock:
            self._sent_chunk_lists.clear()
        # CLAUDE CODE: The opened project has its own config.json.
        self.reset_engine()

    def wait_for_checks(self, batch, cancel_check=None, log=print):
        """Wait for the clip checks of this _Batch and no others; on cancel drop those that have not begun. False when
        cancelled, here or by the cancel of the checks' own job. Once the checks are switched off a render does not wait
        for them any more, and a check that the user started is cancelled.
        CLAUDE CODE: While clips are heard, `log` gets a line every CHECKS_LOG_SECONDS: a job that writes nothing for long
        counts as one that hangs (stage_runner.QUIET_WAIT)."""
        def mine(job):
            return job.batch is batch
        said_at, said = time.monotonic(), len(batch.pending())

        def stop():
            nonlocal said_at, said
            left = len(batch.pending())
            if 0 < left < said and time.monotonic() - said_at >= CHECKS_LOG_SECONDS:
                said_at, said = time.monotonic(), left
                log(CHECKS_GO_ON.format(left))
            return batch.switched_off or bool(cancel_check and cancel_check())
        checks = self._check_job_running
        cancelled_before = checks is None or checks.cancel.is_set()
        ended = self.clip_checker.wait(stop, mine)
        if batch.switched_off:
            return not (batch.asked or cancel_check and cancel_check())
        if ended:
            return cancelled_before or not (checks.cancel.is_set() and batch.pending())
        self._release_unchecked(self.clip_checker.drop_pending(mine))
        return False

    def _why_unheard(self, clips, batch):
        """({uid: why it was not heard}, {uid: LINE_DELETED or NEWER_CLIP}) of those of the `clips` {uid: audio_path}
        that TinyASR did not hear; the second are clips that their lines do not have any more."""
        unheard = batch.unheard()
        clips = {uid: clip for uid, clip in clips.items() if clip in unheard}
        gone = {}
        if clips:
            try:
                with self._chunks_lock:
                    chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
                now = {c["uid"]: c.get("audio_path") for c in chunks}
                gone = {uid: NEWER_CLIP if uid in now else LINE_DELETED for uid, clip in clips.items() if now.get(uid) != clip}
            except (OSError, ProjectFileError) as e:
                print(f"The lines whose clips were not checked cannot be read: {e}")
        return {uid: batch.errors.get(clip, "the check was cancelled") for uid, clip in clips.items() if uid not in gone}, gone

    def accept_clips(self, takes, note):
        """The user's word, with `note`, that the current takes of these lines may go into a final as they are: a take
        whose check failed, is uncertain or nobody heard. `takes` {uid: (take, check state)} names what the user saw of
        each line; a line that has another take or check state now is refused. Returns (the uids accepted now, those
        whose check was satisfied already). Raises LineGone, or AcceptRefused with nothing changed while one of them
        cannot be accepted."""
        with self._chunks_lock:
            if not os.path.exists(self.chunks_path):
                raise LineGone
            chunks = self._read_chunks()
            by_uid = {c["uid"]: c for c in chunks}
            if any(uid not in by_uid for uid in takes):
                raise LineGone
            refused = {uid: why for uid, (take, state) in takes.items()
                       if (why := self._why_not_acceptable(by_uid[uid], take, state))}
            if refused:
                raise AcceptRefused(refused)
            already = [uid for uid in takes if check_satisfied(by_uid[uid])]
            accepted = [uid for uid in takes if uid not in already]
            at = datetime.now().isoformat(timespec="seconds")
            for uid in accepted:
                check = take_check(by_uid[uid]) or new_check("unverified", by_uid[uid]["clip_version"],
                                                              "the clip was never checked")
                by_uid[uid]["check"] = {**check, "accepted": {"take": check["take"], "at": at, "note": note,
                                                              "state": check["state"]}}
            if accepted:
                self._write_lines(chunks)
            return accepted, already

    def take_back_acceptance(self, uid, take):
        """Take back the user's acceptance of the take of the line, and return the check state that the line has then.
        Raises LineGone, or NotAccepted with nothing changed."""
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            chunk = chunks[index]
            if chunk.get("clip_version") != take:
                raise NotAccepted("The line has another recording now.")
            check = take_check(chunk)
            if not check or not check.get("accepted"):
                raise NotAccepted("This recording was not accepted.")
            chunk["check"] = {key: value for key, value in check.items() if key != "accepted"}
            self._write_lines(chunks)
            return check_state(chunk)

    def _why_not_acceptable(self, chunk, take=None, state=None):
        """Why the current take of the line cannot be accepted (accept_clips), None when it can; with `take` and
        `state`, also when the line has another take or check state now than these, which the user saw."""
        status = chunk.get("status")
        if not chunk.get("audio_path"):
            return "it has no clip"
        if take is not None and chunk["clip_version"] != take:
            return "it has another clip now"
        if status == "error":
            return "its last render failed: render it again"
        if status == "generating":
            return "it is being rendered"
        if status != "done":
            return "its clip is out of date"
        if not self._is_intact(chunk["audio_path"], chunk.get("clip_bytes")):
            return "its audio file is missing or was changed"
        if check_state(chunk) in ("pending", "checking"):
            return "its check has not ended yet"
        if state is not None and check_state(chunk) != state:
            return f"its check is {check_state(chunk)} now"
        return None

    def speaker_checks(self):
        """speaker_checks.check_lines flags of the lines, each with the line's
        `uid` and `id`, leaving out lines marked fine (`speaker_ok`); [] for a book with one
        narrator, None when the uploaded book is gone (the checks read its dialogue marks)."""
        return self.prepare_speaker_checks()()

    def prepare_speaker_checks(self):
        """Read the project files speaker_checks needs; returns a function that does the
        rest of it without them."""
        import speaker_checks

        config = self._load_config()
        book_text, guide, aliases = speaker_checks.load_inputs(
            self.root_dir, config["generation"]["character_guide_section_chars"] > 0)
        if not book_text:
            return lambda: None
        narration = read_narration(self.root_dir)
        if narration["mode"] == "single":
            return lambda: []
        chunks = self.load_chunks()
        language = config["language"]

        def check():
            lines = [{"speaker": c.get("speaker", ""), "text": c.get("text", "")} for c in chunks]
            flags = speaker_checks.check_lines(lines, book_text, guide, aliases, language=language,
                                               unnamed=speaker_checks.unnamed_labels(narration))
            return [dict(f, uid=chunks[f["index"]]["uid"], id=f["index"])
                    for f in flags if not chunks[f["index"]].get("speaker_ok")]
        return check

    def text_check(self, force=False):
        """The comparison of the whole book with the lines the app would read (those of chunks.json, else
        the script's); None without lines. {"source_id", "lines_digest", "checked_at", "seconds",
        "discrepancies": those of text_integrity.book_discrepancies, each with "approved" and
        "note", "unresolved": how many are not approved, "fallback_lines": how many
        text_integrity.fallback_lines there are, "fallback_rows": their uids (the entries of the
        script have none)}.

        The comparison is made again when `force`, or when the book, the lines, the language or
        the comparison itself has changed. Raises ProjectFileError for a missing book or a
        project file that cannot be used, and writes nothing then."""
        compared = self._compare_with_book(force)
        return self._text_check_result(*compared) if compared else None

    def lines_of_another_book(self):
        """Whether the lines that text_check compares were made from another book (its "other_book"). It needs no
        text_check.json; False when nobody can tell: without lines or without the book."""
        source = project_book(self.root_dir)
        lines = self._lines_to_read() if source else []
        return bool(lines) and text_integrity.made_from_another_book(self._book_text(source[0]), lines)

    def approve_text_discrepancies(self, ids, note):
        """Approve the discrepancies `ids` of the lines as they are now, with `note`;
        returns the new text_check. Raises KeyError for an id that the check does not have (any
        more) and ValueError for lines made from another book, and stores nothing then."""
        self.load_chunks()
        lines, check = self._compare_with_book() or ([], {"discrepancies": []})
        found = {d["id"]: d for d in check["discrepancies"]}
        for discrepancy in [found[i] for i in ids]:
            if discrepancy.get("other_book"):
                raise ValueError(text_integrity.OTHER_BOOK)
            check["approvals"][discrepancy["id"]] = {
                "rows_digest": self._rows_digest(lines, discrepancy), "note": note,
                "approved_at": datetime.now().isoformat(timespec="microseconds")}
        atomic_json_write(check, self.text_check_path)
        return self._text_check_result(lines, check)

    def save_details(self, changes):
        """Put `changes` into "details" of state.json; returns the saved state."""
        path = os.path.join(self.root_dir, "state.json")
        with self._chunks_lock:     # the script and review processes write state.json under it
            state = read_json_object(path)
            saved = state.get("details") if isinstance(state.get("details"), dict) else {}
            state["details"] = {**saved, **changes}
            atomic_json_write(state, path)
        return state

    def put_back(self, discrepancy_id):
        """Correct the lines by the book where they differ from it in `discrepancy_id` (text_integrity.corrected_rows);
        returns the uids of the corrected lines. Raises KeyError for an id that the check does not have (any more) and
        ValueError when it has to be corrected by hand, and changes nothing then."""
        self.load_chunks()
        lines, check = self._compare_with_book() or ([], {"discrepancies": []})
        if discrepancy_id not in {d["id"] for d in check["discrepancies"]}:
            raise KeyError(discrepancy_id)
        corrected = text_integrity.corrected_rows(self._book_text(project_book(self.root_dir)[0]), lines,
                                                  self._load_config()["language"], discrepancy_id)
        if corrected is None:
            raise ValueError("This one has to be corrected by hand: edit the line.")
        for row, text in corrected.items():
            self.update_chunk(lines[row]["uid"], {"text": text})
        return [lines[row]["uid"] for row in corrected]

    def _compare_with_book(self, force=False):
        """(lines, content of text_check.json) for text_check; None without lines. The file keeps
        the last comparison and the approvals: {discrepancy id: {"rows_digest", "note",
        "approved_at"}}.
        CLAUDE CODE: An approval stays in the file while the book does, also when it does not
        apply (_text_check_result), so that undoing an edit brings it back."""
        started = time.perf_counter()
        lines = self._lines_to_read()
        if not lines:
            return None
        state_path = os.path.join(self.root_dir, "state.json")
        book_path = read_json_object(state_path).get("input_file_path")
        if not isinstance(book_path, str) or not os.path.isfile(book_path):
            raise MissingBookError(state_path)
        basis = {"format": text_integrity.FORMAT, "check_version": script_check.CHECK_VERSION,
                 "language": self._load_config()["language"],
                 "source_id": source_id(book_path), "lines_digest": text_integrity.lines_digest(lines)}
        check = read_json_object(self.text_check_path)
        if force or any(check.get(key) != value for key, value in basis.items()):
            found = text_integrity.book_discrepancies(self._book_text(book_path), lines, basis["language"])
            approvals = check.get("approvals", {}) if check.get("source_id") == basis["source_id"] else {}
            check = {**basis, "checked_at": datetime.now().isoformat(timespec="microseconds"),
                     "seconds": round(time.perf_counter() - started, 3), "discrepancies": found,
                     "approvals": approvals}
            atomic_json_write(check, self.text_check_path)
        return lines, check

    @staticmethod
    def _book_text(path):
        try:
            return read_book(path)
        except ValueError as e:
            raise ProjectFileError(path, str(e)) from e

    @staticmethod
    def _rows_digest(lines, discrepancy):
        """The lines_digest of the rows an approval of `discrepancy` is about: those it names. Moved
        words are approved at the place where they stand, so the rows beside theirs belong to it."""
        rows = set(discrepancy["rows"])
        if discrepancy["kind"] == "moved":
            rows.update(n for row in discrepancy["rows"] for n in (row - 1, row + 1) if 0 <= n < len(lines))
        return text_integrity.lines_digest([lines[row] for row in sorted(rows)])

    def _text_check_result(self, lines, check):
        """text_check of what _compare_with_book returned. An approval applies only while its
        discrepancy is there and its rows (_rows_digest) are those that were approved."""
        discrepancies = []
        for d in check["discrepancies"]:
            approval = check["approvals"].get(d["id"])
            approved = approval is not None and approval["rows_digest"] == self._rows_digest(lines, d)
            discrepancies.append({**d, "approved": approved, "note": approval["note"] if approved else "",
                                  "can_put_back": text_integrity.can_put_back(d)})
        lost = text_integrity.fallback_lines(lines)
        return {**{key: check[key] for key in ("source_id", "lines_digest", "checked_at", "seconds")},
                "discrepancies": discrepancies, "unresolved": sum(not d["approved"] for d in discrepancies),
                "fallback_lines": len(lost), "fallback_rows": [line["uid"] for line in lost if line.get("uid")]}

    def fallback_rows(self):
        """The "fallback_rows" of text_check for the rows of chunks.json, without the comparison."""
        return [line["uid"] for line in text_integrity.fallback_lines(self.load_chunks())]

    def _lines_to_read(self):
        """The rows of chunks.json, or the entries of annotated_script.json while there are none."""
        with self._chunks_lock:
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
        if chunks:
            return chunks
        return read_json_list(self.script_path) if os.path.exists(self.script_path) else []

    def set_speaker_ok(self, uid, ok):
        """Mark a line's speaker as checked and fine (or clear the mark); update_chunk clears
        it when the speaker or text changes. Returns the line. Raises LineGone."""
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            chunk = chunks[index]
            if ok:
                chunk["speaker_ok"] = True
            else:
                chunk.pop("speaker_ok", None)
            self._write_lines(chunks)
            return chunk

    def relabel_speaker(self, old, new, uids=None):
        """Give every line labelled `old`, or those of them in `uids`, the label `new`; returns how many changed.
        Raises LineGone when one of `uids` is gone.
        Lines whose render failed become pending; done lines stay done until refresh_stale finds their
        clip's voice changed (another label of the same voice keeps the clip). The one narrator
        of a book is still known under the new label (utils.read_narration)."""
        old, new = old.strip(), new.strip()
        if not new or new == old:
            raise ValueError("The new label must differ from the old one and not be empty")
        with self._chunks_lock:
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
            named = None if uids is None else set(uids)
            if named is not None and named - {c["uid"] for c in chunks}:
                raise LineGone
            narration = read_narration(self.root_dir)
            changed = [c for c in chunks if c["speaker"] == old and (named is None or c["uid"] in named)]
            for chunk in changed:
                chunk["speaker"] = new
                chunk.pop("speaker_ok", None)
                if chunk.get("status") == "error":
                    chunk["status"] = "pending"
                    chunk.pop("error", None)
            if changed:
                self._write_lines(chunks)
                if (narration["mode"] == "single" or narration.get("unreviewed")) \
                        and old == narration.get("relabelled", narration["narrator"]):
                    save_narration(self.root_dir, **{**narration, "relabelled": new})
            return len(changed)

    def clip_review(self, uid):
        """The clip check result of a line with its words compared to what was heard.
        Returns (review, error message). Raises LineGone."""
        index, chunk = self.line(uid)
        check = take_check(chunk) or {}
        if check.get("heard") is None:
            return None, "This line has no clip check result"
        # CLAUDE CODE: Compared as its check compared it, whatever the line's voice is now: the whole clip or its last
        # seconds, in the language it was heard in, with the hearings confirmed for the book.
        # A line without an identifier needs none, so a damaged file does not stop its review.
        text = spoken_text(chunk, check["language"])
        confirmed = self.confirmed_hearings() if clip_check.find_identifiers(text) else {}
        line, heard = clip_check.compare_words(text, check["heard"], check["language"],
                                               whole=check["policy"] == "whole_line", confirmed=confirmed,
                                               all_heard=check.get("all_heard", False))
        found = None if self._why_not_acceptable(chunk) else clip_check.hearing_to_confirm(text, check, confirmed)
        confirmable = found and {"identifier": found[0], "heard": found[1]}
        return {"id": index, "speaker": chunk.get("speaker"), "status": chunk.get("status"),
                "audio_path": chunk.get("audio_path"), "clip_version": chunk.get("clip_version"),
                "state": check["state"], "reason": check.get("reason"), "accepted": bool(check.get("accepted")),
                "can_accept": check_blocks(chunk, self.checks_on()) and self._why_not_acceptable(chunk) is None,
                "confirmable": confirmable, "confirmed": check.get("confirmed", []),
                "line": line, "heard": heard}, None

    # --- Hearings of identifiers confirmed for the book (M09) ----------------------------------------------------

    def confirmed_hearings(self):
        """{identifier as a line writes it: [heard form, ...]} of the hearings confirmed for the book
        (recognition_variants.json); {} without the file. Raises ProjectFileError for one that cannot be used."""
        confirmed = read_json_object(self.confirmed_path)
        if not all(isinstance(forms, list) and all(isinstance(form, str) for form in forms)
                   for forms in confirmed.values()):
            raise ProjectFileError(self.confirmed_path, "not {identifier: [heard form, ...]}")
        return confirmed

    def _readable_hearings(self):
        """confirmed_hearings, None while the file cannot be used."""
        try:
            return self.confirmed_hearings()
        except (ProjectFileError, OSError):
            return None

    def _settle_hearings(self, chunks):
        """Give the checks of the "done" lines the verdict that the hearings confirmed now give them
        (clip_check.settled_check); while the file cannot be read they keep theirs. Caller holds _chunks_lock.
        CLAUDE CODE: The one rule for every line that is read or written, whenever a hearing was confirmed or taken back:
        a line that is "done" again (an edit undone, a render cancelled, a deleted line restored) needs nothing else."""
        confirmed = None
        for chunk in chunks:
            check = take_check(chunk)
            if not check or chunk.get("status") != "done" or not (
                    check.get("confirmed") or (check["state"], check.get("reason")) == ("uncertain", "identifier")):
                continue
            if confirmed is None and (confirmed := self._readable_hearings()) is None:
                return
            chunk["check"] = clip_check.settled_check(spoken_text(chunk, check.get("language")), check, confirmed)

    def forget_confirmed_hearings(self):
        """Another book: none of its identifiers has a confirmed hearing. Call it only after the backup."""
        with self._chunks_lock.in_process(), contextlib.suppress(FileNotFoundError):
            os.remove(self.confirmed_path)

    def confirm_hearing(self, uid, take, identifier, heard):
        """Confirm for the book that `heard` says the `identifier`: what the review of the line's `take` offered
        (clip_review: "confirmable"). Only the file changes; the checks of the lines follow from it (_settle_hearings,
        no render). Returns the uids that pass now and did not. Raises LineGone, HearingRefused, with nothing changed,
        or ProjectFileError for a recognition_variants.json that cannot be used."""
        def confirm(chunk, confirmed):
            check = take_check(chunk)
            text = spoken_text(chunk, check.get("language"))
            if clip_check.hearing_to_confirm(text, check, confirmed) != (identifier, heard):
                raise HearingRefused("its check heard something else")
            confirmed.setdefault(identifier, []).append(heard)
        return self._change_hearings(uid, take, confirm, passed=True)

    def take_back_hearing(self, uid, take, identifier, heard):
        """Take back the confirmed hearing [`identifier`, `heard`], one of those on which the check of the line's `take`
        rests (clip_review: "confirmed"), as confirm_hearing. Returns the uids that passed and do not pass now."""
        def take_back(chunk, confirmed):
            if [identifier, heard] not in take_check(chunk).get("confirmed", []):
                raise HearingRefused("its check does not count this hearing")
            confirmed[identifier].remove(heard)
            if not confirmed[identifier]:
                del confirmed[identifier]
        return self._change_hearings(uid, take, take_back, passed=False)

    def _change_hearings(self, uid, take, change, passed):
        """Write the confirmed hearings after change(the line, they), which raises HearingRefused for a line that does
        not show what the user saw. Returns the uids whose checks begin to pass by it, or cease to (`passed`)."""
        self.refresh_stale()
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            chunk = chunks[index]
            if why := self._why_not_acceptable(chunk, take) or (None if take_check(chunk) else "nobody heard its clip"):
                raise HearingRefused(why)
            confirmed = self.confirmed_hearings()
            change(chunk, confirmed)
            atomic_json_write(confirmed, self.confirmed_path)
            before = {c["uid"] for c in chunks if check_state(c) == "passed"}
            self._settle_hearings(chunks)
            after = {c["uid"] for c in chunks if check_state(c) == "passed"}
            changed = after - before if passed else before - after
            return [c["uid"] for c in chunks if c["uid"] in changed]

    def check_existing_clips(self, uids=None, cancel_check=None, log=print, again=False):
        """Check up-to-date clips that nobody has heard (all, or those of the lines `uids`): "pending", "checking" and
        "unverified" takes, whatever made them so. With `again` also those whose check has ended, except the clips that
        the user accepted and those that need no check.

        Lines whose clip fails the check have a failed check; "Record the rest" re-renders
        them. Returns {"checked": how many clips were heard, "failed" and "uncertain": {uid: reason} of them that failed
        and that the check cannot tell (one that passes by a confirmed hearing is in neither), "unchecked": {uid: why it
        was not heard}, "invalidated": {uid: why} of the lines that lost their clip before it was heard, "stopped": whether
        cancel_check() left clips unchecked, "waiting": how many of these clips wait in the queue already and are not
        heard by this check}.
        """
        config = self._load_config()
        lines = _LineRoutes(self._load_voice_config(), config)
        if not self.refresh_stale():
            return {"checked": 0, "failed": {}, "uncertain": {}, "unchecked": {}, "invalidated": {}, "stopped": False,
                    "waiting": 0}
        wanted = None if uids is None else set(uids)
        jobs, batch, queued = [], _Batch(asked=True), 0
        with self._chunks_lock:
            # CLAUDE CODE: Taken before the lines: a check that ends in between has its result on its line.
            waiting = {(job.uid, job.take) for job in self.clip_checker.jobs()}
            chunks = self._read_chunks()
            changed = False
            for chunk in chunks:
                if ((wanted is not None and chunk["uid"] not in wanted)
                        or chunk.get("status") != "done"
                        or not self._is_intact(chunk.get("audio_path"), chunk.get("clip_bytes"))):
                    continue
                check = take_check(chunk) or {}
                heard_before = (again and check.get("state") in ("passed", "failed", "uncertain")
                                and (check.get("accepted") or {}).get("take") != check["take"])
                if check_state(chunk) not in ("pending", "checking", "unverified") and not heard_before:
                    continue
                if (chunk["uid"], chunk["clip_version"]) in waiting:
                    queued += 1
                    continue
                try:
                    route = lines.voice(chunk)[1]
                except routing.RouteError:
                    continue   # its voice changed since refresh_stale
                changed = True
                if not clip_check.needs_check(spoken_text(chunk, route.language), route.check):
                    chunk["check"] = new_check("exempt", chunk["clip_version"])
                    continue
                jobs.append(self._check_job(chunk, route))
                # CLAUDE CODE: What was heard before counts until the new hearing has ended: a stop must not lose it.
                if not heard_before:
                    chunk["check"] = self._with_state(chunk, "checking")
            if changed:
                self._write_lines(chunks)
            self._submit_checks(jobs, batch)
        print(f"Checking {len(jobs)} clip(s) with speech recognition..."
              + (f" {queued} more wait in the queue already." if queued else ""))
        stopped = not self.wait_for_checks(batch, cancel_check, log)
        clips = {job.uid: job.path for job in jobs}
        unchecked, gone = self._why_unheard(clips, batch)
        passed = set()
        with contextlib.suppress(OSError, ProjectFileError):    # the verdicts of the checks count then
            passed = {c.get("audio_path") for c in self.load_chunks() if check_satisfied(c)}
        found = {"failed": {}, "uncertain": {}}
        for uid, clip in clips.items():
            if clip in batch.failed and clip not in passed:
                found[batch.failed[clip]["outcome"]][uid] = batch.failed[clip]["kind"]
        return {"checked": len(clips) - len(unchecked) - len(gone), **found, "unchecked": unchecked,
                "invalidated": gone, "stopped": stopped, "waiting": queued}

    def voices_revision(self):
        """voice_assets.voices_revision of the saved voices."""
        return voice_assets.voices_revision(self._load_voice_config())

    def _load_voice_config(self):
        """The voice settings; {} when there are none. Raises ProjectFileError for a damaged file."""
        return read_voices(self.voice_config_path)

    def _read_chunks(self):
        chunks = read_lines(self.chunks_path)
        # CLAUDE CODE: "uid" is a chunk's permanent identity (audio file names,
        # render results); "id" is only its current row position. Chunks that
        # arrive without a unique uid (restored or older files) get one here.
        seen = set()
        changed = False
        for chunk in chunks:
            chunk["speaker"] = get_speaker(chunk)
            if not chunk.get("uid") or chunk["uid"] in seen:
                chunk["uid"] = _new_uid()
                changed = True
            seen.add(chunk["uid"])
        if changed:
            atomic_json_write(chunks, self.chunks_path)
        self._merge_unsaved(chunks)
        self._settle_checks(chunks)
        self._settle_hearings(chunks)
        return chunks

    def _settle_checks(self, chunks):
        """A check is "pending" or "checking" only while a job of the ClipChecker hears its take or it waits in
        _waiting_checks: any other, left by a stop, an edit that was undone after one, a line brought back by Undo or a
        request, is unverified (NOT_CHECKED). Caller holds _chunks_lock.
        CLAUDE CODE: The one place that guarantees it, for every reader; whoever sets "checking" submits its job in the
        same hold of the lock (_submit_checks), and a job leaves the queue only after its result is in memory."""
        live = None
        for chunk in chunks:
            check = take_check(chunk)
            if not check or check["state"] not in ("pending", "checking"):
                continue
            if live is None:
                live = {(job.uid, job.take) for job in self.clip_checker.jobs()} | set(self._waiting_checks.items())
            if (chunk["uid"], check["take"]) not in live:
                chunk["check"] = {**check, "state": "unverified", "reason": NOT_CHECKED, "heard": None}

    def load_chunks(self):
        """The lines of chunks.json, built from annotated_script.json when there is none yet;
        [] without either. Raises ProjectFileError for a file that cannot be used."""
        with self._chunks_lock:
            return self._read_chunks() if os.path.exists(self.chunks_path) else self._build_chunks()

    def _build_chunks(self):
        """The lines made from annotated_script.json; [] without it. Caller holds _chunks_lock."""
        if not os.path.exists(self.script_path):
            return []
        chunks = self._numbered(self._new_rows(read_json_list(self.script_path), self._load_config()))
        atomic_json_write(chunks, self.chunks_path)
        return chunks

    def _find_line(self, uid):
        """(the lines of chunks.json, the position of the line `uid` in them); raises LineGone without it. Call it
        with _chunks_lock held and write what it changes before the lock is released."""
        chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
        for index, chunk in enumerate(chunks):
            if chunk["uid"] == uid:
                return chunks, index
        raise LineGone

    def line(self, uid):
        """(position, line) of the line `uid`, to read. Raises LineGone."""
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
        return index, chunks[index]

    def _new_rows(self, entries, config):
        """The script's `entries` as new lines, whose "id" _numbered gives them."""
        rows = _grouped(entries, self._load_voice_config(), config)
        for row in rows:
            row["uid"] = _new_uid()
            row["status"] = "pending" # pending, generating, done, error
            row["audio_path"] = None
        return rows

    @staticmethod
    def _numbered(chunks):
        """The lines with their positions as "id"."""
        for i, chunk in enumerate(chunks):
            chunk["id"] = i
        return chunks

    def put_retried_parts(self):
        """Put the answers that a retry of the failed parts of the script left in its checkpoint (failed_parts)
        into the lines and the script. The lines of a part get new uids, all others stay as they are.
        Returns {"replaced", "new": how many lines (entries without lines) went and came, "left": the
        failed_parts.place of each part that was edited since the retry read it, which stays}, or None when
        nothing waits. Raises ProjectFileError or OSError with everything left waiting.

        CLAUDE CODE: The order of the writes (the lines, the script, the checkpoint) lets the next call finish
        what a stop between them left, so call this at startup and after an open too. A script that is no longer
        the one the retry read has the answers already, or was replaced. Lines that are all gone from the file
        were replaced, and the script is what is missing."""
        checkpoint_path = os.path.join(self.root_dir, failed_parts.CHECKPOINT)
        checkpoint = failed_parts.finished_checkpoint(checkpoint_path)
        if not checkpoint or "retried" not in checkpoint:
            return None
        report = {"replaced": 0, "new": 0, "left": []}
        with self._chunks_lock:
            script = read_json_list(self.script_path) if os.path.exists(self.script_path) else []
            rows = self._read_chunks() if os.path.exists(self.chunks_path) else []
            if failed_parts.digest(script) == checkpoint["script"]:
                results = checkpoint["retried"]
                if rows:
                    if any(r["rows"] is None for r in results):
                        results = checkpoint["retried"] = failed_parts.with_rows(results, script, rows)
                        atomic_json_write(checkpoint, checkpoint_path)
                    rows, results = self._put_into_rows(rows, results, report)
                else:
                    report["replaced"] = sum(len(failed_parts.cut(script[slice(*r["entries"])], *r["chars"]))
                                             for r in results)
                    report["new"] = sum(len(r["lines"]) for r in results)
                script = failed_parts.put_into_script(script, results)
                atomic_json_write(script, self.script_path)
            if any(line.get("fallback") for line in rows or script):
                atomic_json_write({k: v for k, v in checkpoint.items() if k not in ("script", "retried")},
                                  checkpoint_path)
            else:
                os.remove(checkpoint_path)
        return report

    def _put_into_rows(self, rows, results, report):
        """Write the lines with those of `results` in place of their parts, for put_retried_parts, and count in its
        `report`. Returns (the lines, the results that the script gets too). Caller holds _chunks_lock."""
        config, position = self._load_config(), {row["uid"]: k for k, row in enumerate(rows)}
        put, places = [], []
        for r in results:
            old = r["rows"]
            found = [position[uid] for uid, *_ in old or [] if uid in position]
            if old is None:
                report["left"].append(failed_parts.quoted(r["lines"]))
            elif not found:
                put.append(r)       # an earlier call replaced them
            elif [failed_parts.row_state(row) for row in rows[found[0]:found[0] + len(old)]] == old:
                put.append(r)
                places.append((found[0], found[0] + len(old), self._new_rows(r["lines"], config)))
            else:
                report["left"].append(failed_parts.place(rows, found[0], found[-1] + 1))
        for first, end, new in sorted(places, key=lambda p: p[0], reverse=True):
            if rows[end - 1].get("scene_break_after"):
                new[-1]["scene_break_after"] = True
            report["replaced"] += end - first
            report["new"] += len(new)
            rows[first:end] = new
        if places:
            self._write_lines(self._numbered(rows))
        return rows, put

    def insert_chunk(self, after_uid):
        """Insert an empty line after the line `after_uid`. Returns the new list. Raises LineGone."""
        with self._chunks_lock:
            chunks, after_index = self._find_line(after_uid)

            # Copy speaker (and the mark that it is unsure) from the row we're splitting from
            source = chunks[after_index]
            new_chunk = {
                "uid": _new_uid(),
                "id": after_index + 1,
                "speaker": source.get("speaker", "NARRATOR"),
                "text": "",
                "instruct": "",
                "status": "pending",
                "audio_path": None
            }
            if source.get("fallback"):
                new_chunk["fallback"] = True
            chunks.insert(after_index + 1, new_chunk)

            # Re-number all IDs
            for i, chunk in enumerate(chunks):
                chunk["id"] = i

            self._write_lines(chunks)
            return chunks

    def delete_chunk(self, uid):
        """Delete the line `uid`. Returns (it, the uid of the line before it or None, the new list), or None for the
        only line, which stays. The first two are what restore_chunk needs. Raises LineGone."""
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            if len(chunks) <= 1:
                return None

            deleted = chunks.pop(index)
            after_uid = chunks[index - 1]["uid"] if index else None

            # Re-number all IDs
            for i, chunk in enumerate(chunks):
                chunk["id"] = i

            self._write_lines(chunks)
            return deleted, after_uid, chunks

    def restore_chunk(self, after_uid, chunk_data, before_uid=None):
        """Put a deleted line back after the line `after_uid`, or with None before `before_uid`, which was the second
        line then. Returns the new list. Raises LineGone when that line is gone.

        CLAUDE CODE: The render or clip check that a line waits for may have ended while the
        line was deleted: it comes back with the status of its clip (_release), and a check that nobody hears any more
        is queued again when its clip is current (_unheard_check_jobs), unless that take is in the queue already. Raises
        ProjectFileError, with nothing changed, while config.json cannot be used for such a check."""
        cut_off = check_state(chunk_data) in ("pending", "checking")
        config, lines = self._load_config() if cut_off else None, None
        if (chunk_data.get("status") == "generating" or cut_off) and (lines := self._lines_now()) is not None:
            lines.read_references(self._references_in_use)
        with self._chunks_lock:
            chunks, place = self._find_line(before_uid if after_uid is None else after_uid)
            place += after_uid is not None

            chunk_data = {**chunk_data, "speaker": get_speaker(chunk_data)}
            if not chunk_data.get("uid") or any(c["uid"] == chunk_data["uid"] for c in chunks):
                chunk_data["uid"] = _new_uid()
            if chunk_data.get("status") == "generating":
                self._release(chunk_data, lines, self._rendering_uids())
            self._apply_unsaved_checks({chunk_data["uid"]: chunk_data})    # heard while the line was deleted
            requeue = cut_off and config["tts"]["check_clips"] and self._unheard(chunk_data)
            if requeue and lines is None:       # the voice settings cannot be read: it waits for them
                self._waiting_checks[chunk_data["uid"]] = chunk_data["clip_version"]
            self._settle_checks([chunk_data])
            queued = {(job.uid, job.take) for job in self.clip_checker.jobs()}
            jobs = (self._unheard_check_jobs([chunk_data], lines)[0]
                    if requeue and lines is not None and self._unheard(chunk_data)
                    and (chunk_data["uid"], chunk_data["clip_version"]) not in queued else [])
            chunks.insert(place, chunk_data)

            # Re-number all IDs
            for i, chunk in enumerate(chunks):
                chunk["id"] = i

            self._write_lines(chunks)
            self._submit_checks(jobs)
        return chunks

    def spoken_notes(self, chunks):
        """{uid: what is said for it} of the lines of `chunks` that are spoken otherwise than written (spoken_text)
        by the voices and settings of now; a line that nothing renders has none, and none has one while these cannot
        be read."""
        numerals, notes = [chunk for chunk in chunks if chunk.get("chapter_numeral")], {}
        if not numerals:
            return notes
        try:
            lines = _LineRoutes(self._load_voice_config(), self._load_config())
        except (ProjectFileError, OSError):    # an edit is saved by now and must not fail for this
            return notes
        for chunk in numerals:
            with contextlib.suppress(routing.RouteError):
                said = spoken_text(chunk, lines.voice(chunk)[1].language)
                if said != chunk.get("text", ""):
                    notes[chunk["uid"]] = said
        return notes

    def update_chunk(self, uid, data):
        """Change these fields of the line `uid`. Returns the line. Raises LineGone."""
        if any(key in data for key in ("text", "instruct", "speaker")):
            with contextlib.suppress(ProjectFileError, OSError):    # _status_after_edit reports it
                _LineRoutes(self._load_voice_config(), self._load_config()).read_references(self._references_in_use)
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            chunk = chunks[index]
            if "speaker" in data:
                data = {**data, "speaker": get_speaker(data)}
            content_changed = any(key in data and data[key] != chunk.get(key)
                                  for key in ("text", "instruct", "speaker"))
            # CLAUDE CODE: The user kept the speaker for this speaker and text.
            if any(key in data and data[key] != chunk.get(key) for key in ("speaker", "text")):
                chunk.pop("speaker_ok", None)
            # Update fields
            if "text" in data: chunk["text"] = data["text"]
            if "instruct" in data: chunk["instruct"] = data["instruct"]
            if "speaker" in data: chunk["speaker"] = data["speaker"]

            # pause_after: set or clear (None removes the key)
            if "pause_after" in data:
                if data["pause_after"] is not None:
                    chunk["pause_after"] = max(0, int(data["pause_after"]))
                else:
                    chunk.pop("pause_after", None)

            if content_changed:
                chunk.pop("error", None)
                chunk["status"] = self._status_after_edit(chunk)

            self._write_lines(chunks)
            return chunk

    # --- Render provenance ---------------------------------------------------

    def route_errors(self, speakers=None, config=None):
        """{speaker: reason} of those of `speakers` (default: of all lines) that nothing renders, for
        `config` (default: the settings)."""
        return {speaker: route.reason for speaker, route in self.routes(speakers, config).items()
                if isinstance(route, routing.RouteError)}

    def direction_errors(self, uids):
        """{uid: (row number, speaker, reason)} of those of the lines `uids` whose direction leaves no room for their text
        in one pass of the engine (render_request.segments_for). Lines without a route are not among them."""
        lines, asked, found = _LineRoutes(self._load_voice_config(), self._load_config()), set(uids), {}
        for n, chunk in enumerate(self.load_chunks(), 1):
            if chunk["uid"] not in asked:
                continue
            try:
                lines.requests(chunk)
            except DirectionTooLong as e:
                found[chunk["uid"]] = n, e.speaker, e.reason
            except routing.RouteError:
                pass
        return found

    def routes(self, speakers=None, config=None):
        """{speaker: its routing.Route or the RouteError}, for the arguments of route_errors. Lines with
        a word but no speaker are those of routing.NO_SPEAKER."""
        if speakers is None:
            speakers = {line["speaker"] for line in load_speaker_lines(self.root_dir)
                        if line["speaker"] or script_check.has_word(line["text"])}
        voice_config = self._load_voice_config()
        config = config or self._load_config()
        found = {}
        for speaker in sorted(speakers):
            try:
                found[speaker] = routing.resolve(speaker, voice_config, config)
            except routing.RouteError as e:
                found[e.speaker] = e
        return found

    def routes_lost(self, new_config):
        """What saving `new_config` (all settings) does to the routes of the speakers:
        {"route_errors": those without one then, "loses_route": the names of those that have one now}."""
        try:
            config = self._load_config()
        except config_store.ConfigError as e:
            if e.usable is None:
                raise
            config = e.usable.model_dump()
        now, after = self.route_errors(config=config), self.route_errors(config=new_config)
        return {"route_errors": after, "loses_route": [speaker for speaker in after if speaker not in now]}

    def _status_after_edit(self, chunk):
        """CLAUDE CODE: Status of a line whose text, instruct or speaker was just edited: "pending", unless its
        clip was rendered from exactly this content (the edit was undone). The old audio stays until the line is
        re-rendered."""
        if not chunk.get("audio_path") or not chunk.get("render_sig"):
            return "pending"
        return self._clip_status(chunk, _LineRoutes(self._load_voice_config(), self._load_config()))

    def _is_intact(self, clip, size):
        """True for the clip of a line (its audio_path and clip_bytes) that is still the file that was rendered.
        One that cannot be asked for now counts as intact: nothing says that it is lost."""
        try:
            return bool(clip) and os.stat(os.path.join(self.root_dir, clip)).st_size == size
        except (FileNotFoundError, NotADirectoryError, ValueError):
            return False
        except OSError:
            return True

    @staticmethod
    def _clips_of_done(chunks):
        return frozenset((c.get("audio_path"), c.get("clip_bytes")) for c in chunks if c.get("status") == "done")

    def _damaged_clips(self, clips):
        """Those of `clips` ((audio_path, clip_bytes) of lines) that are not _is_intact.
        CLAUDE CODE: One listing of the folder, for a book has thousands of clips and the page asks every few
        seconds. NTFS may list an old size of a file that has more names (saved projects link the clips), so the
        file itself is asked before its clip counts as damaged. A change that such an old size hides is found by
        an export, which asks every file (_refresh)."""
        if not clips:
            return set()
        try:
            with os.scandir(self.voicelines_dir) as entries:
                listed = {(f"voicelines/{entry.name}", entry.stat().st_size) for entry in entries}
        except OSError:
            listed = set()
        return {clip for clip in clips - listed if not self._is_intact(*clip)}

    def _clip_status(self, chunk, lines):
        """The status that the clip of a line gives it: "pending" without one that is known to be current
        (_LineRoutes) and _is_intact, else "done" (with the check of its take, whatever that found)."""
        if not self._is_intact(chunk.get("audio_path"), chunk.get("clip_bytes")) \
                or not lines.is_current(chunk, while_in_use=False):
            return "pending"
        return "done"

    def refresh_stale(self):
        """Mark done chunks whose clip no longer matches their current text,
        voice or route, or is missing or damaged, as pending (the old audio stays until
        re-rendered), and give lines left "generating" the status of their clips (_release).
        Lines whose voice has a reference that cannot be read now keep their status. Returns the
        chunk list."""
        return self._refresh()[0]

    def _refresh(self, every_clip=False):
        """refresh_stale: (the lines, the (audio_path, clip_bytes) that were found damaged, the _LineRoutes that
        judged them; None for lines without chunks.json, which have no clips).
        With `every_clip` each file is asked for its size, which the folder may list wrong (_damaged_clips)."""
        if not os.path.exists(self.chunks_path):
            self._references_in_use = frozenset()
            return self.load_chunks(), set(), None
        lines = _LineRoutes(self._load_voice_config(), self._load_config()).read_references(self._references_in_use)
        self._references_in_use = frozenset(lines.references_in_use())
        if self._waiting_checks:
            self._resume_waiting_checks()   # both files can be read again
        with self._chunks_lock:
            # CLAUDE CODE: A script or review process may have removed the file since.
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else None
            if chunks is None:
                return self._build_chunks(), set(), None
            rendering = self._rendering_uids()
            released = [c for c in chunks if c.get("status") == "generating" and self._release(c, lines, rendering)]
            done = self._clips_of_done(chunks)
            damaged = {clip for clip in done if not self._is_intact(*clip)} if every_clip else self._damaged_clips(done)
            stale = [c for c in chunks if c.get("status") == "done"
                     and ((c.get("audio_path"), c.get("clip_bytes")) in damaged or not lines.is_current(c))]
            for chunk in stale:
                chunk["status"] = "pending"
            if stale or released:
                self._write_lines(chunks)
            else:
                self._done_clips = done
            return chunks, damaged, lines

    def stages(self):
        """What is left of the work on the lines, for GET /api/project/status:
        "script_language", "review" (script_stages.review_state) and "edited": whether the lines have edits that a new
        review of the script would drop; "other_book": whether the script was made from another book than the current
        one (False when nobody knows); "to_render": the uids of the lines that "Record the rest" renders, None while the script is not divided into lines yet (GET /api/chunks does that);
        "clips": how many lines have one; "unheard": how many clips wait for a check, 0 while the checks are off. Reads
        the project, never writes it. Raises ProjectFileError or OSError."""
        script = read_json_list(self.script_path) if os.path.exists(self.script_path) else []
        voice_config, config = self._load_voice_config(), self._load_config()
        lines = _LineRoutes(voice_config, config).read_references(self._references_in_use)
        with self._chunks_lock:
            rows = read_lines(self.chunks_path) if os.path.exists(self.chunks_path) else []
            self._merge_unsaved(rows)
        done = [c for c in rows if c.get("status") == "done"]
        damaged = self._damaged_clips({(c.get("audio_path"), c.get("clip_bytes")) for c in done})
        done = [c for c in done if (c.get("audio_path"), c.get("clip_bytes")) not in damaged and lines.is_current(c)]
        checks_on = config["tts"]["check_clips"]
        finished = {id(c) for c in done if not check_failed(c, checks_on)}
        divided = all(c.get("uid") for c in rows) and (rows or not script)
        language, made_from = script_stages.script_source(self.root_dir)
        book = project_book(self.root_dir)
        return {
            "script_language": language,
            "review": script_stages.review_state(self.root_dir, script),
            "edited": bool(rows) and script_stages.edited(rows, _grouped(script, voice_config, config)),
            "other_book": bool((rows or script) and book and made_from and made_from != book[1]),
            "to_render": [c["uid"] for c in rows if script_check.has_word(c.get("text", ""))
                          and c.get("status") != "generating" and id(c) not in finished] if divided else None,
            "clips": sum(bool(c.get("audio_path")) for c in rows),
            "unheard": sum(check_blocks(c, checks_on) and check_state(c) in ("pending", "checking", "unverified")
                           for c in done)}

    def lines_made_stale(self, new_config):
        """What saving `new_config` (all settings) would do to the rendered lines: how many
        lines have a clip that is current now, and how many of those clips it makes stale.
        Reads the project, never writes it.
        CLAUDE CODE: With an invalid config.json nothing tells which clips are current, and no
        refresh_stale could run since it was valid: every rendered line counts as current."""
        counts = {"rendered_lines": 0, "stale_lines": 0}
        if not os.path.exists(self.chunks_path):
            return counts
        voice_config = self._load_voice_config()
        after = _LineRoutes(voice_config, new_config).read_references(self._references_in_use)
        try:
            now = _LineRoutes(voice_config, self._load_config())
        except config_store.ConfigError as e:
            if e.usable is None:
                raise
            now = None
        with self._chunks_lock:
            # CLAUDE CODE: Not _read_chunks, which writes the uids it adds.
            chunks = read_lines(self.chunks_path)
            self._merge_unsaved(chunks)
        rendered = {n: (c["audio_path"], c.get("clip_bytes")) for n, c in enumerate(chunks)
                    if c.get("status") in ("done", "error") and c.get("audio_path")}
        damaged = self._damaged_clips(set(rendered.values()))
        for n, clip in rendered.items():
            chunk = chunks[n]
            if (clip not in damaged
                    and (now is None or now.is_current(chunk))):
                counts["rendered_lines"] += 1
                if not after.is_current(chunk):
                    counts["stale_lines"] += 1
        return counts

    def chunks_tag(self):
        """CLAUDE CODE: Tag of everything refresh_stale's result depends on: this process's
        code, chunks.json and what is not written to it yet, the script that gives the
        rows while there is no chunks.json, the voice settings and every voice's reference
        clip, config.json and the confirmed hearings, from their file stats, and which clips of
        done lines are missing or damaged. Taken before refresh_stale, an equal tag later means an equal
        result; a file changed in between gives the next call another tag. While a reference
        clip is in use every call gives another one: no file stat tells when that ends."""
        def stat(path):
            try:
                st = os.stat(path)
                return [st.st_mtime_ns, st.st_size, st.st_ino]
            except OSError:
                return None

        stats = [stat(self.voice_config_path)]
        try:
            voice_config = self._load_voice_config()
        except (OSError, ProjectFileError):
            voice_config = {}
        for voice in voice_config.values():
            path = voice.get("ref_audio") if isinstance(voice, dict) else None
            if path:
                stats.append(stat(paths.data_path(path)))
        stats += [stat(p) for p in (self.chunks_path, self.script_path, self.config_path, self.confirmed_path)]
        damaged = sorted(self._damaged_clips(self._done_clips), key=str)
        unknown = uuid.uuid4().hex if self._references_in_use else None
        # While a render goes on its queue only gets shorter, and a render begins with a write of the lines.
        payload = json.dumps([_PROCESS_TAG, self._unsaved_version, stats, damaged, unknown, len(self._queued)])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def queued_lines(self):
        """The uids of the lines that are "generating" since a batch render has taken them, and wait for their turn."""
        return set(self._queued)

    def chunk_list_changes(self, chunks, since=None):
        """CLAUDE CODE: (version, changes) for a chunk list as refresh_stale returns it.
        version names exactly this content. changes is None unless since is the version of
        a list seen here recently; then it is {"order": the uids in order, or None when
        they are since's, "rows": the rows that differ from since's, in list order}.
        Rows are matched by uid, so a list whose uids are missing or repeated gets None."""
        uids = [c.get("uid") for c in chunks]
        digests = [hashlib.blake2b(json.dumps(c, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                                   digest_size=8).digest() for c in chunks]
        version = hashlib.sha256(json.dumps(uids).encode("utf-8") + b"".join(digests)).hexdigest()[:16]
        if None in uids or len(set(uids)) != len(uids):
            return version, None
        with self._sent_chunk_lists_lock:
            old = self._sent_chunk_lists.get(since) if since else None
            self._sent_chunk_lists.pop(version, None)
            self._sent_chunk_lists[version] = (uids, dict(zip(uids, digests)))
            while len(self._sent_chunk_lists) > CHUNK_LISTS_KEPT:
                del self._sent_chunk_lists[next(iter(self._sent_chunk_lists))]
        if old is None:
            return version, None
        old_uids, old_digests = old
        rows = [c for c, uid, d in zip(chunks, uids, digests) if old_digests.get(uid) != d]
        return version, {"order": None if uids == old_uids else uids, "rows": rows}

    def knows_chunk_list(self, version):
        """Whether `version` names one of the lists that chunk_list_changes keeps."""
        with self._sent_chunk_lists_lock:
            return version in self._sent_chunk_lists

    def row_numbers(self):
        """A function that gives " (#3, #7)" for the uids of lines: where they are in the list of now, for a text
        to the user; "" when nobody can tell."""
        try:
            order = [chunk["uid"] for chunk in self.load_chunks()]
        except (ProjectFileError, OSError):
            order = []

        def named(uids, most=30):
            uids = set(uids)
            rows = [f"#{n}" for n, uid in enumerate(order, 1) if uid in uids]
            return f" ({', '.join(rows[:most])}{', ...' if len(rows) > most else ''})" if rows else ""
        return named

    def _store_clip(self, temp_path, row):
        """Move the rendered WAV of a line (RowSnapshot) into voicelines/ under a name that no clip had before;
        returns its relative path. Clips stay WAV (lossless) and are encoded once, when the book is merged.
        CLAUDE CODE: No clip is ever written to or replaced: saved projects hard-link it (project_store.py), and
        its row names it with its render_sig until the new one is recorded (_apply_end)."""
        filename = f"voiceline_{row.uid}_{sanitize_filename(row.canonical)}_{uuid.uuid4().hex[:12]}.wav"
        replace_with_retries(temp_path, os.path.join(self.voicelines_dir, filename), max_retries=5)
        return f"voicelines/{filename}"

    def _rendered_fields(self, temp_path, row, request, config):
        """Move the WAV of a line that `request` made into voicelines/; returns (the line's chunk fields, the job of
        its clip check or None)."""
        size = os.path.getsize(temp_path)
        fields, check = self._clip_fields(spoken_text(row.content(), row.route.language),
                                          self._store_clip(temp_path, row), row.render_sig, request, row.route)
        fields["clip_bytes"] = size
        return fields, self._check_job({"uid": row.uid, **row.content(), **fields}, row.route) if check else None

    def generate_chunk_audio(self, uid, expected=None, results=None, cancel_check=None):
        """Render the line `uid` as it is now. A batch render names the RowSnapshot that it took of the line when it
        began: the line is rendered only while that holds. `results` (new_results) gets the end.
        Returns (RENDERED, its clip), (FAILED, why not) or (INVALIDATED, why the line got nothing), or None when
        `cancel_check` was true once the engine had time for the line, which is then left as it was."""
        results = self.new_results() if results is None else results
        ended = self._generate_line(uid, expected, results, cancel_check)
        if ended is None:
            return None
        outcome, detail, row = ended
        self._count(results, uid, outcome, detail, row)
        return outcome, detail

    def _generate_line(self, uid, expected, results, cancel_check):
        """generate_chunk_audio without the count of its end; returns also the RowSnapshot, None when the render did
        not begin."""
        try:
            voice_config = self._load_voice_config()
            engine, config = self.engine_and_settings()
        except (ProjectFileError, OSError) as e:
            # CLAUDE CODE: The line keeps its status and its clip: nothing is wrong with them.
            print(f"Line {uid} was not rendered: {e}")
            return FAILED, str(e), None
        lines = _LineRoutes(voice_config, config).read_references(self._references_in_use)
        with self._chunks_lock:
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
            chunk = next((c for c in chunks if c["uid"] == uid), None)
            if expected:
                why = self._outdated(chunk, expected, lines)
            else:       # a line without a word is not accepted for a render, so it was edited since
                why = LINE_DELETED if chunk is None else None if script_check.has_word(chunk.get("text", "")) \
                    else LINE_EDITED
            if why:
                print(f"Line {uid} is not rendered: {why}")
                return INVALIDATED, why, None
            row = lines.snapshot(chunk, next(self._orders))
            chunk["status"] = "generating"
            self._write_lines(chunks)
            self._rendering.add(row)
            results["attempts"] += bool(engine and not row.error)
        end, check, failed, dropped = _RenderEnd(row), None, None, False
        try:
            end.fields, check = self._render_line(row, engine, voice_config, config, cancel_check)
        except JobCancelled:
            dropped = True      # an end without fields releases the line
            results["attempts"] -= 1
        except Exception as e:
            print(f"Line {uid} was not rendered: {e}")
            failed = str(e)
            end.fields = self._failed_fields(e)
        finally:
            rank = clip_check.LINE_RANK if expected is None else clip_check.BATCH_RANK
            why = self._end_renders([end], lambda outdated: check and uid not in outdated and self._submit_checks(
                [check], results["checks"], rank)).get(uid)
        if dropped:
            return None
        if why:
            print(f"Line {uid} gets nothing of its render: {why}")
            return INVALIDATED, why, row
        if failed is not None:
            return FAILED, failed, row
        return RENDERED, end.fields["audio_path"], row

    def _render_line(self, row, engine, voice_config, config, cancel_check):
        """_rendered_fields of a line that generate_chunk_audio marked "generating"; raises when it cannot be
        rendered."""
        if not engine:
            raise RuntimeError("TTS engine not initialized")
        if row.error:
            raise RuntimeError(row.error)
        problem = engine.reference_error(row.canonical, voice_config)
        if problem:
            raise routing.RouteError(row.speaker, problem)
        if row.canonical != row.speaker:
            print(f"Resolving alias: '{row.speaker}' -> '{row.canonical}'")
        print(f"Generating line {row.uid}: speaker={row.speaker}, instruct='{row.instruct}', text='{row.text[:50]}...'")
        # CLAUDE CODE: A name of its own: two jobs can render the same line.
        temp_path, parts = os.path.join(self.root_dir, f"temp_chunk_{uuid.uuid4().hex}.wav"), []
        try:
            # Pass canonical speaker to the TTS engine so it uses the aliased config
            requests = row.lines.requests(row.content())
            parts = [f"{temp_path[:-4]}_{n}.wav" for n in range(len(requests))]
            for request, path in zip(requests, parts):
                # CLAUDE CODE: A line that has its first part is rendered to its end.
                with dropped_when(cancel_check if path == parts[0] else None):
                    engine.generate_voice(request, row.canonical, voice_config, path)
            return self._rendered_fields(_join_parts(parts, temp_path), row, requests[0], config)
        finally:
            for path in (temp_path, *parts):
                _remove_unless_in_use(path)

    @staticmethod
    def _failed_fields(reason):
        """Chunk fields for a line that could not be rendered; its old clip stays."""
        return {"status": "error", "error": str(reason)}

    @staticmethod
    def _reference_errors(rows, engine, voice_config, cancel_check=None):
        """{uid: why its voice's reference clip cannot be rendered with} of the lines `rows` (RowSnapshot); asks
        the engine once for each voice, before the first line."""
        found, errors = {}, {}
        for row in rows:
            if row.error:
                continue    # the render reports it
            if row.canonical not in found:
                if cancel_check and cancel_check():
                    break
                try:
                    found[row.canonical] = engine.reference_error(row.canonical, voice_config)
                except drama3_tts.Drama3NoAnswer:
                    break       # each line says it
            if found[row.canonical]:
                errors[row.uid] = str(routing.RouteError(row.speaker, found[row.canonical]))
        return errors

    # --- Merge and export ----------------------------------------------------

    def _load_pause_defaults(self):
        """Return (pause_between_speakers_ms, pause_same_speaker_ms, pause_scene_break_ms) from config."""
        tts_config = self._load_config()["tts"]
        return (tts_config["pause_between_speakers_ms"], tts_config["pause_same_speaker_ms"],
                tts_config["pause_scene_break_ms"])

    def export_plan(self):
        """The ExportPlan of the lines as they are now.

        A problem is a line of _spoken_lines without an up-to-date, existing clip, whose last render failed, or whose
        clip failed its check or is uncertain where that blocks (check_blocks); the last two are `unchecked` too. A
        final needs a plan without both. A line whose clip is found missing or changed is "pending" from here on, so
        that "Record the rest" renders it.
        """
        chunks, damaged, lines = self._refresh(every_clip=True)
        checks_on = self._load_config()["tts"]["check_clips"]
        spoken = _spoken_lines(chunks)
        problems, unchecked = [], []
        for chunk in spoken:
            path, status = chunk.get("audio_path"), chunk.get("status")
            if status == "error":
                problems.append((chunk, f"its last render failed: {chunk.get('error') or 'no reason given'}"))
            elif status == "done":
                if lines and lines.in_use(chunk):
                    problems.append((chunk, "the reference clip of its voice cannot be read now"))
                elif check_blocks(chunk, checks_on):
                    why = check_problem(chunk)
                    unchecked.append((chunk, why))
                    if check_state(chunk) in ("failed", "uncertain"):
                        problems.append((chunk, why))
            elif status == "pending" and path:
                problems.append((chunk, "audio file missing" if not os.path.exists(os.path.join(self.root_dir, path)) else
                                 "audio file changed" if (path, chunk.get("clip_bytes")) in damaged else "out of date"))
            else:
                problems.append((chunk, status or "not rendered"))
        return ExportPlan(spoken, problems, text_integrity.lines_digest(chunks), unchecked, self._load_pause_defaults())

    @staticmethod
    def _rows_text(items):
        """The first rows of (chunk, why) items with why, for a message."""
        rows = ", ".join(f"#{c.get('id', 0) + 1} ({why})" for c, why in items[:10])
        return rows + (f" and {len(items) - 10} more" if len(items) > 10 else "")

    def _problem_summary(self, problems, total):
        return f"{len(problems)} of {total} lines have no up-to-date audio: {self._rows_text(problems)}"

    def final_refusal(self, plan):
        """Why the ExportPlan makes no final, with what to do; None when it does. The text check and the lines
        without their speakers are asked for apart (app._require_final)."""
        problems, unchecked, total = plan.problems, plan.unchecked, len(plan.spoken)
        if not total:
            return "The script has no lines"
        heard = {id(c) for c, _ in unchecked}
        unrendered = [(c, why) for c, why in problems if id(c) not in heard]
        parts = [self._problem_summary(unrendered, total) + ". Record them first (\"Record the rest\"), or merge a partial "
                 "preview."] if unrendered else []
        if unchecked:
            ways = ["listen to them and press \"It is fine\"", "record them again"]
            if any(check_state(c) not in ("failed", "uncertain") for c, _ in unchecked):
                ways.insert(0, "press \"Check it\"")
            parts.append(f"{len(unchecked)} of {total} lines have a clip that no check passed: "
                         f"{self._rows_text(unchecked)}. To finish the book, {', or '.join(ways)}; a partial preview "
                         "leaves out lines whose check failed or is uncertain.")
        return " ".join(parts) or None

    def _write_timeline(self, chunks, pauses, book_path, allow_partial, track_dir=None, cancel_check=None):
        """Decode the clips of `chunks` one at a time and write them, with the pauses of
        _pause_between, to book_path (and, with track_dir, to one track per speaker).

        Returns (timeline, problems, track_files, frames, rate): timeline is a list of (chunk,
        start_ms, end_ms); problems lists chunks whose clip could not be decoded;
        track_files maps each speaker to its track file, in order of first
        appearance; frames, at `rate` in a second, is the length of the book and of each track.
        Raises ExportBlocked on an undecodable clip unless allow_partial, and JobCancelled when
        cancel_check() is true.
        """
        timeline, problems = [], []
        out = None
        tracks = {}
        rate = None
        cursor = 0  # frames written to book_path
        prev = None
        try:
            for chunk in chunks:
                _stop_if_cancelled(cancel_check)
                full = os.path.join(self.root_dir, chunk["audio_path"])
                try:
                    segment = AudioSegment.from_file(full)
                    if len(segment) == 0:
                        raise ValueError("empty clip")
                except Exception as e:
                    if not allow_partial:
                        raise ExportBlocked(f"Line #{chunk.get('id', 0) + 1}: cannot decode "
                                            f"{chunk['audio_path']} ({e})")
                    problems.append((chunk, "audio cannot be decoded"))
                    continue
                if rate is None:
                    rate = segment.frame_rate
                    out = sf.SoundFile(book_path, "w", samplerate=rate, **_LOSSLESS)
                samples = np.frombuffer(
                    segment.set_frame_rate(rate).set_channels(1).set_sample_width(2).raw_data, dtype=np.int16)

                if prev is not None:
                    gap_ms = _pause_between(prev, chunk, pauses)
                    _write_silence(out, rate * gap_ms // 1000)
                    cursor += rate * gap_ms // 1000

                start = cursor
                out.write(samples)
                cursor += len(samples)
                timeline.append((chunk, start * 1000 // rate, cursor * 1000 // rate))

                if track_dir is not None:
                    speaker = chunk["speaker"]
                    if speaker not in tracks:
                        path = os.path.join(track_dir, f"{len(tracks):03d}.flac")
                        tracks[speaker] = [sf.SoundFile(path, "w", samplerate=rate, **_LOSSLESS), 0, path]
                    track = tracks[speaker]
                    _write_silence(track[0], start - track[1])
                    track[0].write(samples)
                    track[1] = cursor
                prev = chunk
            for track in tracks.values():
                _write_silence(track[0], cursor - track[1])
        finally:
            if out is not None:
                out.close()
            for track in tracks.values():
                track[0].close()
        if not timeline:
            raise ExportBlocked("No decodable audio clips found")
        return timeline, problems, {speaker: t[2] for speaker, t in tracks.items()}, cursor, rate

    def _prepare_export(self, lines_digest, allow_partial):
        """The ExportPlan of an export; raises ExportBlocked when it has no line to export: always when a final is
        asked for and refused (final_refusal). `lines_digest` (text_integrity.lines_digest) is that of the lines that
        the caller compared with the book: other lines are not exported."""
        self.exports.read()     # a damaged list stops the export now, not after the encoding
        plan = self.export_plan()
        if plan.lines_digest != lines_digest:
            raise ExportBlocked("The lines changed while the export was starting: start it again.")
        refusal = self.final_refusal(plan)
        if refusal and not plan.lines(allow_partial):
            raise ExportBlocked(refusal)
        return plan

    def _partial_note(self, problems, unchecked, total):
        """What a preview lacks for a final: the lines it leaves out and the clips in it that no check passed."""
        parts = [self._problem_summary(problems, total)] if problems else []
        if unchecked:
            parts.append(f"{len(unchecked)} of {total} clip(s) were not checked: {self._rows_text(unchecked)}")
        return " PARTIAL PREVIEW: " + "; ".join(parts) + "." if parts else ""

    def merge_audio(self, lines_digest, allow_partial=False, cancel_check=None):
        """Export the book as one MP3 (_export)."""
        def encode(tmp, book_path, timeline, tracks):
            mp3_path = os.path.join(tmp, "book.mp3")
            _run_ffmpeg(["-i", book_path, "-c:a", "libmp3lame", "-b:a", "128k", mp3_path], cancel_check)
            return mp3_path
        return self._export("mp3", lines_digest, allow_partial, cancel_check, encode)

    def export_audacity(self, lines_digest, allow_partial=False, cancel_check=None):
        """Export the book as a zip for Audacity with one FLAC track per speaker, a LOF file that opens them all, a
        label for each line and in tracks.json the speaker of each track (_export)."""
        def encode(tmp, book_path, timeline, tracks):
            # CLAUDE CODE: A label is one line of the file and tabs part its columns: the text's become spaces.
            labels = "".join(f"{start / 1000:.6f}\t{end / 1000:.6f}\t[{chunk['speaker']}] "
                             f"{' '.join(chunk.get('text', '').split())[:80]}\n" for chunk, start, end in timeline)
            files = {speaker: f"{name}.flac" for speaker, name in exports.track_names(tracks).items()}
            zip_path = os.path.join(tmp, "book.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("project.lof", "".join(f'file "{name}"\n' for name in files.values()))
                zf.writestr("labels.txt", labels)
                zf.writestr("tracks.json", json.dumps({name: speaker for speaker, name in files.items()},
                                                      ensure_ascii=False, indent=2))
                for speaker, path in tracks.items():
                    _stop_if_cancelled(cancel_check)
                    zf.write(path, files[speaker])
            return zip_path
        return self._export("audacity", lines_digest, allow_partial, cancel_check, encode)

    def merge_m4b(self, lines_digest, per_chunk_chapters=False, metadata=None, allow_partial=False,
                  cancel_check=None):
        """Export the book as an M4B with chapter markers (_export).

        per_chunk_chapters: If True, each chunk is a chapter. If False,
            chapters start at heading chunks (or at scene breaks when the
            book has no headings).
        metadata: Optional dict with keys: title, author, narrator, year,
            description, cover_path (absolute path to cover image)."""
        metadata = metadata or {}

        def encode(tmp, book_path, timeline, tracks):
            chapters = self._build_m4b_chapters(timeline, per_chunk_chapters, metadata.get("title"))
            print(f"  M4B: {len(chapters)} chapters")

            meta_lines = [";FFMETADATA1"]
            meta_lines.append(f"title={self._escape_ffmeta(metadata.get('title') or 'Audiobook')}")
            meta_lines.append(f"artist={self._escape_ffmeta(metadata.get('author') or '')}")
            meta_lines.append(f"album_artist={self._escape_ffmeta(metadata.get('narrator') or '')}")
            meta_lines.append(f"date={self._escape_ffmeta(metadata.get('year') or '')}")
            meta_lines.append(f"comment={self._escape_ffmeta(metadata.get('description') or '')}")
            meta_lines.append("genre=Audiobook")
            meta_lines.append("")
            for title, start_ms, end_ms in chapters:
                meta_lines.append("[CHAPTER]")
                meta_lines.append("TIMEBASE=1/1000")
                meta_lines.append(f"START={start_ms}")
                meta_lines.append(f"END={end_ms}")
                meta_lines.append(f"title={self._escape_ffmeta(title)}")
                meta_lines.append("")
            meta_path = os.path.join(tmp, "meta.txt")
            with open(meta_path, "w", encoding="utf-8") as f:
                f.write("\n".join(meta_lines))

            # FFmpeg: book + chapters -> M4B (AAC)
            cover_path = metadata.get("cover_path") or ""
            has_cover = cover_path and os.path.exists(cover_path)
            args = ["-i", book_path]
            if has_cover:
                args += ["-i", cover_path]
            args += ["-i", meta_path, "-map_metadata", "2" if has_cover else "1", "-map", "0:a"]
            if has_cover:
                args += ["-map", "1:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
            m4b_path = os.path.join(tmp, "book.m4b")
            args += ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", m4b_path]
            _run_ffmpeg(args, cancel_check)
            return m4b_path
        return self._export("m4b", lines_digest, allow_partial, cancel_check, encode)

    def _export(self, kind, lines_digest, allow_partial, cancel_check, encode):
        """Make the final of a kind (exports.KINDS) or, with allow_partial, its preview, which leaves out the lines of
        ExportPlan.problems; encode(folder, path of the whole book, timeline, {speaker: path of the track}) returns the path of the
        file. Returns (success, message). Raises JobCancelled when cancel_check() is true before the end.

        Nothing changes for the export of before until the new file is made, was decoded and has its place
        (exports.Exports.publish). Lines that change meanwhile fail the export; its result is kept as outdated."""
        try:
            plan = self._prepare_export(lines_digest, allow_partial)
            lines, problems = plan.lines(allow_partial), list(plan.problems)
            with self.exports.temp_folder() as tmp:
                book_path = os.path.join(tmp, "book.flac")
                timeline, undecoded, tracks, frames, rate = self._write_timeline(
                    lines, plan.pauses, book_path, allow_partial, tmp if kind == "audacity" else None, cancel_check)
                problems += undecoded
                made = encode(tmp, book_path, timeline, tracks)
                seconds = frames / rate
                if kind == "audacity":
                    _check_tracks(made, len(tracks), frames, cancel_check)
                else:
                    _check_length(made, seconds, _LENGTH_TOLERANCE[kind], tmp, cancel_check)
                _stop_if_cancelled(cancel_check)
                entry, now = self.exports.publish(
                    made, "preview" if allow_partial else "final", kind,
                    _timeline_of([chunk for chunk, _, _ in timeline], plan.pauses), len(timeline) == len(plan.spoken),
                    seconds, lambda: self.export_plan().timeline(allow_partial), len(timeline), len(plan.spoken))
            if now != plan.timeline(allow_partial):
                raise ExportBlocked(_CHANGED_MEANWHILE)
            if entry is None:
                raise ExportBlocked("The preview of before stays, since clips of this one could not be read. "
                                    + self._problem_summary(problems, len(plan.spoken)))
        except ExportBlocked as e:
            return False, str(e)
        left_out = {id(c) for c, _ in problems}
        unchecked = [(c, why) for c, why in plan.unchecked if id(c) not in left_out]
        return True, entry["path"] + self._partial_note(problems, unchecked, len(plan.spoken))

    @staticmethod
    def _escape_ffmeta(text):
        """Escape special characters for FFmpeg metadata format."""
        text = text.replace("\\", "\\\\")
        text = text.replace("=", "\\=")
        text = text.replace(";", "\\;")
        text = text.replace("#", "\\#")
        text = text.replace("\n", " ")
        return text

    @staticmethod
    def _build_m4b_chapters(timeline, per_chunk_chapters, book_title=None):
        """Build chapter list from timeline entries.

        Chapters start at heading chunks; text before the first heading is an
        "Introduction" chapter. A book without headings gets one chapter per
        scene (split at scene breaks), or one chapter if it has none.

        Returns:
            list of (title, start_ms, end_ms) tuples
        """
        if per_chunk_chapters:
            return [(f"[{chunk['speaker']}] {chunk.get('text', '')[:80]}", start_ms, end_ms)
                    for chunk, start_ms, end_ms in timeline]

        starts = [i for i, (chunk, _, _) in enumerate(timeline) if chunk.get("heading")]
        titles = {i: timeline[i][0].get("text", "").strip() for i in starts}
        if starts and starts[0] > 0:
            starts.insert(0, 0)
            titles[0] = "Introduction"
        if not starts:
            starts = [0] + [i + 1 for i, (chunk, _, _) in enumerate(timeline[:-1])
                            if chunk.get("scene_break_after")]
            if len(starts) == 1:
                titles = {0: book_title or "Audiobook"}
            else:
                titles = {i: f"{n}. {timeline[i][0].get('text', '').strip()[:60]}"
                          for n, i in enumerate(starts, 1)}

        chapters = []
        for n, first in enumerate(starts):
            last = (starts[n + 1] if n + 1 < len(starts) else len(timeline)) - 1
            title = titles[first]
            if len(title) > 120:
                title = title[:117] + "..."
            chapters.append((title, timeline[first][1], timeline[last][2]))
        return chapters

    # --- Rendering many chunks ---------------------------------------------

    @staticmethod
    def new_results(checks=None):
        """The results of a render, which the render_* and generate_* methods fill in; a render that breaks off leaves in
        them what it has done. `checks`: the _Batch of its clip checks, a new one when not given. Each line is in one of
        "completed": [uid], the lines that got a clip,
        "failed": [(uid, why it has no clip of this render)],
        "check_failed": {uid: why its clip fails the clip check} (_judge_clips),
        "uncertain": {uid: the kind of the uncertain check of its clip} (_judge_clips),
        "invalidated": {uid: why} (INVALIDATED_REASONS): it was changed since the render began, so it was left out or
        its clip was not kept,
        "cancelled": [uid], those that a cancel stopped before their turn.
        "unchecked" {uid: why}: those of "completed" whose clip was not heard; "to_review": those of "check_failed" that
        still have that clip and whose last render did not fail; "retry_errors" {uid: why a retry could not render the
        line};
        "clips" {uid: (RowSnapshot, audio_path)}: the last clip that this render gave a line; "attempts": how many times
        a line was rendered; "stopped": whether a cancel left something undone; "audio_seconds", "wall_seconds"."""
        return {"completed": [], "failed": [], "check_failed": {}, "uncertain": {}, "invalidated": {}, "cancelled": [],
                "unchecked": {}, "to_review": [], "retry_errors": {}, "clips": {},
                "checks": checks or _Batch(), "attempts": 0, "stopped": False, "audio_seconds": 0.0, "wall_seconds": 0.0}

    @staticmethod
    def _count(results, uid, outcome, detail, row):
        """How the render of a line ended (generate_chunk_audio)."""
        if outcome == RENDERED:
            results["completed"].append(uid)
            results["clips"][uid] = row, detail
        elif outcome == FAILED:
            results["failed"].append((uid, detail))
        else:
            results["invalidated"][uid] = detail

    def line_counts(self, requested, skipped, results, error=None):
        """The `outputs` of a job that rendered the lines `requested` but for `skipped` {uid: why}, once it has ended:
        how many are "requested", "done", "failed", "uncertain" (its clip's check cannot tell: the user listens),
        "cancelled", "skipped" and "invalidated" (the last six make up the first), "unverified" (those of "done" whose
        clip nobody heard: its check did not end or could not run; none while the checks are off), "second_hearings"
        (clips of this render that TinyASR heard twice), "attempts", and "reasons" {uid: why it is failed, uncertain,
        skipped, invalidated or done with a clip that was not heard}. A line is counted by what this render (`results`)
        did with it, whatever another one did meanwhile.
        `error`: what broke the render off; the lines that it did not come to have failed for that."""
        self._judge_clips(results)
        failed = {**dict(results["failed"]), **results["check_failed"]}
        uncertain = {uid: f"its check is uncertain: {kind}" for uid, kind in results["uncertain"].items()}
        ended = {*results["completed"], *results["cancelled"], *results["invalidated"], *failed, *uncertain, *skipped}
        failed.update((uid, error or "The render ended without a result for this line.")
                      for uid in requested if uid not in ended)
        return {"requested": len(requested), "done": len(results["completed"]), "failed": len(failed),
                "uncertain": len(uncertain), "cancelled": len(results["cancelled"]), "skipped": len(skipped),
                "invalidated": len(results["invalidated"]), "unverified": len(results["unchecked"]),
                "second_hearings": len(results["checks"].heard_twice), "attempts": results["attempts"],
                "reasons": {**skipped, **results["invalidated"], **uncertain, **failed,
                            **{uid: f"its clip was not checked: {why}" for uid, why in results["unchecked"].items()}}}

    def _judge_clips(self, results):
        """Move the lines whose last clip of this render failed its check to "check_failed", those whose check is
        uncertain to "uncertain", those among them that were changed since to "invalidated"; one whose clip the user
        accepted is "completed". Returns {uid: that clip} of the lines that a retry may render (_shows_failed_clip;
        never an uncertain one), {} when the lines cannot be read. While the checks are off no line is moved but one that
        a retry left with an error.
        CLAUDE CODE: By the checks of this render's own clips: the line can have another clip by now."""
        batch, checks_on = results["checks"], self.checks_on()
        failed = {uid: (row, clip) for uid, (row, clip) in results["clips"].items()
                  if clip in batch.failed and uid not in results["invalidated"]
                  and (checks_on or uid in results["retry_errors"])}
        chunks, outdated = {}, {}
        if failed:
            try:
                with self._chunks_lock:
                    chunks = {c["uid"]: c for c in self._read_chunks()} if os.path.exists(self.chunks_path) else {}
                    lines = self._lines_now()
                    outdated = {uid: self._outdated(chunks.get(uid), row, lines) for uid, (row, _) in failed.items()}
            except (OSError, ProjectFileError) as e:
                print(f"The lines whose clips failed their check cannot be read: {e}")
        results["check_failed"], results["uncertain"], results["to_review"], retry = {}, {}, [], {}
        for uid, (_, clip) in failed.items():
            chunk, why = chunks.get(uid, {}), outdated.get(uid)
            if chunk.get("audio_path") == clip and check_satisfied(chunk):
                continue
            if why and why != NEWER_CLIP:
                results["invalidated"][uid] = why
                continue
            if batch.failed[clip]["outcome"] == "uncertain":
                results["uncertain"][uid] = batch.failed[clip]["kind"]
                continue
            not_again = results["retry_errors"].get(uid)
            results["check_failed"][uid] = "; ".join(filter(None, (
                batch.failed[clip]["kind"], not_again and f"rendering it again failed: {not_again}", why)))
            if chunk.get("audio_path") == clip and check_failed(chunk, checks_on) and chunk.get("status") == "done":
                results["to_review"].append(uid)
                if self._shows_failed_clip(chunk, clip):
                    retry[uid] = clip
        results["completed"] = [uid for uid in results["clips"] if uid not in results["check_failed"]
                                and uid not in results["uncertain"] and uid not in results["invalidated"]]
        unchecked, gone = self._why_unheard({uid: results["clips"][uid][1] for uid in results["completed"]}, batch)
        results["unchecked"] = {**unchecked, **gone} if checks_on else {}
        return retry

    def _shows_failed_clip(self, chunk, clip, row=None):
        """Whether a retry of the line may render it: it still has the `clip` that failed its check, and no other render
        than that of `row` works on it or has ended with an error. Caller holds _chunks_lock, or asks again."""
        return (chunk.get("audio_path") == clip and not chunk.get("error")
                and all(other is row or other.uid != chunk["uid"] for other in list(self._rendering)))

    def _take_lines(self, uids, lines, results, mark=False, retry_of=None):
        """The RowSnapshots of the lines `uids`, in this order. One that is gone, or has no word any more (such
        lines are not accepted for a render), goes into `results`. With `mark` the lines are "generating" from here
        on, until _end_renders. `retry_of`: see generate_chunks_batch."""
        with self._chunks_lock:
            chunks, checks_on = self._read_chunks() if os.path.exists(self.chunks_path) else [], self.checks_on()
            by_uid, rows = {c["uid"]: c for c in chunks}, []
            for uid in uids:
                chunk = by_uid.get(uid)
                if chunk is None:
                    results["invalidated"][uid] = LINE_DELETED
                elif not script_check.has_word(chunk.get("text", "")):
                    results["invalidated"][uid] = LINE_EDITED
                elif retry_of and not (check_failed(chunk, checks_on) and self._shows_failed_clip(chunk, retry_of[uid])):
                    continue
                else:
                    rows.append(lines.snapshot(chunk, next(self._orders)))
            if mark and rows:
                for row in rows:
                    by_uid[row.uid]["status"] = "generating"
                self._write_lines(chunks)
                self._rendering.update(rows)
        return rows

    def generate_chunks_parallel(self, uids, max_workers, progress_callback=None,
                                  cancel_check=None, results=None):
        """Generate multiple chunks in parallel using ThreadPoolExecutor.

        Uses individual TTS API calls with per-speaker voice settings.

        Args:
            uids: The lines to generate, by uid
            max_workers: Number of concurrent TTS workers
            progress_callback: Optional callback(results so far, total) for progress updates
            cancel_check: Optional callable returning True when cancellation is requested
            results: Where the results go (new_results)

        Returns:
            the results
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        results = self.new_results() if results is None else results
        t_start = time.time()
        try:
            voice_config = self._load_voice_config()
            engine, config = self.engine_and_settings()
        except (ProjectFileError, OSError) as e:
            # CLAUDE CODE: The lines keep their status and their clips: nothing is wrong with them.
            results["failed"] += [(uid, str(e)) for uid in uids]
            return results
        rows = self._take_lines(uids, _LineRoutes(voice_config, config).read_references(), results)
        total = len(rows) + len(results["invalidated"])
        if not rows:
            return results

        print(f"Starting parallel generation of {len(rows)} chunks with {max_workers} workers...")

        unusable = self._reference_errors(rows, engine, voice_config, cancel_check) if engine else {}
        if unusable:
            self._end_and_count([_RenderEnd(row, self._failed_fields(unusable[row.uid]))
                                 for row in rows if row.uid in unusable], results)
            if progress_callback:
                progress_callback(results, total)

        def render(row):
            # CLAUDE CODE: A line is marked only when a worker takes it, and released when a cancel
            # comes before the engine gets to it: the others stay as they were.
            if cancel_check and cancel_check():
                return None
            return self.generate_chunk_audio(row.uid, row, results, cancel_check)

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(render, row): row.uid for row in rows if row.uid not in unusable}
            for future in as_completed(futures):
                uid = futures[future]
                try:
                    rendered = future.result()
                    if rendered is None:
                        results["cancelled"].append(uid)
                        continue
                    outcome, detail = rendered
                except Exception as e:
                    outcome, detail = FAILED, str(e)
                    self._count(results, uid, outcome, detail, None)
                if outcome == RENDERED:
                    results["audio_seconds"] += self._clip_seconds(detail)
                print(f"Line {uid} {outcome}: {detail}")

                if progress_callback:
                    progress_callback(results, total)

        results["wall_seconds"] = time.time() - t_start
        print(f"Parallel generation complete: {self._counts(results)}")
        return results

    @staticmethod
    def _counts(results):
        return (f"{len(results['completed'])} succeeded, {len(results['failed'])} failed, "
                f"{len(results['invalidated'])} invalidated, {len(results['cancelled'])} cancelled; "
                f"{throughput_text(results)}")

    def _end_and_count(self, ends, results, on_recorded=None):
        """_end_renders, and the places in `results` of the lines that were rendered or failed."""
        # CLAUDE CODE: Asked before: an end that waits and is outdated loses its fields.
        rendered = [end for end in ends if end.fields]
        outdated = self._end_renders(ends, on_recorded)
        for end in rendered:
            uid = end.row.uid
            if uid in outdated:
                self._count(results, uid, INVALIDATED, outdated[uid], end.row)
                print(f"Line {uid} gets nothing of its render: {outdated[uid]}")
            elif end.fields.get("audio_path"):
                self._count(results, uid, RENDERED, end.fields["audio_path"], end.row)
                print(f"Line {uid} completed: {end.fields['audio_path']}")
            else:
                self._count(results, uid, FAILED, end.fields["error"], end.row)
                print(f"Line {uid} was not rendered: {end.fields['error']}")
        return outdated

    def _clip_seconds(self, audio_path):
        try:
            return sf.info(os.path.join(self.root_dir, audio_path)).duration
        except Exception:
            return 0.0

    @staticmethod
    def _group_by_route(rows):
        """Reorder lines (RowSnapshot) so that those which one model call can render are contiguous: those of
        one clone voice, all CustomVoice lines. Within each group, the original order is preserved."""
        groups = {}
        for row in rows:
            key = ("no route" if row.error else f"{row.route.engine}:{row.canonical}"
                   if row.route.engine in ("drama3", "qwen_base") else row.route.engine)
            groups.setdefault(key, []).append(row)

        for key, group in groups.items():
            print(f"  Voice group '{key}': {len(group)} chunks")
        return [row for group in groups.values() for row in group]

    def generate_chunks_batch(self, uids, batch_size, progress_callback=None, cancel_check=None, attempt=0,
                              split_parts=False, results=None, retry_of=None):
        """Generate multiple chunks using batch TTS API. With tts.batch_group_by_type
        the chunks are grouped by voice before batching (GPU efficiency), else batched in order.

        Args:
            uids: The lines to generate, by uid
            batch_size: How many lines the engine gets at a time (TTSConfig.batch_lines); it splits them into calls
            progress_callback: Optional callback(results so far, total) for progress updates
            cancel_check: Optional callable returning True when cancellation is requested
            attempt: 0, or the number of the retry (render_request: a retry has a random seed)
            split_parts: Render each line in shorter parts joined into one clip (_LineRoutes.requests)
            results: Where the results go (new_results)
            retry_of: For a retry, {uid: the clip that failed its check}: a line that does not show this clip any
                more, or that another render works on or could not render, is left as it is, and out of the results

        Returns:
            the results
        """
        results = self.new_results() if results is None else results
        t_start = time.time()
        voice_config = self._load_voice_config()
        engine, config = self.engine_and_settings()
        waiting = self._take_lines(uids, _LineRoutes(voice_config, config).read_references(), results, mark=True,
                                   retry_of=retry_of)
        total = len(waiting) + len(results["invalidated"])
        taken = [row.uid for row in waiting]
        self._queued.update(taken)
        group_by_type = config["tts"]["batch_group_by_type"]
        print(f"Starting batch generation of {len(waiting)} chunks (batch_size={batch_size}, "
              f"group_by_type={group_by_type})...")
        try:
            if not engine:
                failed, waiting = waiting, []
                self._end_and_count([_RenderEnd(row, self._failed_fields("TTS engine not initialized"))
                                     for row in failed], results)
                return results
            # Same-voice chunks side by side give larger homogeneous batches
            # instead of batches fragmented across voice types.
            if group_by_type:
                waiting = self._group_by_route(waiting)
            unusable = self._reference_errors(waiting, engine, voice_config, cancel_check)
            while waiting:
                if cancel_check and cancel_check():
                    print(f"[CANCEL] Cancellation requested with {len(waiting)} chunks left")
                    break
                batch, waiting = self._next_batch(waiting, batch_size, results, retry_of)
                if batch:
                    print(f"Batch of {len(batch)} chunks, {len(waiting)} more wait")
                    self._render_batch(batch, unusable, engine, voice_config, config, attempt, split_parts, results,
                                       cancel_check, progress_callback and functools.partial(progress_callback, results, total))
                if progress_callback:
                    progress_callback(results, total)
            results["cancelled"] += [row.uid for row in waiting]
        finally:
            self._queued.difference_update(taken)
            self._end_renders([_RenderEnd(row) for row in waiting])

        results["wall_seconds"] = time.time() - t_start
        print(f"Batch generation complete: {self._counts(results)}")
        return results

    def _next_batch(self, waiting, batch_size, results, retry_of=None):
        """(the next batch_size of the `waiting` lines that are still as the render took them, the lines after
        them). A line whose turn came and that was changed goes into `results` and is released; so is one that a retry
        leaves (`retry_of`: see generate_chunks_batch)."""
        others = set()
        try:
            with self._chunks_lock:
                chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
                by_uid, lines = {c["uid"]: c for c in chunks}, self._lines_now()
                outdated = {row.uid: self._outdated(by_uid.get(row.uid), row, lines) for row in waiting}
                if retry_of:
                    others = {row.uid for row in waiting if row.uid in by_uid
                              and not self._shows_failed_clip(by_uid[row.uid], retry_of[row.uid], row)}
        except (OSError, ProjectFileError):
            outdated = {}       # nobody can tell now; _end_renders asks again
        batch, left_out, waiting = [], [], list(waiting)
        while waiting and len(batch) < batch_size:
            row = waiting.pop(0)
            (left_out if outdated.get(row.uid) or row.uid in others else batch).append(row)
        results["invalidated"].update((row.uid, outdated[row.uid]) for row in left_out if row.uid not in others)
        self._end_renders([_RenderEnd(row) for row in left_out])
        return batch, waiting

    def _temp_batch_path(self, key):
        """Where TTSEngine.generate_batch writes the clip of the request `key`."""
        return os.path.join(self.root_dir, f"temp_batch_{key}.wav")

    def _render_batch(self, rows, unusable, engine, voice_config, config, attempt, split_parts, results, cancel_check=None,
                      on_line=None):
        """Render these lines (RowSnapshot) with one call of the engine, except those that cannot be: `unusable` is
        _reference_errors. A cancel ends the call before the next line of an engine that renders one at a time. The end
        of a line that such an engine rendered is recorded at once, and on_line() tells it while others of the call are
        left; the ends of the other lines are recorded when the call returns or raises."""
        ends = {row.uid: _RenderEnd(row) for row in rows}
        requests, checks = {}, []     # requests: {uid: those of the line's parts}
        # CLAUDE CODE: The lines that one call renders share their random seed, or each would need a call of its own.
        call_seed = draw_seed()
        for row in rows:
            row.order = next(self._orders)
            error = unusable.get(row.uid) or row.error
            if error:
                ends[row.uid].fields = self._failed_fields(error)
                continue
            requests[row.uid] = row.lines.requests(
                row.content(), attempt, call_seed if row.route.one_seed_per_call else None, split_parts)
        alone = [uid for uid in requests if not ends[uid].row.route.one_seed_per_call]      # in the order of their turns
        self._queued.difference_update(ends.keys() - set(alone[1:]))
        parts = {uid: [uid] if len(asked) == 1 else [f"{uid}_{n}" for n in range(len(asked))] for uid, asked in requests.items()}
        line_of = {part: uid for uid in parts for part in parts[uid]}
        waiting = {uid: set(parts[uid]) for uid in parts}

        def submit(checks):
            """The on_recorded of _end_renders that starts these checks, of the clips that their lines got."""
            return lambda outdated: self._submit_checks(
                [job for job in checks if job and job.uid not in outdated], results["checks"])

        def store(uid):
            """Move a rendered line's clip into voicelines/; returns its check job or None."""
            end = ends[uid]
            try:
                clip = _join_parts([self._temp_batch_path(part) for part in parts[uid]], self._temp_batch_path(uid))
                end.fields, check = self._rendered_fields(clip, end.row, requests[uid][0], config)
            except Exception as e:
                end.fields = self._failed_fields(e)
                return None
            results["audio_seconds"] += self._clip_seconds(end.fields["audio_path"])
            return check

        # CLAUDE CODE: The engine reports each line when its clip is written: the clip is stored and its check starts at
        # once, while the batch renders on. A line that was rendered alone is recorded too: the rest of its group takes
        # minutes. The ends of lines that were rendered together are recorded with the batch, in one write, and wait in
        # _unsaved_clips (where a check result that comes first is applied).
        def on_item(part):
            uid = line_of[part]
            waiting[uid].discard(part)
            if waiting[uid] or ends[uid].fields:
                return
            check = store(uid)
            if uid in alone:
                self._queued.difference_update(alone[:alone.index(uid) + 2])    # the next one has its turn
                del requests[uid]
                self._end_and_count([ends.pop(uid)], results, submit([check]))
                if ends and on_line:
                    on_line()
                return
            with self._chunks_lock.in_process():
                self._unsaved_clips[uid] = ends[uid]
            if check:
                self._submit_checks([check], results["checks"])

        try:
            if requests:
                results["attempts"] += len(requests)
                with dropped_when(cancel_check):
                    rendered = engine.generate_batch(
                        [{"uid": part, "speaker": ends[uid].row.canonical, "request": request}
                         for uid in requests for part, request in zip(parts[uid], requests[uid])],
                        voice_config, self.root_dir, on_item=on_item)
                completed, errors = set(rendered["completed"]), dict(rendered["failed"])
                for uid in requests:
                    if ends[uid].fields:
                        continue
                    # CLAUDE CODE: A line that the engine did not report was not rendered either.
                    missing = [errors.get(part, "TTS engine returned no result for this chunk")
                               for part in parts[uid] if part not in completed]
                    if missing:
                        ends[uid].fields = self._failed_fields("; ".join(dict.fromkeys(missing)))
                    else:
                        checks.append(store(uid))
        except JobCancelled:
            # CLAUDE CODE: The engine had not finished these lines when the cancel came: they stay as they were.
            left = [uid for uid in requests if not ends[uid].fields]
            results["cancelled"] += left
            results["attempts"] -= len(left)
        except BaseException as e:
            # CLAUDE CODE: The lines of the call that broke off failed, also those that keep an older clip.
            for uid in requests:
                if not ends[uid].fields:
                    ends[uid].fields = self._failed_fields(str(e) or type(e).__name__)
            self._end_and_count(list(ends.values()), results, submit(checks))
            raise
        finally:
            for key in (*line_of, *parts):
                _remove_unless_in_use(self._temp_batch_path(key))
        self._end_and_count(list(ends.values()), results, submit(checks))

    def render_with_checks(self, uids, first_pass, batch_size, progress_callback=None,
                           cancel_check=None, log=print):
        """Render the lines `uids` with first_pass(uids), then re-render those whose clip check failed (both
        hearings found the same kind, clip_check.ClipChecker), after every other line, up to tts.check_retry_passes
        times. Each retry uses a new random seed; the last one renders the lines in shorter parts joined into one clip
        (_LineRoutes.requests). Lines whose check is uncertain are never rendered again.

        Returns first_pass's results (new_results) with what the checks and the retries changed in them.
        """
        config = self._load_config()
        results = first_pass(uids)
        results["stopped"] = bool(results["cancelled"])
        if self.checks_on():
            self._retry_failed_clips(results, config, batch_size, progress_callback, cancel_check, log)
        return results

    def _retry_failed_clips(self, results, config, batch_size, progress_callback, cancel_check, log):
        """The checks and retries of render_with_checks; no more of them once the checks are switched off."""
        passes = config["tts"]["check_retry_passes"]
        # CLAUDE CODE: {uid: (kind, at)} of each failed line's last take, with the transcript for a defect that names no
        # word ("too long"), and the lines no longer rendered: a take that fails as the one before it fails that way with
        # any seed, so the user decides.
        last_defect, stopped = {}, set()
        for n in range(1, passes + 2):
            log("Waiting for clip checks...")
            if not self.wait_for_checks(results["checks"], cancel_check, log):
                log("[CANCEL] Clip checks stopped; unchecked lines stay done")
                results["stopped"] = True
                break
            retry = self._judge_clips(results)
            unrendered = {uid: why for uid, why in results["retry_errors"].items() if uid not in stopped}
            if unrendered:
                stopped.update(unrendered)
                log(f"Clip check: {len(unrendered)} line(s) could not be rendered again and keep the clip that "
                    f"failed{self.row_numbers()(unrendered)}: {next(iter(unrendered.values()))}")
            if not retry or n > passes:
                break
            if cancel_check and cancel_check():
                results["stopped"] = True
                break
            repeated = []
            for uid, clip in retry.items():
                found = results["checks"].failed[clip]
                defect = found["kind"], found["heard"] if found["at"] is None else found["at"]
                if uid not in stopped and last_defect.get(uid) == defect:
                    repeated.append(uid)
                last_defect[uid] = defect
            stopped.update(repeated)
            if repeated:
                log(f"Clip check: {len(repeated)} line(s) failed the same way twice and are not rendered again "
                    f"(listen to them on Recording){self.row_numbers()(repeated)}")
            failed = [uid for uid in retry if uid not in stopped]
            if not failed:
                break
            log(f"Clip check retry {n}/{passes}: {len(failed)} line(s) fail the clip check"
                + (", rendering them in halves" if n == passes else ""))
            again = self.new_results(results["checks"])
            try:
                self.generate_chunks_batch(failed, batch_size, progress_callback, cancel_check=cancel_check, attempt=n,
                                           split_parts=n == passes, results=again, retry_of=retry)
            finally:
                # A line that got no new clip counts by the one that failed, also when another render gave it a newer one.
                results["clips"].update(again["clips"])
                results["retry_errors"].update(again["failed"])
                results["invalidated"].update((uid, why) for uid, why in again["invalidated"].items() if why != NEWER_CLIP)
                results["attempts"] += again["attempts"]
            results["stopped"] |= bool(again["cancelled"])


def invalidated_texts(results, row_numbers):
    """One text for each reason why lines are "invalidated" at the end of a render; row_numbers:
    ProjectManager.row_numbers()."""
    by_reason = collections.defaultdict(list)
    for uid, why in results["invalidated"].items():
        by_reason[why].append(uid)
    return [f"{len(by_reason[why])} line(s) have no current clip of this render, because meanwhile {why}"
            f"{row_numbers(by_reason[why])}" for why in INVALIDATED_REASONS if why in by_reason]


def _join_parts(parts, path):
    """Make the WAV files `parts` that an engine wrote one at `path`, in their order, PART_JOIN_PAUSE_MS apart. Returns
    where the clip is: a single part stays where it is. Raises when one is missing or has no sound: its words would be
    missing."""
    for part in parts:
        if not os.path.exists(part) or os.path.getsize(part) == 0:
            raise RuntimeError("The engine wrote no audio file for this line")
        if sf.info(part).frames == 0:
            raise RuntimeError("Generated audio has 0 duration")
    if len(parts) == 1:
        return parts[0]
    sounds = [sf.read(part, dtype="float32") for part in parts]
    rate = sounds[0][1]
    if any(sr != rate for _, sr in sounds):
        raise ValueError("the parts of the line have different sample rates")
    gap = np.zeros(rate * PART_JOIN_PAUSE_MS // 1000, dtype=np.float32)
    sf.write(path, np.concatenate([piece for audio, _ in sounds for piece in (gap, audio)][1:]), rate)
    return path


def _remove_unless_in_use(path):
    try:
        os.remove(path)
    except OSError:
        pass


def throughput_text(results):
    """Measured render speed of a generate_chunks_* result, for the task log."""
    audio, wall = results.get("audio_seconds", 0.0), results.get("wall_seconds", 0.0)
    rate = audio / wall if wall > 0 else 0.0
    return f"{audio / 60:.1f} min of audio in {wall / 60:.1f} min ({rate:.2f}x real-time)"


def _write_silence(soundfile, frames, block=48000):
    """Write `frames` zero samples to an open mono int16 SoundFile, in blocks."""
    zeros = np.zeros(block, dtype=np.int16)
    while frames > 0:
        n = min(frames, block)
        soundfile.write(zeros[:n])
        frames -= n


def _check_length(path, seconds, tolerance, folder, cancel_check=None):
    """Decode the audio of a finished file to its end; raises ExportBlocked when that fails or it is not as long as the
    timeline. CLAUDE CODE: The length in the header of a file (ffprobe) is that of the whole book also when half of the
    file is missing."""
    report = os.path.join(folder, "decoded.txt")
    _run_ffmpeg(["-xerror", "-i", path, "-map", "0:a:0", "-f", "null", "-progress", report, "-"], cancel_check)
    with open(report, encoding="utf-8") as f:
        times = re.findall(r"^out_time_us=(\d+)", f.read(), re.MULTILINE)
    decoded = int(times[-1]) / 1e6 if times else 0.0
    if abs(decoded - seconds) > tolerance:
        raise ExportBlocked(f"The new file is damaged: it plays for {decoded:.1f} s, the book for {seconds:.1f} s")


def _stop_if_cancelled(cancel_check):
    if cancel_check and cancel_check():
        raise JobCancelled


def _check_tracks(path, count, frames, cancel_check=None):
    """Decode a finished Audacity zip to its end; raises ExportBlocked unless it has `count` tracks of `frames`.
    CLAUDE CODE: Each part of a FLAC file has a checksum, so a changed byte is an error too."""
    try:
        with zipfile.ZipFile(path) as zf:
            tracks = [name for name in zf.namelist() if name.endswith(".flac")]
            for name in tracks:
                read = 0
                with zf.open(name) as f, sf.SoundFile(f) as track:
                    while decoded := len(track.read(1 << 20, dtype="int16")):
                        _stop_if_cancelled(cancel_check)
                        read += decoded
                if read != frames:
                    raise ExportBlocked(f"The new file is damaged: its track {name} is not as long as the book")
    except (zipfile.BadZipFile, sf.LibsndfileError, EOFError) as e:
        raise ExportBlocked(f"The new file is damaged: {e}") from e
    if len(tracks) != count:
        raise ExportBlocked(f"The new file is damaged: it has {len(tracks)} tracks for {count} speakers")


def _run_ffmpeg(args, cancel_check=None):
    """Run ffmpeg with `args` (overwriting outputs); raises ExportBlocked on failure and
    JobCancelled, with ffmpeg stopped, when cancel_check() is true."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + args
    try:
        process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise ExportBlocked("ffmpeg was not found on PATH")
    with process:
        deadline = time.monotonic() + 3600
        while True:
            try:
                _, errors = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                cancelled = cancel_check and cancel_check()
                if cancelled or time.monotonic() > deadline:
                    process.kill()
                    process.communicate()
                    raise JobCancelled if cancelled else ExportBlocked("FFmpeg did not finish within an hour")
    if process.returncode != 0:
        print(f"FFmpeg stderr: {errors[-500:]}")
        raise ExportBlocked(f"FFmpeg failed (exit {process.returncode})")
