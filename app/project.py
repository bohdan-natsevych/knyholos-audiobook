import os
import json
import random
import subprocess
import threading
import zipfile
import re
import time
import uuid
import hashlib
import logging
import tempfile
from datetime import datetime
import numpy as np
import soundfile as sf
import clip_check
import config_store
import drama3_tts
import failed_parts
import paths
import routing
import script_check
import text_integrity
import voice_assets
from utils import (MissingBookError, ProjectFileError, atomic_json_write, get_speaker, load_speaker_lines,
                   lines_lock, project_book, read_book, read_json_list, read_json_object, read_narration,
                   replace_with_retries, save_narration, source_id)
from book_structure import HEADING, SCENE_BREAK
from jobs import JobCancelled, JobRegistry
from tts import TTSEngine, sanitize_filename
from pydub import AudioSegment

MAX_CHUNK_CHARS = 500
# CLAUDE CODE: Shortest chunk text limit, however much an engine adds to the text.
MIN_CHUNK_CHARS = 50
# CLAUDE CODE: Silence between the two halves of a line rendered in halves (last clip check retry).
HALF_JOIN_PAUSE_MS = 300
# CLAUDE CODE: A half cut at a space ends with a word of at least this many letters when it can:
# shorter words (и, к, of, the) belong to the next phrase, and a half ending in one made Drama 3
# add a junk word to finish it.
HALF_CUT_WORD_LETTERS = 4

# Voice config fields that change how a clip sounds; part of each clip's render signature.
_VOICE_SIGNATURE_FIELDS = ("type", "voice", "character_style", "default_style", "ref_audio",
                           "ref_text", "adapter_id", "adapter_path")


def _is_structural_text(text):
    """Check if text is a title, chapter heading, dedication, or other structural fragment."""
    stripped = text.strip()
    if not stripped:
        return True
    # Very short and not a full sentence (no sentence-ending punctuation)
    if len(stripped) < 80 and not stripped[-1] in '.!?':
        return True
    return False


# Places to cut a line, best first: sentence ends, clause punctuation, spaces.
_CUT_PATTERNS = (r"[.!?…][\"'»”)]*\s", r"[,;:–—]\s", r"\s")


def split_long_text(text, max_chars=MAX_CHUNK_CHARS):
    """Split `text` into pieces of at most max_chars, preferring sentence ends,
    then clause punctuation, then spaces. Text without any of them is cut hard."""
    text = text.strip()
    pieces = []
    while len(text) > max_chars:
        window = text[:max_chars + 1]
        cut = -1
        for pattern in _CUT_PATTERNS:
            matches = list(re.finditer(pattern, window))
            if matches:
                cut = matches[-1].end()
                break
        if cut <= 0:
            cut = max_chars
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return pieces


def split_in_two(text):
    """`text` as two pieces, cut at the sentence end nearest its middle, else at
    clause punctuation, else at a space after a word of HALF_CUT_WORD_LETTERS
    letters (each only in the middle half of the text), else at any space nearest
    the middle; [text] when there is no place to cut."""
    text = text.strip()
    middle = len(text) / 2

    def in_middle(cut):
        return len(text) / 4 <= cut <= len(text) * 3 / 4

    def after_long_word(cut):
        return sum(ch.isalpha() for ch in text[:cut].split()[-1]) >= HALF_CUT_WORD_LETTERS

    for n, pattern in enumerate(_CUT_PATTERNS):
        cuts = [m.end() for m in re.finditer(pattern, text) if 0 < m.end() < len(text)]
        if n < len(_CUT_PATTERNS) - 1:
            cuts = [c for c in cuts if in_middle(c)]
        else:
            cuts = [c for c in cuts if in_middle(c) and after_long_word(c)] or cuts
        if cuts:
            cut = min(cuts, key=lambda c: abs(c - middle))
            return [text[:cut].strip(), text[cut:].strip()]
    return [text]


def check_failed(chunk):
    """True for a line whose clip failed the clip check and was not accepted."""
    return chunk.get("status") == "error" and (chunk.get("check") or {}).get("ok") is False


def _make_chunk(speaker, text, instruct, pause_after=None):
    """Build a chunk dict, omitting pause_after when None for clean JSON."""
    chunk = {"speaker": speaker, "text": text, "instruct": instruct}
    if pause_after is not None:
        chunk["pause_after"] = pause_after
    return chunk


def group_into_chunks(script_entries, max_chars=MAX_CHUNK_CHARS, text_limit=None):
    """Group consecutive entries by same speaker into chunks up to max_chars.

    `text_limit(speaker, instruct)`, when given, caps a chunk's text further (at
    least MIN_CHUNK_CHARS): what the TTS input allows beside what the engine adds.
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
            chunks.append(heading)
            continue

        speaker = get_speaker(entry)
        instruct = entry.get("instruct", "")
        limit = max_chars if text_limit is None else max(MIN_CHUNK_CHARS, min(max_chars, text_limit(speaker, instruct)))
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
    speaker is resolved once and each reference file read once, so make a new one for every pass."""

    def __init__(self, voice_config, config):
        self._voice_config, self._config = voice_config, config
        self._voices = {}       # {speaker: (canonical speaker, Route), or why it has none}
        self._file_stats = {}   # {path: [mtime, size], or None for a missing file}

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
        """Hash of everything that decides how the line's clip sounds: its text, instruct and
        canonical speaker, that speaker's voice settings and reference files, and the engine, model
        and language of its route. Raises RouteError."""
        canonical, route = self.voice(chunk)
        voice = self._voice_config[canonical]
        # CLAUDE CODE: Hashed into every stored render_sig: a renamed key or a changed "mode" makes
        # the clips of all books stale.
        engine = {"mode": "local", "language": route.language, "clone_engine": route.engine,
                  "drama3_model": route.model_id}
        if voice["type"] == "clone":
            engine["clone_instruct_mode"] = self._config["tts"]["clone_instruct_mode"]
        payload = {
            "text": chunk.get("text", ""),
            "instruct": chunk.get("instruct", ""),
            "speaker": canonical,
            "voice": {k: voice.get(k) for k in _VOICE_SIGNATURE_FIELDS},
            "files": {key: self._file_stat(voice[key]) for key in ("ref_audio", "adapter_path") if voice.get(key)},
            "engine": engine,
        }
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def is_current(self, chunk):
        """True when the line's clip is what a render would make now."""
        try:
            return chunk.get("render_sig") == self.signature(chunk)
        except routing.RouteError:
            return False

    def _file_stat(self, path):
        path = paths.data_path(path)
        if path not in self._file_stats:
            try:
                st = os.stat(path)
                self._file_stats[path] = [st.st_mtime_ns, st.st_size]
            except OSError:
                self._file_stats[path] = None
        return self._file_stats[path]


def chunk_text_limit(voice_config, config):
    """CLAUDE CODE: text_limit for group_into_chunks when the engine of clone voices has a
    limit (Route.max_input_chars): the longest text whose Drama 3 input
    (drama3_tts.compose_input: the line's direction, and the voice's traits under
    line_and_traits) fits it, so each line is one generation pass. Speakers without a voice
    yet count as clone voices (persona voices are). None for an engine without a limit."""
    limit = routing.clone_route(config).max_input_chars
    if limit is None:
        return None
    mode = config["tts"]["clone_instruct_mode"]
    lines = _LineRoutes(voice_config, config)

    def text_limit(speaker, instruct):
        try:
            if lines.voice({"speaker": speaker})[1].max_input_chars is None:
                return MAX_CHUNK_CHARS * 100
        except routing.RouteError:
            pass
        try:
            voice = voice_config.get(routing.canonical_speaker(speaker, voice_config)) or {}
        except routing.RouteError:
            voice = {}
        direction = "" if mode == "reference_only" else instruct
        traits = (voice.get("character_style") or voice.get("default_style") or "") \
            if mode == "line_and_traits" else ""
        return limit - len(drama3_tts.compose_input("", direction, traits))
    return text_limit


def _grouped(entries, voice_config, config):
    """The script's `entries` as the Editor groups them into lines."""
    return group_into_chunks(entries, max_chars=config["tts"]["max_chunk_chars"],
                             text_limit=chunk_text_limit(voice_config, config))


def editor_lines(root_dir, config):
    """[{"speaker", "text"}] of the Editor's lines; before the Editor was opened, of the lines that the script
    becomes then. Writes nothing. Raises ProjectFileError for a file that cannot be used."""
    lines = load_speaker_lines(root_dir)
    try:
        if not lines or read_json_list(os.path.join(root_dir, "chunks.json")):
            return lines
    except FileNotFoundError:
        pass
    entries = read_json_list(os.path.join(root_dir, "annotated_script.json"))
    voice_config = read_json_object(os.path.join(root_dir, "voice_config.json"))
    return [{"speaker": row["speaker"], "text": row["text"]} for row in _grouped(entries, voice_config, config)]


class ExportBlocked(Exception):
    """Some spoken chunks have no matching, decodable audio."""


class LineGone(Exception):
    """No line has the uid that a request names: it was deleted, or its script was replaced."""

    def __init__(self):
        super().__init__("This line is no longer in the script, so nothing was changed. Load the lines again.")


# CLAUDE CODE: Part of chunks_tag: code changes take effect only with a restart.
_PROCESS_TAG = uuid.uuid4().hex
# CLAUDE CODE: Longest time a clip check result waits in memory for a chunks.json write.
CHECK_RESULT_SAVE_SECONDS = 60
# CLAUDE CODE: How many recently sent chunk lists chunk_list_changes can diff against
# (one per Editor tab is enough; a tab further behind gets the whole list).
CHUNK_LISTS_KEPT = 8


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
    def __init__(self, root_dir):
        self.root_dir = root_dir
        self.jobs = JobRegistry()
        self.script_path = os.path.join(root_dir, "annotated_script.json")
        self.chunks_path = os.path.join(root_dir, "chunks.json")
        self.voicelines_dir = os.path.join(root_dir, "voicelines")
        self.voice_config_path = os.path.join(root_dir, "voice_config.json")
        self.text_check_path = os.path.join(root_dir, text_integrity.CHECK_FILE)
        self.config_path = paths.config_path()

        # Ensure voicelines dir exists
        os.makedirs(self.voicelines_dir, exist_ok=True)

        self.engine = None
        self._engine_lock = threading.Lock()
        self._chunks_lock = _LinesLock(self.chunks_path)
        # CLAUDE CODE: {uid: chunk fields} of clips stored as soon as the engine rendered
        # them, written to chunks.json with the rest of their batch (guarded by _chunks_lock).
        self._unsaved_clips = {}
        # CLAUDE CODE: The uid of each line that generate_chunk_audio is rendering, once per render.
        self._rendering = []
        # CLAUDE CODE: Check results for clips already in chunks.json: {uid: [job, ok, heard,
        # error, reason, reported]}. _read_chunks applies them to every read, so readers see them at
        # once; the file gets them with its next write, at the latest CHECK_RESULT_SAVE_SECONDS
        # after the first one (save_check_results), instead of a ~5 MB write per result. Results
        # lost in a crash leave their lines "checking", and resume_interrupted_checks checks them again.
        self._unsaved_checks = {}
        # CLAUDE CODE: {uid: chunk fields} of the lines whose render ended while chunks.json could not be
        # written. They reach readers and the file as _unsaved_checks do; in the file such a line is
        # "generating" until then.
        self._unsaved_ends = {}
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
        # CLAUDE CODE: Whisper checks of rendered clips (clip_check.py), on a background thread.
        self._check_job_running = None   # the job of the clips that wait for their check
        # CLAUDE CODE: Marks the clip checks of the batch render or Check Clips that runs, new for each.
        # These two never run at the same time (jobs.conflicts).
        self._batch = None
        self.clip_checker = clip_check.ClipChecker(self._apply_check_result, on_busy=self._checks_busy)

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
    # CLAUDE CODE: A rendered clip of a line with at least clip_check.MIN_WORDS
    # words is "checking" until Whisper has checked it (its ending or the whole line: Route.check): then "done", or
    # "error" with chunk["check"]["ok"] False and ["reason"]. chunk["check"] records the result
    # for the clip at chunk["check"]["audio"]; "accepted" marks a failed clip the
    # user kept. tts.check_clips (default on) turns the checks off.

    @staticmethod
    def _checks_enabled(config):
        return config["tts"]["check_clips"]

    def _clip_fields(self, text, audio_path, render_sig, config):
        """Chunk fields for a freshly rendered clip and whether it must be checked.

        CLAUDE CODE: clip_version is new for every rendered clip (a re-render keeps the
        file name); the Editor puts it in the audio URL so the browser fetches a clip
        again only after it was re-rendered."""
        check = self._checks_enabled(config) and clip_check.needs_check(text)
        return {"status": "checking" if check else "done", "audio_path": audio_path, "error": None,
                "render_sig": render_sig, "check": None, "clip_version": uuid.uuid4().hex[:12]}, check

    @staticmethod
    def _check_job(chunk, route):
        """The line's clip, rendered by `route`, as _submit_checks takes it."""
        return {"uid": chunk["uid"], "audio_path": chunk["audio_path"], "render_sig": chunk.get("render_sig"),
                "clip_version": chunk.get("clip_version"), "text": chunk.get("text", ""),
                "language": route.language, "whole": route.check == "whole_line"}

    def _submit_checks(self, jobs, config, batch=None):
        """Queue clips (_check_job) for the clip check; `batch` is _batch for those that belong to it."""
        for job in jobs:
            self.clip_checker.submit({**job, "batch": batch, "threads": config["tts"]["check_threads"],
                                      "path": os.path.join(self.root_dir, job["audio_path"])})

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

    def _release_unchecked(self, jobs):
        """Lines whose check was dropped go back to done, unchecked."""
        for job in jobs:
            self._apply_check_result(job, None, "", None)

    def _apply_check_result(self, job, ok, heard, error, reason=""):
        """Store a check result on its line, unless the line was edited or re-rendered meanwhile;
        `ok` None without an error is a check that was dropped.
        A clip whose batch is still rendering gets it in its batch's fields (_unsaved_clips),
        any other in _unsaved_checks."""
        with self._chunks_lock.in_process():
            unsaved = self._unsaved_clips.get(job["uid"])
            if unsaved is not None:
                if self._is_checked_clip(unsaved, job):
                    self._set_check_result(unsaved, job, ok, heard, error, reason, f"line {job['uid']}")
                return
            if not os.path.exists(self.chunks_path):
                return
            self._unsaved_checks[job["uid"]] = [job, ok, heard, error, reason, False]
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

    def _end_renders(self, updates, unsaved=()):
        """_update_chunks_by_uid for lines whose render has ended: while chunks.json cannot be
        written, their fields wait in _unsaved_ends."""
        try:
            return self._update_chunks_by_uid(updates, unsaved)
        except OSError as e:
            print(f"The ends of {len(updates) + len(unsaved)} render(s) are not saved yet: {e}")
            with self._chunks_lock.in_process():
                clips = {uid: self._unsaved_clips.pop(uid) for uid in unsaved if uid in self._unsaved_clips}
                self._unsaved_ends.update({**updates, **clips})
                self._unsaved_version += 1
                self._save_later()
            return set()

    def _merge_unsaved(self, chunks):
        """Apply _unsaved_ends and _unsaved_checks to `chunks` (just read from chunks.json); caller
        holds _chunks_lock."""
        by_uid = {c.get("uid"): c for c in chunks}
        for uid, fields in self._unsaved_ends.items():
            if uid in by_uid and by_uid[uid].get("status") == "generating":
                by_uid[uid].update(fields)
        for uid, entry in self._unsaved_checks.items():
            job, ok, heard, error, reason, reported = entry
            chunk = by_uid.get(uid)
            if chunk is None or not self._is_checked_clip(chunk, job):
                continue
            line = f"line #{chunk.get('id', 0) + 1} ({chunk.get('speaker', '')})"
            self._set_check_result(chunk, job, ok, heard, error, reason, line, report=not reported)
            entry[5] = True

    def save_check_results(self):
        """Write what waits in memory (_unsaved_checks, _unsaved_ends) to chunks.json now:
        call it before the file is copied. An unreadable chunks.json has no lines to write
        them to; they stay in memory in case the file is repaired."""
        with self._chunks_lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            if (self._unsaved_checks or self._unsaved_ends) and os.path.exists(self.chunks_path):
                try:
                    atomic_json_write(self._read_chunks(), self.chunks_path)
                except ProjectFileError as e:
                    print(f"Clip check results are not saved: {e}")
                    return
                except OSError:
                    self._save_later()
                    raise
            self._unsaved_checks.clear()
            self._unsaved_ends.clear()

    @staticmethod
    def _is_checked_clip(fields, job):
        """True when `fields` (a chunk) still wait for the check of the clip `job` heard.
        CLAUDE CODE: A re-render keeps the file name and, for an unchanged line,
        the render_sig; only clip_version tells the checked clip from a newer one."""
        return (fields.get("status") == "checking"
                and fields.get("audio_path") == job["audio_path"]
                and fields.get("render_sig") == job["render_sig"]
                and fields.get("clip_version") == job["clip_version"])

    @staticmethod
    def _set_check_result(fields, job, ok, heard, error, reason, line, report=True):
        if error is not None:
            # A check that cannot run (e.g. Whisper fails to load) leaves the clip unchecked.
            if report:
                print(f"Clip check could not run for {line}: {error}")
            fields["status"] = "done"
            fields["check"] = {"audio": job["audio_path"], "error": error}
        elif ok is None:
            fields["status"] = "done"
        else:
            fields["status"] = "done" if ok else "error"
            fields["check"] = {"audio": job["audio_path"], "ok": bool(ok), "heard": heard}
            if not ok:
                fields["check"]["reason"] = reason or "ends early"
                if report:
                    print(f"Clip check: {line} {fields['check']['reason']}; heard '...{heard[-80:]}'")

    def resume_interrupted_checks(self):
        """Queue the check again for lines an earlier run of the app left "checking"
        (the check queue lives only in memory). With checks off, or when the voice of a line has no
        route now, they become "done"; while the settings they need cannot be read, they wait
        (_waiting_checks). Raises ConfigError for a config.json that cannot be used.
        Call at startup and after an open, before anything is rendered. Returns the number queued."""
        if not os.path.exists(self.chunks_path):
            return 0
        with self._chunks_lock:
            self._waiting_checks = {c["uid"]: c.get("clip_version") for c in self._read_chunks()
                                    if c.get("status") == "checking"}
        return self._resume_waiting_checks()

    def _resume_waiting_checks(self):
        """resume_interrupted_checks for the clips in _waiting_checks that still wait."""
        config = self._load_config()
        with self._chunks_lock:
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else []
            waiting, self._waiting_checks = self._waiting_checks, {}
            stuck = [c for c in chunks if c.get("status") == "checking" and c["uid"] in waiting
                     and c.get("clip_version") == waiting[c["uid"]]]
            jobs = self._interrupted_check_jobs(stuck, config) if stuck else []
            if any(c["status"] == "done" for c in stuck):
                try:
                    atomic_json_write(chunks, self.chunks_path)
                except OSError:
                    self._waiting_checks = waiting
                    raise
        self._submit_checks(jobs, config)
        return len(jobs)

    def _interrupted_check_jobs(self, chunks, config):
        """The checks of these "checking" lines, which nothing waits for any more. A line that is not
        checked becomes "done": refresh_stale judges its clip. Caller holds _chunks_lock.
        CLAUDE CODE: Only the voice says what a check hears, unless all voices are checked alike:
        with a voice_config.json that cannot be used the lines wait in _waiting_checks."""
        if not self._checks_enabled(config):
            for chunk in chunks:
                chunk["status"] = "done"
            return []
        try:
            lines = _LineRoutes(self._load_voice_config(), config)
        except (ProjectFileError, OSError) as e:
            if routing.common_check(config):
                return [self._check_job(chunk, routing.clone_route(config)) for chunk in chunks]
            self._waiting_checks.update((c["uid"], c.get("clip_version")) for c in chunks)
            print(f"{len(chunks)} clip check(s) wait for the voice settings: {e}")
            return []
        jobs = []
        for chunk in chunks:
            try:
                jobs.append(self._check_job(chunk, lines.voice(chunk)[1]))
            except routing.RouteError:
                chunk["status"] = "done"
        return jobs

    def reset_interrupted_renders(self):
        """Lines an earlier run of the app left "generating" go back to pending. Call it as
        resume_interrupted_checks. Returns their number."""
        if not os.path.exists(self.chunks_path):
            return 0
        with self._chunks_lock:
            chunks = self._read_chunks()
            stuck = [c for c in chunks if c.get("status") == "generating"]
            for chunk in stuck:
                chunk["status"] = "pending"
            if stuck:
                atomic_json_write(chunks, self.chunks_path)
        return len(stuck)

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
            self._waiting_checks = {}
        with self._sent_chunk_lists_lock:
            self._sent_chunk_lists.clear()
        # CLAUDE CODE: The opened project has its own config.json.
        self.reset_engine()

    def _wait_for_checks(self, cancel_check):
        """Wait for queued clip checks; on cancel drop those of _batch that have not begun. False when
        cancelled, here or by the cancel of the checks' own job."""
        checks = self._check_job_running
        cancelled_before = checks is None or checks.cancel.is_set()
        if self.clip_checker.wait(cancel_check):
            return cancelled_before or not checks.cancel.is_set()
        self._release_unchecked(self.clip_checker.drop_pending(lambda job: job["batch"] is self._batch))
        return False

    def accept_clip(self, uid):
        """Keep the clip of a line that failed the clip check (Whisper misheard it).
        Returns (chunk, error message). Raises LineGone."""
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            chunk = chunks[index]
            if not check_failed(chunk):
                return None, "This line has no failed clip check"
            path = chunk.get("audio_path")
            if not path or not os.path.exists(os.path.join(self.root_dir, path)):
                return None, "The line's audio file is missing"
            chunk["status"] = "done"
            chunk["error"] = None
            chunk["check"]["accepted"] = True
            atomic_json_write(chunks, self.chunks_path)
            return chunk, None

    def speaker_checks(self):
        """speaker_checks.check_lines flags of the Editor's lines, each with the line's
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
        """The comparison of the whole book with the lines the app would read (the Editor's, else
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
        """Approve the discrepancies `ids` of the Editor's lines as they are now, with `note`;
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
            discrepancies.append({**d, "approved": approved, "note": approval["note"] if approved else ""})
        lost = text_integrity.fallback_lines(lines)
        return {**{key: check[key] for key in ("source_id", "lines_digest", "checked_at", "seconds")},
                "discrepancies": discrepancies, "unresolved": sum(not d["approved"] for d in discrepancies),
                "fallback_lines": len(lost), "fallback_rows": [line["uid"] for line in lost if line.get("uid")]}

    def fallback_rows(self):
        """The "fallback_rows" of text_check for the Editor's rows, without the comparison."""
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
            atomic_json_write(chunks, self.chunks_path)
            return chunk

    def relabel_speaker(self, old, new):
        """Give every line labelled `old` the label `new`; returns how many changed.
        Failed lines become pending; done lines stay done until refresh_stale finds their
        clip's voice changed (another label of the same voice keeps the clip). The one narrator
        of a book is still known under the new label (utils.read_narration)."""
        old, new = old.strip(), new.strip()
        if not new or new == old:
            raise ValueError("The new label must differ from the old one and not be empty")
        with self._chunks_lock:
            if not os.path.exists(self.chunks_path):
                return 0
            chunks, narration = self._read_chunks(), read_narration(self.root_dir)
            changed = [c for c in chunks if c["speaker"] == old]
            for chunk in changed:
                chunk["speaker"] = new
                chunk.pop("speaker_ok", None)
                if chunk.get("status") == "error":
                    chunk["status"] = "pending"
                    chunk.pop("error", None)
            if changed:
                atomic_json_write(chunks, self.chunks_path)
                if (narration["mode"] == "single" or narration.get("unreviewed")) \
                        and old == narration.get("relabelled", narration["narrator"]):
                    save_narration(self.root_dir, **{**narration, "relabelled": new})
            return len(changed)

    def clip_review(self, uid):
        """The clip check result of a line with its words compared to what was heard.
        Returns (review, error message). Raises LineGone."""
        index, chunk = self.line(uid)
        check = chunk.get("check") or {}
        if "heard" not in check:
            return None, "This line has no clip check result"
        line, heard = clip_check.compare_words(chunk.get("text", ""), check["heard"], self._load_config()["language"])
        return {"id": index, "speaker": chunk.get("speaker"), "status": chunk.get("status"),
                "audio_path": chunk.get("audio_path"), "clip_version": chunk.get("clip_version"),
                "ok": check.get("ok"), "accepted": bool(check.get("accepted")),
                "can_accept": check_failed(chunk), "line": line, "heard": heard}, None

    def check_existing_clips(self, indices=None, cancel_check=None):
        """Check up-to-date clips that have no check result yet (all, or those of `indices`).

        Lines that fail the check become "error"; Render Pending re-renders
        them. Returns {"checked": count, "failed": [row ids], "stopped": whether cancel_check()
        left clips unchecked}.
        """
        config = self._load_config()
        lines = _LineRoutes(self._load_voice_config(), config)
        if not self.refresh_stale():
            return {"checked": 0, "failed": [], "stopped": False}
        wanted = None if indices is None else set(indices)
        jobs, self._batch = [], object()
        with self._chunks_lock:
            # CLAUDE CODE: Taken before the lines: a check that ends in between has its result on its line.
            waiting = {(job["uid"], job["clip_version"]) for job in self.clip_checker.jobs()}
            chunks = self._read_chunks()
            for chunk in chunks:
                path = chunk.get("audio_path")
                check = chunk.get("check") or {}
                if ((wanted is not None and chunk.get("id") not in wanted)
                        or chunk.get("status") not in ("done", "checking")
                        or not path or not os.path.exists(os.path.join(self.root_dir, path))
                        or not clip_check.needs_check(chunk.get("text", ""))
                        or (chunk["uid"], chunk.get("clip_version")) in waiting
                        or (check.get("audio") == path and "ok" in check)):
                    continue
                try:
                    jobs.append(self._check_job(chunk, lines.voice(chunk)[1]))
                except routing.RouteError:
                    continue   # its voice changed since refresh_stale
                chunk["status"] = "checking"
            if jobs:
                atomic_json_write(chunks, self.chunks_path)
                for job in jobs:
                    self._unsaved_checks.pop(job["uid"], None)    # of an earlier check of this clip
        print(f"Checking {len(jobs)} clip(s) with speech recognition...")
        self._submit_checks(jobs, config, self._batch)
        stopped = not self._wait_for_checks(cancel_check)
        uids = {job["uid"] for job in jobs}
        failed = [c["id"] for c in self.load_chunks() if c["uid"] in uids and check_failed(c)]
        return {"checked": len(jobs), "failed": failed, "stopped": stopped}

    def voices_revision(self):
        """voice_assets.voices_revision of the saved voices."""
        return voice_assets.voices_revision(self._load_voice_config())

    def _load_voice_config(self):
        """The voice settings; {} when there are none. Raises ProjectFileError for a damaged file."""
        return read_json_object(self.voice_config_path)

    def _read_chunks(self):
        chunks = read_json_list(self.chunks_path)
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
        return chunks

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
            atomic_json_write(self._numbered(rows), self.chunks_path)
        return rows, put

    def save_chunks(self, chunks):
        with self._chunks_lock:
            atomic_json_write(chunks, self.chunks_path)

    def _update_chunks_by_uid(self, updates, unsaved=()):
        """Apply {uid: fields} to chunks.json in one locked read-modify-write, together
        with the _unsaved_clips of the uids in `unsaved` (with the check results that
        arrived meanwhile).

        Chunks are found by uid, so rows inserted or deleted meanwhile do not
        receive another row's result. Returns the uids that no longer exist.
        """
        with self._chunks_lock:
            clips = {uid: self._unsaved_clips[uid] for uid in unsaved if uid in self._unsaved_clips}
            updates = {**updates, **clips}
            if not os.path.exists(self.chunks_path):
                for uid in clips:
                    del self._unsaved_clips[uid]
                return set(updates)
            chunks = self._read_chunks()
            by_uid = {c["uid"]: c for c in chunks}
            missing = set()
            for uid, fields in updates.items():
                if uid in by_uid:
                    by_uid[uid].update(fields)
                else:
                    missing.add(uid)
            atomic_json_write(chunks, self.chunks_path)
            for uid in clips:
                del self._unsaved_clips[uid]
            for uid, fields in updates.items():
                if fields.get("status") == "generating":
                    self._unsaved_ends.pop(uid, None)    # the end of an earlier render
            return missing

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

            atomic_json_write(chunks, self.chunks_path)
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

            atomic_json_write(chunks, self.chunks_path)
            return deleted, after_uid, chunks

    def restore_chunk(self, after_uid, chunk_data):
        """Put a deleted line back after the line `after_uid`, or before the first one (None). Returns the new list.
        Raises LineGone when that line is gone, or no line is left.

        CLAUDE CODE: The render or clip check that a line waits for may have ended while the
        line was deleted: it comes back pending, or its clip is checked again."""
        checks, config = [], None
        with self._chunks_lock:
            if after_uid is not None:
                chunks, before = self._find_line(after_uid)
            elif os.path.exists(self.chunks_path):
                chunks, before = self._read_chunks(), -1
            else:
                raise LineGone

            chunk_data = {**chunk_data, "speaker": get_speaker(chunk_data)}
            if not chunk_data.get("uid") or any(c["uid"] == chunk_data["uid"] for c in chunks):
                chunk_data["uid"] = _new_uid()
            if chunk_data.get("status") == "generating":
                chunk_data["status"] = "pending"
            elif chunk_data.get("status") == "checking":
                config = self._load_config()
                checks = self._interrupted_check_jobs([chunk_data], config)
            chunks.insert(before + 1, chunk_data)

            # Re-number all IDs
            for i, chunk in enumerate(chunks):
                chunk["id"] = i

            atomic_json_write(chunks, self.chunks_path)
        if checks:
            self._submit_checks(checks, config)
        return chunks

    def update_chunk(self, uid, data):
        """Change these fields of the line `uid`. Returns the line. Raises LineGone."""
        with self._chunks_lock:
            chunks, index = self._find_line(uid)
            chunk = chunks[index]
            if "speaker" in data:
                data = {**data, "speaker": get_speaker(data)}
            content_changed = any(key in data and data[key] != chunk.get(key)
                                  for key in ("text", "instruct", "speaker"))
            # CLAUDE CODE: "Speaker is fine" was said about this speaker and text.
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

            atomic_json_write(chunks, self.chunks_path)
            return chunk

    # --- Render provenance ---------------------------------------------------

    def render_signature(self, chunk, voice_config, config):
        """_LineRoutes.signature of one line. Raises RouteError when nothing renders it."""
        return _LineRoutes(voice_config, config).signature(chunk)

    def route_errors(self, speakers=None, config=None):
        """{speaker: reason} of those of `speakers` (default: of all lines) that nothing renders, for
        `config` (default: the settings)."""
        return {speaker: route.reason for speaker, route in self.routes(speakers, config).items()
                if isinstance(route, routing.RouteError)}

    def routes(self, speakers=None, config=None):
        """{speaker: its routing.Route or the RouteError}, for the arguments of route_errors. Lines with
        text but no speaker are those of routing.NO_SPEAKER."""
        if speakers is None:
            speakers = {line["speaker"] for line in load_speaker_lines(self.root_dir)
                        if line["speaker"] or line["text"].strip()}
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
        """CLAUDE CODE: Status of a line whose text, instruct or speaker was just edited:
        "pending", unless its clip was rendered from exactly this content (the edit was
        undone); then the clip's own status: "error" while its clip check failed and was
        not accepted, else "done". The old audio stays until the line is re-rendered."""
        path = chunk.get("audio_path")
        if (not path or not chunk.get("render_sig")
                or not os.path.exists(os.path.join(self.root_dir, path))
                or not _LineRoutes(self._load_voice_config(), self._load_config()).is_current(chunk)):
            return "pending"
        check = chunk.get("check") or {}
        return "error" if check.get("ok") is False and not check.get("accepted") else "done"

    def refresh_stale(self):
        """Mark done chunks whose clip no longer matches their current text,
        voice or route as pending (the old audio stays until re-rendered).
        Returns the chunk list."""
        if not os.path.exists(self.chunks_path):
            return self.load_chunks()
        lines = _LineRoutes(self._load_voice_config(), self._load_config())
        if self._waiting_checks:
            self._resume_waiting_checks()   # both files can be read again
        with self._chunks_lock:
            # CLAUDE CODE: A script or review process may have removed the file since.
            chunks = self._read_chunks() if os.path.exists(self.chunks_path) else None
            if chunks is None:
                return self._build_chunks()
            changed = False
            for chunk in chunks:
                if chunk.get("status") == "done" and not lines.is_current(chunk):
                    chunk["status"] = "pending"
                    changed = True
            if changed:
                atomic_json_write(chunks, self.chunks_path)
            return chunks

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
        after = _LineRoutes(voice_config, new_config)
        try:
            now = _LineRoutes(voice_config, self._load_config())
        except config_store.ConfigError as e:
            if e.usable is None:
                raise
            now = None
        with self._chunks_lock:
            # CLAUDE CODE: Not _read_chunks, which writes the uids it adds.
            chunks = read_json_list(self.chunks_path)
            self._merge_unsaved(chunks)
        for chunk in chunks:
            path = chunk.get("audio_path")
            if (chunk.get("status") in ("done", "error") and path
                    and os.path.exists(os.path.join(self.root_dir, path))
                    and (now is None or now.is_current(chunk))):
                counts["rendered_lines"] += 1
                if not after.is_current(chunk):
                    counts["stale_lines"] += 1
        return counts

    def chunks_tag(self):
        """CLAUDE CODE: Tag of everything refresh_stale's result depends on: this process's
        code, chunks.json and what is not written to it yet, the script that gives the
        rows while there is no chunks.json, the voice settings and every voice's reference
        files, and config.json, from their file stats. Taken before
        refresh_stale, an equal tag later means an equal result; a file changed in
        between gives the next call another tag."""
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
            for key in ("ref_audio", "adapter_path"):
                path = voice.get(key) if isinstance(voice, dict) else None
                if path:
                    stats.append(stat(paths.data_path(path)))
        stats += [stat(p) for p in (self.chunks_path, self.script_path, self.config_path)]
        payload = json.dumps([_PROCESS_TAG, self._unsaved_version, stats])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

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

    def _store_clip(self, temp_path, uid, speaker):
        """Move a rendered WAV into voicelines/ under the chunk's uid; returns its relative path.

        Clips stay WAV (lossless) and are encoded once, when the book is merged.
        CLAUDE CODE: A clip is only ever replaced: saved projects hard-link it
        (project_store.py), so writing into it would change them too."""
        filename = f"voiceline_{uid}_{sanitize_filename(speaker)}.wav"
        dest = os.path.join(self.voicelines_dir, filename)
        # CLAUDE CODE: 8 tries wait up to 6 s for a player or a clip check to let go of the old clip.
        replace_with_retries(temp_path, dest, max_retries=8)
        return f"voicelines/{filename}"

    def generate_chunk_audio(self, uid, batch=None):
        """Render the line `uid` as it is now, for a batch render with its _batch. Returns (True, its
        clip) or (False, why not)."""
        try:
            voice_config = self._load_voice_config()
            engine, config = self.engine_and_settings()
        except (ProjectFileError, OSError) as e:
            # CLAUDE CODE: The line keeps its status and its clip: nothing is wrong with them.
            print(f"Line {uid} was not rendered: {e}")
            return False, str(e)
        self._rendering.append(uid)
        try:
            with self._chunks_lock:
                chunks, index = self._find_line(uid)
                chunks[index]["status"] = "generating"
                atomic_json_write(chunks, self.chunks_path)
                self._unsaved_ends.pop(uid, None)    # the end of an earlier render
            return self._render_line(index, chunks[index], engine, voice_config, config, batch)
        except LineGone as e:
            print(f"Line {uid} was not rendered: {e}")
            return False, str(e)
        finally:
            self._rendering.remove(uid)

    def _render_line(self, index, chunk, engine, voice_config, config, batch):
        """generate_chunk_audio for a line that is marked "generating"."""
        uid = chunk["uid"]
        try:
            if not engine:
                raise RuntimeError("TTS engine not initialized")
            lines = _LineRoutes(voice_config, config)
            canonical_speaker, route = lines.voice(chunk)
            render_sig = lines.signature(chunk)
            problem = engine.reference_error(canonical_speaker, voice_config)
            if problem:
                raise routing.RouteError(get_speaker(chunk), problem)

            speaker = chunk["speaker"]
            if canonical_speaker != speaker:
                print(f"Resolving alias: '{speaker}' -> '{canonical_speaker}'")
            text = chunk["text"]
            instruct = chunk.get("instruct", "")

            print(f"Generating chunk {index}: speaker={speaker}, instruct='{instruct}', text='{text[:50]}...'")

            # CLAUDE CODE: A name of its own: two jobs can render the same line.
            temp_path = os.path.join(self.root_dir, f"temp_chunk_{uuid.uuid4().hex}.wav")
            try:
                # Pass canonical speaker to the TTS engine so it uses the aliased config
                engine.generate_voice(text, instruct, canonical_speaker, voice_config, temp_path)
                if not os.path.exists(temp_path) or os.path.getsize(temp_path) == 0:
                    raise RuntimeError("Generated audio file is missing or empty")
                if sf.info(temp_path).frames == 0:
                    raise RuntimeError("Generated audio has 0 duration")
                audio_path = self._store_clip(temp_path, uid, canonical_speaker)
            finally:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            fields, check = self._clip_fields(text, audio_path, render_sig, config)
            missing = self._end_renders({uid: fields})
            if missing:
                return False, "Chunk was deleted while it was rendered"
            if check:
                self._submit_checks([self._check_job({**chunk, **fields}, route)], config, batch)
            return True, audio_path

        except Exception as e:
            print(f"Chunk {index} was not rendered: {e}")
            try:
                self._end_renders({uid: self._failed_fields(e)})
            except Exception as update_err:
                print(f"Warning: Failed to update chunk {index} status to error: {update_err}")
            return False, str(e)

    @staticmethod
    def _failed_fields(reason):
        """Chunk fields for a line that could not be rendered; its old clip stays."""
        return {"status": "error", "error": str(reason)}

    @staticmethod
    def _reference_errors(indices, chunks, engine, voice_config, config, cancel_check=None):
        """{index: why its voice's reference clip cannot be rendered with} of the lines `indices`; asks the
        engine once for each voice, before the first line."""
        lines, found, errors = _LineRoutes(voice_config, config), {}, {}
        for idx in indices:
            speaker = get_speaker(chunks[idx])
            try:
                canonical, _ = lines.voice(chunks[idx])
                if canonical not in found:
                    if cancel_check and cancel_check():
                        break
                    found[canonical] = engine.reference_error(canonical, voice_config)
            except routing.RouteError:
                continue    # the render reports it
            except drama3_tts.Drama3NoAnswer:
                break       # each line says it
            if found[canonical]:
                errors[idx] = str(routing.RouteError(speaker, found[canonical]))
        return errors

    # --- Merge and export ----------------------------------------------------

    def _load_pause_defaults(self):
        """Return (pause_between_speakers_ms, pause_same_speaker_ms, pause_scene_break_ms) from config."""
        tts_config = self._load_config()["tts"]
        return (tts_config["pause_between_speakers_ms"], tts_config["pause_same_speaker_ms"],
                tts_config["pause_scene_break_ms"])

    def export_plan(self):
        """(spoken_chunks, problems, lines_digest) for an export.

        Spoken chunks are all chunks with text. A problem is (chunk, reason) for
        a spoken chunk without an up-to-date, existing clip. The digest
        (text_integrity.lines_digest) is that of all chunks.
        """
        chunks = self.refresh_stale()
        spoken = [c for c in chunks if (c.get("text") or "").strip()]
        problems = []
        for chunk in spoken:
            path = chunk.get("audio_path")
            if check_failed(chunk):
                problems.append((chunk, chunk["check"].get("reason") or "ends early"))
            elif chunk.get("status") == "checking":
                problems.append((chunk, "not checked yet"))
            elif chunk.get("status") != "done":
                problems.append((chunk, "out of date" if path and chunk.get("status") == "pending"
                                 else chunk.get("status") or "not rendered"))
            elif not path or not os.path.exists(os.path.join(self.root_dir, path)):
                problems.append((chunk, "audio file missing"))
        return spoken, problems, text_integrity.lines_digest(chunks)

    @staticmethod
    def _problem_summary(problems, total):
        rows = ", ".join(f"#{c.get('id', 0) + 1} ({why})" for c, why in problems[:10])
        more = f" and {len(problems) - 10} more" if len(problems) > 10 else ""
        return f"{len(problems)} of {total} lines have no up-to-date audio: {rows}{more}"

    def _write_timeline(self, chunks, wav_path, allow_partial, track_dir=None, cancel_check=None):
        """Decode the clips of `chunks` one at a time and write them, with pauses,
        to wav_path (and, with track_dir, to one track per speaker).

        Returns (timeline, problems, track_files): timeline is a list of (chunk,
        start_ms, end_ms); problems lists chunks whose clip could not be decoded;
        track_files maps each speaker to its track file, in order of first
        appearance. Raises ExportBlocked on an undecodable clip unless allow_partial, and
        JobCancelled when cancel_check() is true.
        """
        pause_ms, same_speaker_pause_ms, scene_pause_ms = self._load_pause_defaults()
        timeline, problems = [], []
        out = None
        tracks = {}
        rate = None
        cursor = 0  # samples written to wav_path
        prev = None
        try:
            for chunk in chunks:
                if cancel_check and cancel_check():
                    raise JobCancelled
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
                    out = sf.SoundFile(wav_path, "w", samplerate=rate, channels=1, subtype="PCM_16")
                samples = np.frombuffer(
                    segment.set_frame_rate(rate).set_channels(1).set_sample_width(2).raw_data, dtype=np.int16)

                if prev is not None:
                    if prev.get("pause_after") is not None:
                        gap_ms = int(prev["pause_after"])
                    elif prev.get("scene_break_after"):
                        gap_ms = scene_pause_ms
                    elif chunk["speaker"] == prev["speaker"]:
                        gap_ms = same_speaker_pause_ms
                    else:
                        gap_ms = pause_ms
                    _write_silence(out, rate * gap_ms // 1000)
                    cursor += rate * gap_ms // 1000

                start = cursor
                out.write(samples)
                cursor += len(samples)
                timeline.append((chunk, start * 1000 // rate, cursor * 1000 // rate))

                if track_dir is not None:
                    speaker = chunk["speaker"]
                    if speaker not in tracks:
                        path = os.path.join(track_dir, f"{len(tracks):03d}.wav")
                        tracks[speaker] = [sf.SoundFile(path, "w", samplerate=rate, channels=1,
                                                        subtype="PCM_16"), 0, path]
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
        return timeline, problems, {speaker: t[2] for speaker, t in tracks.items()}

    def _prepare_export(self, lines_digest, allow_partial):
        """Chunks to export, or ExportBlocked when audio is missing and not allow_partial.
        `lines_digest` (text_integrity.lines_digest) is that of the lines the caller compared
        with the book: other lines are not exported.

        Returns (chunks, problems, total_spoken)."""
        spoken, problems, digest = self.export_plan()
        if digest != lines_digest:
            raise ExportBlocked("The lines changed while the export was starting: start it again.")
        if not spoken:
            raise ExportBlocked("The script has no lines")
        if problems and not allow_partial:
            raise ExportBlocked(self._problem_summary(problems, len(spoken)) +
                                ". Render them (Render Pending) first, or merge a partial preview.")
        missing = {id(c) for c, _ in problems}
        return [c for c in spoken if id(c) not in missing], problems, len(spoken)

    def _partial_note(self, problems, total):
        if not problems:
            return ""
        return " PARTIAL PREVIEW: " + self._problem_summary(problems, total) + "."

    def merge_audio(self, lines_digest, allow_partial=False, cancel_check=None):
        """Write cloned_audiobook.mp3. Returns (success, message). Raises JobCancelled when
        cancel_check() is true before the end; the old file stays then.

        Fails when the lines are not those of `lines_digest` (_prepare_export), and unless
        every line with text has an up-to-date clip, except with allow_partial, which
        merges what exists and says what is missing."""
        try:
            chunks, problems, total = self._prepare_export(lines_digest, allow_partial)
            output_filename = "cloned_audiobook.mp3"
            output_path = os.path.join(self.root_dir, output_filename)
            with tempfile.TemporaryDirectory(dir=self.root_dir, prefix="temp_merge_") as tmp:
                wav_path = os.path.join(tmp, "book.wav")
                _, decode_problems, _ = self._write_timeline(chunks, wav_path, allow_partial, cancel_check=cancel_check)
                problems += decode_problems
                tmp_mp3 = os.path.join(tmp, "book.mp3")
                _run_ffmpeg(["-i", wav_path, "-c:a", "libmp3lame", "-b:a", "128k", tmp_mp3], cancel_check)
                os.replace(tmp_mp3, output_path)
        except ExportBlocked as e:
            return False, str(e)
        return True, output_filename + self._partial_note(problems, total)

    def export_audacity(self, lines_digest, allow_partial=False, cancel_check=None):
        """Export project as an Audacity-compatible zip with per-speaker WAV tracks,
        a LOF file for auto-import, and a labels file for chunk annotations.
        `lines_digest`: see _prepare_export; `cancel_check`: see merge_audio."""
        try:
            chunks, problems, total = self._prepare_export(lines_digest, allow_partial)
            zip_path = os.path.join(self.root_dir, "audacity_export.zip")
            with tempfile.TemporaryDirectory(dir=self.root_dir, prefix="temp_merge_") as tmp:
                timeline, decode_problems, track_files = self._write_timeline(
                    chunks, os.path.join(tmp, "book.wav"), allow_partial, track_dir=tmp, cancel_check=cancel_check)
                problems += decode_problems

                speakers_ordered = list(track_files)
                lof_content = "".join(f'file "{sanitize_filename(s)}.wav"\n' for s in speakers_ordered)
                label_lines = []
                for chunk, start_ms, end_ms in timeline:
                    label = f"[{chunk['speaker']}] {chunk.get('text', '')[:80]}"
                    label_lines.append(f"{start_ms / 1000.0:.6f}\t{end_ms / 1000.0:.6f}\t{label}")

                tmp_zip = os.path.join(tmp, "book.zip")
                with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr("project.lof", lof_content)
                    zf.writestr("labels.txt", "\n".join(label_lines) + "\n")
                    for speaker in speakers_ordered:
                        if cancel_check and cancel_check():
                            raise JobCancelled
                        zf.write(track_files[speaker], f"{sanitize_filename(speaker)}.wav")
                os.replace(tmp_zip, zip_path)
        except ExportBlocked as e:
            return False, str(e)
        return True, zip_path + self._partial_note(problems, total)

    def merge_m4b(self, lines_digest, per_chunk_chapters=False, metadata=None, allow_partial=False,
                  cancel_check=None):
        """Merge audio chunks into an M4B audiobook with chapter markers.

        Args:
            lines_digest: See _prepare_export.
            per_chunk_chapters: If True, each chunk is a chapter. If False,
                chapters start at heading chunks (or at scene breaks when the
                book has no headings).
            metadata: Optional dict with keys: title, author, narrator, year,
                description, cover_path (absolute path to cover image).
            allow_partial: Export even if some lines have no up-to-date audio.
            cancel_check: See merge_audio.

        Returns:
            tuple: (success: bool, message: str)
        """
        metadata = metadata or {}
        output_path = os.path.join(self.root_dir, "audiobook.m4b")
        try:
            chunks, problems, total = self._prepare_export(lines_digest, allow_partial)
            with tempfile.TemporaryDirectory(dir=self.root_dir, prefix="temp_merge_") as tmp:
                wav_path = os.path.join(tmp, "book.wav")
                timeline, decode_problems, _ = self._write_timeline(chunks, wav_path, allow_partial,
                                                                    cancel_check=cancel_check)
                problems += decode_problems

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

                # FFmpeg: WAV + chapters -> M4B (AAC)
                cover_path = metadata.get("cover_path") or ""
                has_cover = cover_path and os.path.exists(cover_path)
                args = ["-i", wav_path]
                if has_cover:
                    args += ["-i", cover_path]
                args += ["-i", meta_path, "-map_metadata", "2" if has_cover else "1", "-map", "0:a"]
                if has_cover:
                    args += ["-map", "1:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
                tmp_m4b = os.path.join(tmp, "book.m4b")
                args += ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", tmp_m4b]
                _run_ffmpeg(args, cancel_check)
                os.replace(tmp_m4b, output_path)
        except ExportBlocked as e:
            return False, str(e)
        return True, "audiobook.m4b" + self._partial_note(problems, total)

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

    def generate_chunks_parallel(self, indices, max_workers, progress_callback=None,
                                  cancel_check=None):
        """Generate multiple chunks in parallel using ThreadPoolExecutor.

        Uses individual TTS API calls with per-speaker voice settings.

        Args:
            indices: List of chunk indices to generate
            max_workers: Number of concurrent TTS workers
            progress_callback: Optional callback(completed, failed, total) for progress updates
            cancel_check: Optional callable returning True when cancellation is requested

        Returns:
            dict with 'completed', 'failed', and 'cancelled' keys
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        results = {"completed": [], "failed": [], "cancelled": 0, "audio_seconds": 0.0, "wall_seconds": 0.0}
        t_start = time.time()

        # Filter out empty-text chunks
        chunks = self.load_chunks()
        if chunks:
            indices = [i for i in indices if 0 <= i < len(chunks) and chunks[i].get("text", "").strip()]
        uid_by_index = {i: chunks[i]["uid"] for i in indices}

        total = len(indices)

        if total == 0:
            return results

        print(f"Starting parallel generation of {total} chunks with {max_workers} workers...")

        unusable = {}
        try:
            voice_config = self._load_voice_config()
            engine, config = self.engine_and_settings()
            if engine:
                unusable = self._reference_errors(indices, chunks, engine, voice_config, config, cancel_check)
        except (ProjectFileError, OSError):
            pass    # each line says it
        if unusable:
            self._update_chunks_by_uid({uid_by_index[idx]: self._failed_fields(e) for idx, e in unusable.items()})
            for idx, error in unusable.items():
                print(f"Chunk {idx} was not rendered: {error}")
                results["failed"].append((idx, error))
            if progress_callback:
                progress_callback(0, len(unusable), total)
            indices = [idx for idx in indices if idx not in unusable]

        def render(uid):
            # CLAUDE CODE: A line is marked only when its own render starts, so a cancel, which lets
            # the renders that have started end, leaves the others as they were.
            return None if cancel_check and cancel_check() else self.generate_chunk_audio(uid, self._batch)

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(render, uid_by_index[idx]): idx for idx in indices}
            for future in as_completed(futures):
                idx = futures[future]
                try:
                    rendered = future.result()
                    if rendered is None:
                        results["cancelled"] += 1
                        continue
                    success, msg = rendered
                    if success:
                        results["completed"].append(idx)
                        results["audio_seconds"] += self._clip_seconds(msg)
                        print(f"Chunk {idx} completed: {msg}")
                    else:
                        results["failed"].append((idx, msg))
                        print(f"Chunk {idx} failed: {msg}")
                except Exception as e:
                    results["failed"].append((idx, str(e)))
                    print(f"Chunk {idx} error: {e}")

                if progress_callback:
                    progress_callback(len(results["completed"]), len(results["failed"]), total)

        results["wall_seconds"] = time.time() - t_start
        print(f"Parallel generation complete: {len(results['completed'])} succeeded, "
              f"{len(results['failed'])} failed, {results['cancelled']} cancelled; {throughput_text(results)}")
        return results

    def _clip_seconds(self, audio_path):
        try:
            return sf.info(os.path.join(self.root_dir, audio_path)).duration
        except Exception:
            return 0.0

    @staticmethod
    def _group_indices_by_route(indices, chunks, lines):
        """Reorder indices so that the lines which one model call can render are contiguous: those of
        one clone voice, all CustomVoice lines. Within each group, the
        original order is preserved. `lines`: _LineRoutes."""
        groups = {}
        for idx in indices:
            try:
                canonical, route = lines.voice(chunks[idx])
                key = f"{route.engine}:{canonical}" if route.engine in ("drama3", "qwen_base") else route.engine
            except routing.RouteError:
                key = "no route"
            groups.setdefault(key, []).append(idx)

        for key, group_indices in groups.items():
            print(f"  Voice group '{key}': {len(group_indices)} chunks")
        return [idx for group_indices in groups.values() for idx in group_indices]

    def generate_chunks_batch(self, indices, batch_seed, batch_size, progress_callback=None,
                               cancel_check=None, split_halves=False):
        """Generate multiple chunks using batch TTS API with a single seed. With tts.batch_group_by_type
        the chunks are grouped by voice before batching (GPU efficiency), else batched in order.

        Args:
            indices: List of chunk indices to generate
            batch_seed: Single seed for all generations (-1 for random)
            batch_size: Number of chunks per batch request
            progress_callback: Optional callback(completed, failed, total) for progress updates
            cancel_check: Optional callable returning True when cancellation is requested
            split_halves: Render each line as two halves (split_in_two) joined into one clip

        Returns:
            dict with 'completed', 'failed', and 'cancelled' keys. A chunk is
            'cancelled' only when cancellation stopped it before its batch ran.
        """
        results = {"completed": [], "failed": [], "cancelled": 0, "audio_seconds": 0.0, "wall_seconds": 0.0}
        t_start = time.time()

        # Load chunks and voice config
        chunks = self.load_chunks()

        # Filter out empty-text chunks
        if chunks:
            indices = [i for i in indices if 0 <= i < len(chunks) and chunks[i].get("text", "").strip()]

        total = len(indices)

        if total == 0:
            return results

        voice_config = self._load_voice_config()
        engine, config = self.engine_and_settings()
        group_by_type = config["tts"]["batch_group_by_type"]
        print(f"Starting batch generation of {total} chunks (batch_size={batch_size}, seed={batch_seed}, "
              f"group_by_type={group_by_type})...")

        if not engine:
            error = "TTS engine not initialized"
            results["failed"] = [(idx, error) for idx in indices]
            self._update_chunks_by_uid({chunks[idx]["uid"]: self._failed_fields(error) for idx in indices})
            return results

        # Chunks are identified by uid from here on: rows inserted or deleted
        # during the render must not receive another row's result.
        uid_by_index = {idx: chunks[idx]["uid"] for idx in indices}
        chunk_by_index = {idx: chunks[idx] for idx in indices}
        self._update_chunks_by_uid({uid: {"status": "generating"} for uid in uid_by_index.values()})

        # Optionally reorder indices so same voice-type chunks are contiguous.
        # This produces larger homogeneous batches (e.g. all custom voices
        # together) instead of fragmenting each batch across voice types.
        if group_by_type:
            indices = self._group_indices_by_route(
                indices, chunks, _LineRoutes(voice_config, config))
        unusable = self._reference_errors(indices, chunks, engine, voice_config, config, cancel_check)

        # Split indices into batches
        batches = [indices[i:i + batch_size] for i in range(0, len(indices), batch_size)]
        print(f"Processing {len(batches)} batches...")

        attempted = set()
        for batch_num, batch_indices in enumerate(batches):
            if cancel_check and cancel_check():
                print(f"[CANCEL] Cancellation requested before batch {batch_num + 1}")
                break

            print(f"Batch {batch_num + 1}/{len(batches)}: {len(batch_indices)} chunks")

            # Build batch request data
            batch_chunks = []
            routed = {}  # idx -> (canonical speaker, route, render signature)
            unrouted = []  # (idx, why its voice cannot render it)
            halves = {}  # idx -> the request keys of its two halves
            lines = _LineRoutes(voice_config, config)
            for idx in batch_indices:
                chunk = chunk_by_index[idx]
                if idx in unusable:
                    unrouted.append((idx, unusable[idx]))
                    continue
                try:
                    canonical, route = lines.voice(chunk)
                except routing.RouteError as e:
                    unrouted.append((idx, str(e)))
                    continue
                routed[idx] = canonical, route, lines.signature(chunk)
                pieces = split_in_two(chunk.get("text", "")) if split_halves else [chunk.get("text", "")]
                keys = [idx] if len(pieces) == 1 else [f"{idx}_{n + 1}" for n in range(len(pieces))]
                if len(keys) > 1:
                    halves[idx] = keys
                for key, piece in zip(keys, pieces):
                    batch_chunks.append({
                        "index": key,
                        "text": piece,
                        "instruct": chunk.get("instruct", ""),
                        "speaker": canonical
                    })
            attempted.update(batch_indices)

            def store(idx):
                """Move a rendered line's clip into voicelines/; (its chunk fields, its check job or None)."""
                uid = uid_by_index[idx]
                temp_path = os.path.join(self.root_dir, f"temp_batch_{idx}.wav")
                if not os.path.exists(temp_path):
                    raise FileNotFoundError("Temp audio file not found")
                if sf.info(temp_path).frames == 0:
                    os.remove(temp_path)
                    raise ValueError("Audio has 0 duration")
                chunk, (speaker, route, render_sig) = chunk_by_index[idx], routed[idx]
                audio_path = self._store_clip(temp_path, uid, speaker)
                fields, check = self._clip_fields(chunk.get("text", ""), audio_path, render_sig, config)
                return fields, self._check_job({**chunk, **fields}, route) if check else None

            # CLAUDE CODE: Engines that render a batch line by line (Drama 3) report each
            # line when it is done: its clip is stored and its check starts at once, while
            # the batch renders on. Its fields wait in _unsaved_clips (where a check result
            # that comes first is applied) and are written to chunks.json with the batch.
            early = {}  # idx -> its error, or None once its clip was stored

            def on_item(idx):
                if idx not in uid_by_index or idx not in batch_indices or idx in halves or idx in early:
                    return
                try:
                    fields, job = store(idx)
                except Exception as e:
                    early[idx] = str(e)
                    return
                with self._chunks_lock:
                    self._unsaved_clips[uid_by_index[idx]] = fields
                early[idx] = None
                if job:
                    self._submit_checks([job], config, self._batch)

            try:
                batch_results = engine.generate_batch(batch_chunks, voice_config, self.root_dir, batch_seed,
                                                      on_item=on_item)
            except BaseException:
                self._end_renders({}, unsaved=[uid_by_index[i] for i, e in early.items() if e is None])
                raise
            if halves:
                batch_results = self._join_halves(batch_results, halves)
            batch_results["failed"].extend(unrouted)

            updates = {}
            check_jobs = []
            for idx in batch_results["completed"]:
                uid = uid_by_index.get(idx)
                if uid is None:
                    results["failed"].append((idx, "Temp audio file not found"))
                    continue
                try:
                    if idx in early:
                        if early[idx] is not None:
                            raise RuntimeError(early[idx])
                        with self._chunks_lock:
                            audio_path = self._unsaved_clips[uid]["audio_path"]
                    else:
                        updates[uid], job = store(idx)
                        audio_path = updates[uid]["audio_path"]
                        if job:
                            check_jobs.append(job)
                    results["completed"].append(idx)
                    results["audio_seconds"] += self._clip_seconds(audio_path)
                    print(f"Chunk {idx} completed: {audio_path}")
                except Exception as e:
                    print(f"Error processing chunk {idx}: {e}")
                    results["failed"].append((idx, str(e)))
                    updates[uid] = self._failed_fields(e)

            for idx, error in batch_results["failed"]:
                print(f"Chunk {idx} was not rendered: {error}")
                results["failed"].append((idx, error))
                if idx in uid_by_index:
                    updates[uid_by_index[idx]] = self._failed_fields(error)

            # CLAUDE CODE: The engine must report every requested chunk; one it
            # did not report was still not rendered, which is a failure.
            reported = set(batch_results["completed"]) | {idx for idx, _ in batch_results["failed"]}
            for idx in batch_indices:
                if idx not in reported:
                    error = "TTS engine returned no result for this chunk"
                    results["failed"].append((idx, error))
                    updates[uid_by_index[idx]] = self._failed_fields(error)

            deleted = self._end_renders(
                updates, unsaved=[uid_by_index[i] for i, e in early.items() if e is None])
            for uid in deleted:
                print(f"Chunk {uid} was deleted while it was rendered; its result was dropped")
            self._submit_checks([job for job in check_jobs if job["uid"] not in deleted], config, self._batch)

            if progress_callback:
                progress_callback(len(results["completed"]), len(results["failed"]), total)

        # Chunks whose batch never ran (cancelled) go back to pending.
        not_run = [uid_by_index[idx] for idx in indices if idx not in attempted]
        results["cancelled"] = len(not_run)
        if not_run:
            self._release_generating(not_run)

        results["wall_seconds"] = time.time() - t_start
        print(f"Batch generation complete: {len(results['completed'])} succeeded, "
              f"{len(results['failed'])} failed, {results['cancelled']} cancelled; {throughput_text(results)}")
        return results

    def _join_halves(self, batch_results, halves):
        """Batch results with each line's two rendered halves joined into its
        temp_batch_{idx}.wav (HALF_JOIN_PAUSE_MS apart); a line fails when a half failed."""
        half_keys = {key for keys in halves.values() for key in keys}
        completed = set(batch_results["completed"])
        errors = dict(batch_results["failed"])
        joined = {"completed": [i for i in batch_results["completed"] if i not in half_keys],
                  "failed": [(i, e) for i, e in batch_results["failed"] if i not in half_keys]}
        for idx, keys in halves.items():
            paths = [os.path.join(self.root_dir, f"temp_batch_{key}.wav") for key in keys]
            try:
                missing = [key for key in keys if key not in completed]
                if missing:
                    joined["failed"].append((idx, "; ".join(errors.get(k, "no audio for a half") for k in missing)))
                    continue
                parts = [sf.read(p, dtype="float32") for p in paths]
                sr = parts[0][1]
                if any(rate != sr for _, rate in parts):
                    raise ValueError("halves have different sample rates")
                gap = np.zeros(sr * HALF_JOIN_PAUSE_MS // 1000, dtype=np.float32)
                audio = np.concatenate([parts[0][0], gap] + [a for a, _ in parts[1:]])
                sf.write(os.path.join(self.root_dir, f"temp_batch_{idx}.wav"), audio, sr)
                joined["completed"].append(idx)
            except Exception as e:
                joined["failed"].append((idx, f"Joining the halves failed: {e}"))
            finally:
                for p in paths:
                    if os.path.exists(p):
                        os.remove(p)
        return joined

    def render_with_checks(self, indices, first_pass, batch_size, progress_callback=None,
                           cancel_check=None, log=print):
        """Render lines with first_pass(indices), then re-render the lines whose
        clip check failed, after every other line, up to tts.check_retry_passes
        times (default 3). Each retry uses a new random seed; the last one renders
        each line as two halves joined into one clip.

        Returns first_pass's results plus "check_failed": row ids of lines that
        still fail after the last retry, and "stopped": whether cancel_check() left
        something undone.
        """
        # CLAUDE CODE: Taken before the first pass: rows inserted or deleted in the
        # Editor during the render shift row positions, not uids.
        chunks = self.load_chunks()
        self._batch = object()
        uids = {chunks[i]["uid"] for i in indices if 0 <= i < len(chunks)}
        try:
            return self._render_and_retry(uids, indices, first_pass, batch_size, progress_callback, cancel_check, log)
        finally:
            self._release_generating(uids)

    def _release_generating(self, uids):
        """Lines that a render which has ended, maybe with an error, left "generating" go back
        to pending: the Editor would show them as being rendered. A line that
        generate_chunk_audio renders meanwhile keeps its status."""
        try:
            with self._chunks_lock:
                chunks = self._read_chunks()
                left = [c for c in chunks if c["uid"] in uids and c.get("status") == "generating"
                        and c["uid"] not in self._rendering]
                for chunk in left:
                    chunk["status"] = "pending"
                if left:
                    atomic_json_write(chunks, self.chunks_path, max_retries=8)
        except Exception as e:
            # CLAUDE CODE: Must not hide the error that ended the render.
            print(f"Lines that were not rendered are not saved as pending yet: {e}")
            with self._chunks_lock.in_process():
                for uid in uids:
                    if uid not in self._rendering:
                        self._unsaved_ends.setdefault(uid, {"status": "pending"})
                self._unsaved_version += 1
                self._save_later()

    def _render_and_retry(self, uids, indices, first_pass, batch_size, progress_callback, cancel_check, log):
        """render_with_checks for the lines `uids`."""
        config = self._load_config()
        results = first_pass(indices)
        results["check_failed"], results["stopped"] = [], bool(results["cancelled"])
        if not self._checks_enabled(config):
            return results
        passes = config["tts"]["check_retry_passes"]
        # CLAUDE CODE: {uid: words heard} of each failed line's last take, and the lines no
        # longer rendered: a take that fails with the same transcript as the one before
        # fails that way with any seed (often Whisper mishearing a name), so the user decides.
        last_heard, stopped = {}, set()
        for n in range(1, passes + 2):
            log("Waiting for clip checks...")
            if not self._wait_for_checks(cancel_check):
                log("[CANCEL] Clip checks stopped; unchecked lines stay done")
                results["stopped"] = True
                break
            failed_chunks = [c for c in self.load_chunks() if c["uid"] in uids and check_failed(c)]
            results["check_failed"] = [c["id"] for c in failed_chunks]
            # CLAUDE CODE: The render of these failed, so they still have the clip of before.
            unrendered = [c for c in failed_chunks if c.get("error") and c["uid"] not in stopped]
            if unrendered:
                stopped.update(c["uid"] for c in unrendered)
                log(f"Clip check: {len(unrendered)} line(s) could not be rendered again and keep the clip that "
                    f"failed: rows {', '.join(str(c['id']) for c in unrendered)}: {unrendered[0]['error']}")
            if not failed_chunks or n > passes:
                break
            if cancel_check and cancel_check():
                results["stopped"] = True
                break
            repeated = []
            for c in failed_chunks:
                if c["uid"] in stopped:
                    continue
                heard = clip_check.heard_words((c.get("check") or {}).get("heard", ""))
                if last_heard.get(c["uid"]) == heard:
                    stopped.add(c["uid"])
                    repeated.append(c["id"])
                last_heard[c["uid"]] = heard
            if repeated:
                log(f"Clip check: {len(repeated)} line(s) failed twice with the same transcript and are not "
                    f"rendered again (review them in the Editor): rows {', '.join(map(str, repeated))}")
            failed = [c["id"] for c in failed_chunks if c["uid"] not in stopped]
            if not failed:
                break
            halves = n == passes
            log(f"Clip check retry {n}/{passes}: {len(failed)} line(s) fail the clip check"
                + (", rendering each as two halves" if halves else ""))
            self.generate_chunks_batch(failed, random.randrange(1, 2 ** 31), batch_size, progress_callback,
                                       cancel_check=cancel_check, split_halves=halves)
        return results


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
