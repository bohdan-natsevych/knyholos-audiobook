"""The background jobs of the app: what runs, what may run beside it, how each one ended.

A job is reserved (JobRegistry.reserve) when its request is accepted, belongs to whoever reserved it, and ends once
(finish): succeeded, failed or cancelled. stage_run is for the scripts that run as processes of their own (no heavy
imports here, since they import this).
"""
import contextlib
import dataclasses
import itertools
import logging
import os
import signal
import sys
import threading
import time
import uuid
from typing import Callable, Literal

import paths
from utils import atomic_json_write, file_lock, read_json

logger = logging.getLogger("KnyholosUI")


@dataclasses.dataclass(frozen=True)
class Kind:
    task: str       # the name of the job's task in GET /api/status/{task}
    running: str    # what is said while one runs
    title: str      # what the page calls the work


KINDS = {
    "script": Kind("script", "script generation is running", "Making the script"),
    "review": Kind("review", "script review is running", "Checking the speakers"),
    "persona": Kind("persona", "persona generation is running", "Describing the voices"),
    "voices": Kind("voices", "voices are being created", "Creating the voices"),
    "render": Kind("audio", "audio rendering is running", "Recording the lines"),
    "check_clips": Kind("audio", "a check of the rendered clips is running", "Checking the recordings"),
    "merge": Kind("audio", "merging is running", "Making the MP3"),
    "audacity_export": Kind("audacity_export", "Audacity export is running", "Making the Audacity tracks"),
    "m4b_export": Kind("m4b_export", "M4B export is running", "Making the audiobook"),
    "line": Kind("line", "a line is being rendered or checked", "Recording one line"),     # its scope is the line's uid
    "clip_check": Kind("clip_check", "clips are being checked", "Checking recordings"),    # the clips that wait for ClipChecker
    "lora_training": Kind("lora_training", "LoRA training is running", "LoRA training"),
}
TASKS = {kind.task for kind in KINDS.values()}
STAGES = ("script", "review", "persona")
# Kinds that no other job works beside: STAGES, and "voices", which writes the voices and their clips.
_EXCLUSIVE = (*STAGES, "voices")

# Pairs of kinds that must not run at the same time, apart from _EXCLUSIVE, which exclude every kind: a script or review
# run replaces the lines, a persona or voices run the voices and their clips. A merge or export reads the clips that a render
# replaces. The jobs of the task "audio" share one status. Lines may render beside a batch and beside each other.
_CONFLICTS = {frozenset(pair) for pair in [
    *itertools.combinations_with_replacement(("render", "check_clips", "merge"), 2),
    *itertools.product(("render", "line"), ("merge", "audacity_export", "m4b_export")),
    ("audacity_export", "audacity_export"), ("m4b_export", "m4b_export"), ("lora_training", "lora_training"),
]}
MAX_LOG_LINES = 5000
FINISHED_KEPT = 100


def conflicts(a: str, b: str) -> bool:
    """Whether jobs of the kinds `a` and `b` must not run at the same time."""
    return a in _EXCLUSIVE or b in _EXCLUSIVE or frozenset((a, b)) in _CONFLICTS


class JobCancelled(Exception):
    """Ends the work of a job that was cancelled; `outputs` are the job's."""
    def __init__(self, outputs: dict | None = None):
        super().__init__()
        self.outputs = outputs


class JobFailed(Exception):
    """Ends the work of a job that failed; the message is the job's `error`, `outputs` are its outputs."""
    def __init__(self, error: str, outputs: dict | None = None):
        super().__init__(error)
        self.outputs = outputs


# CLAUDE CODE: An engine renders one call at a time, so a render can wait long for its turn and be cancelled meanwhile.
_dropped = threading.local()


@contextlib.contextmanager
def dropped_when(cancelled):
    """Work of this thread that gets its turn at an engine (stop_if_dropped) while `cancelled` (None: never) is true
    is not done: it raises JobCancelled."""
    _dropped.cancelled = cancelled
    try:
        yield
    finally:
        _dropped.cancelled = None


def stop_if_dropped():
    """What an engine asks when it holds its lock, before the work that the lock is for."""
    cancelled = getattr(_dropped, "cancelled", None)
    if cancelled and cancelled():
        raise JobCancelled()


@dataclasses.dataclass(eq=False)
class Job:
    kind: str
    scope: str = "project"
    id: str = dataclasses.field(default_factory=lambda: uuid.uuid4().hex)
    state: Literal["queued", "running", "succeeded", "failed", "cancelled"] = "queued"
    error: str | None = None
    outputs: dict = dataclasses.field(default_factory=dict)
    logs: list[str] = dataclasses.field(default_factory=list)
    cancel: threading.Event = dataclasses.field(default_factory=threading.Event)
    started_at: float | None = None
    finished_at: float | None = None
    last_sign: float = dataclasses.field(default_factory=time.time)     # when it was accepted, started or logged last
    from_earlier_app: bool = False      # it was started before this app (running_stage)
    # What model_manager does for it: {"needs", "closes", "opens", "why", "state"}, None when it needs no model.
    models: dict | None = None
    progress: dict | None = None        # {"step", "done", "total", ...}: how far the work is (report)
    listener: Callable[[str, str], None] | None = None      # gets (who, message) of each line of the log

    @property
    def active(self) -> bool:
        return self.state in ("queued", "running")

    @property
    def running_text(self) -> str:
        text = KINDS[self.kind].running
        return f"{text} (it was started before the app was started again)" if self.from_earlier_app else text

    def log(self, message: str, who: str = "Work"):
        self.last_sign = time.time()
        self.logs.append(message)
        if len(self.logs) > MAX_LOG_LINES:
            self.logs.pop(0)
        if self.listener:
            self.listener(who, message)

    def report(self, step: str, done: int, total: int, **more):
        """How far the work is: `done` of `total` of the step `step`."""
        self.last_sign = time.time()
        self.progress = {"step": step, "done": done, "total": total, **more}

    def summary(self, logs: bool = True) -> dict:
        """The job as the API returns it. `quiet_seconds`: how long ago it was accepted, started, wrote to its log or
        reported its progress."""
        summary = {"id": self.id, "kind": self.kind, "scope": self.scope, "title": KINDS[self.kind].title,
                   "state": self.state, "error": self.error, "outputs": self.outputs, "progress": self.progress,
                   "models": self.models, "started_at": self.started_at, "finished_at": self.finished_at,
                   "quiet_seconds": max(0, time.time() - self.last_sign)}
        if logs:
            summary["logs"] = list(self.logs)
        return summary


class JobConflict(Exception):
    """`job` runs, which excludes the work that was asked for."""
    def __init__(self, job: Job, detail: str | None = None):
        super().__init__(detail or f"{job.running_text}: wait until it has finished.")
        self.job = job


class JobRegistry:
    """All jobs of one project. Only in memory: work that threads do ends with the app, and a stage process that
    goes on is found by running_stage."""

    def __init__(self, listener: Callable[[str, str], None] | None = None):
        """`listener`: gets (who, message) of each line that a job of this registry logs."""
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}     # in the order of their acceptance
        self._listener = listener

    def reserve(self, kind: str, scope: str = "project") -> Job:
        """A new job, which excludes others from now on, before it has started. Raises JobConflict."""
        with self._lock:
            self._require_free(kind)
            return self._add(Job(kind, scope))

    def adopt(self, kind: str, scope: str = "project", from_earlier_app: bool = False) -> Job:
        """A job for work that runs already, whatever else does."""
        with self._lock:
            return self._add(Job(kind, scope, state="running", started_at=time.time(),
                                 from_earlier_app=from_earlier_app))

    def _add(self, job: Job) -> Job:
        job.listener = self._listener
        self._jobs[job.id] = job
        latest = {KINDS[j.kind].task: j for j in self._jobs.values()}
        ended = [j for j in self._jobs.values() if not j.active and latest[KINDS[j.kind].task] is not j]
        for old in ended[:-FINISHED_KEPT]:
            del self._jobs[old.id]
        return job

    def _require_free(self, kind: str):
        for job in self._jobs.values():
            if job.active and conflicts(kind, job.kind):
                raise JobConflict(job)

    def require_free(self, kind: str):
        """Raises JobConflict while no job of `kind` could be reserved."""
        with self._lock:
            self._require_free(kind)

    def start(self, job: Job, not_started: dict | None = None) -> bool:
        """The job's work begins; False when the job has ended or was cancelled before, which ends it with the outputs
        `not_started`."""
        with self._lock:
            if job.state == "queued" and not job.cancel.is_set():
                job.started_at = job.last_sign = time.time()
                job.state = "running"
                return True
        self.finish(job, "cancelled", outputs=not_started)
        return False

    def finish(self, job: Job, state: str, error: str | None = None, outputs: dict | None = None):
        """End the job; nothing happens when it has ended already."""
        with self._lock:
            if job.active:
                job.error, job.finished_at = error, time.time()
                job.outputs = outputs or {}
                job.state = state       # last: who reads it finds the rest

    def run(self, job: Job, work, not_started: dict | None = None):
        """Do work(job), which returns the job's outputs (or None) or raises, as the whole life of `job`.
        `not_started`: the outputs of a job that is cancelled before its work begins."""
        if not self.start(job, not_started):
            return
        state, error, outputs = "failed", "The job ended without a result.", None
        try:
            outputs = work(job)
            state, error = "succeeded", None
        except JobCancelled as e:
            state, error, outputs = "cancelled", None, e.outputs
        except JobFailed as e:
            error, outputs = str(e), e.outputs
        except Exception as e:
            logger.error(f"Error in {job.kind}: {e}")
            error = str(e) or type(e).__name__
            job.log(f"Error: {error}")
        finally:
            self.finish(job, state, error, outputs)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def latest(self, task: str) -> Job | None:
        """The job of the task that was accepted last."""
        with self._lock:
            return next((job for job in reversed(self._jobs.values()) if KINDS[job.kind].task == task), None)

    def active(self, *kinds: str) -> Job | None:
        """A job of one of `kinds` (default: of any) that has not ended, the oldest."""
        with self._lock:
            return next((job for job in self._jobs.values() if job.active and (not kinds or job.kind in kinds)), None)

    def overview(self) -> dict:
        """{"active": the jobs that have not ended, "ended": {kind: the one of it that ended last}}, without logs."""
        with self._lock:
            ended = sorted((job for job in self._jobs.values() if not job.active), key=lambda job: job.finished_at)
            return {"active": [job.summary(logs=False) for job in self._jobs.values() if job.active],
                    "ended": {job.kind: job.summary(logs=False) for job in ended}}

    def cancel(self, job_id: str) -> bool:
        """Ask the job to stop; False when there is none or it has ended. Its owner ends it."""
        job = self.get(job_id)
        if job is None or not job.active:
            return False
        if not job.cancel.is_set():
            job.cancel.set()
            job.log("[CANCEL] Cancellation requested")
        return True


# --- Stage processes ---------------------------------------------------------
# A stage (STAGES) is a process of its own and can outlive the app that started it.

STAGE_RUN_FILE = ".stage_run.json"


@contextlib.contextmanager
def stage_run(kind: str):
    """What a stage process does everything in: it holds a lock of the data root, which the system frees when the
    process dies, and says in STAGE_RUN_FILE what runs and at the end how it ended. Exits 1 while another one runs."""
    path = paths.data_path(STAGE_RUN_FILE)
    with contextlib.ExitStack() as stack:
        lock = file_lock(path, timeout=5)
        try:
            lock.__enter__()
            stack.push(lock)
        except TimeoutError:
            print("Error: another script, review or persona run still works on this project.")
            sys.exit(1)
        run = {"kind": kind, "pid": os.getpid(), "exit_code": None}
        atomic_json_write(run, path)
        exit_code = 1
        try:
            yield
            exit_code = 0
        except SystemExit as e:
            exit_code = e.code if isinstance(e.code, int) else int(e.code is not None)
            raise
        finally:
            with contextlib.suppress(OSError):
                atomic_json_write({**run, "exit_code": exit_code}, path)


def _read_stage_run(path: str) -> dict:
    try:
        run = read_json(path)
    except (OSError, ValueError):
        return {}
    return run if isinstance(run, dict) else {}


def running_stage(data_dir: str) -> str | None:
    """The kind of the stage process that works on the data root, else None. Call it before this app starts one."""
    path = os.path.join(data_dir, STAGE_RUN_FILE)
    try:
        with file_lock(path, timeout=0):
            return None
    except TimeoutError:
        kind = _read_stage_run(path).get("kind")
        return kind if kind in STAGES else "script"     # the one that changes most


def stage_pid(data_dir: str, kind: str) -> int | None:
    """The pid of the process of the stage `kind` that works on the data root, else None, also while it has not
    said it yet."""
    if running_stage(data_dir) != kind:
        return None
    run = _read_stage_run(os.path.join(data_dir, STAGE_RUN_FILE))
    return run.get("pid") if run.get("kind") == kind and run.get("exit_code") is None else None


def wait_for_stage(data_dir: str, cancel: threading.Event) -> int | None:
    """Wait until the process of running_stage has ended, and stop it when `cancel` is set. Returns its exit code;
    None when it did not get to its end."""
    path, stopped = os.path.join(data_dir, STAGE_RUN_FILE), False
    while running_stage(data_dir):
        if cancel.is_set() and not stopped:
            pid = _read_stage_run(path).get("pid")
            with contextlib.suppress(OSError, TypeError):
                os.kill(pid, signal.SIGTERM)
                stopped = True
        time.sleep(0.2)
    return _read_stage_run(path).get("exit_code")
