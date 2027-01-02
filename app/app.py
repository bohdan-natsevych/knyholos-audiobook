import asyncio
import codecs
import collections
import contextlib
import dataclasses
import functools
import os
import posixpath
import sys
import gc
import json
import shutil
import logging
import uuid
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from fastapi.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from typing import Annotated, Any, List, Literal, Optional, Dict
from urllib.parse import quote, unquote
import re
import time
import unicodedata
import queue
import threading
import types
import zipfile
import subprocess
import aiofiles
import anyio
from utils import (ONE_NARRATOR, ProjectFileError, atomic_json_write, audio_duration_seconds, file_lock, file_sha256,
                   get_speaker, load_speaker_lines, project_book, read_book, read_json, read_json_list, read_json_object,
                   read_narration, read_progress_line, read_voices, remove_with_retries, save_narration, source_id,
                   usable_lines)
from html.parser import HTMLParser
import xml.etree.ElementTree as ET
import activity
import clip_check
import config_store
import devices
import failed_parts
import jobs
import local_models
import model_manager
import paths
import persona_stages
import project_store
import readiness
import review_changes
import audiobook_folder
import routing
import script_live
import stage_plan
import text_integrity
import tinyasr
import tts
import voice_assets
import voice_descriptions
import voice_maker
from character_guide import load_for
from ref_check import reference_problems
from runtime_stages import persona_stage, runtime_stage, server_stages
from script_check import has_word
from speaker_names import similar_speakers

# Import ProjectManager
from project import (AcceptRefused, HearingRefused, LineGone, NotAccepted, ProjectManager, check_blocks, editor_lines,
                     invalidated_texts, throughput_text)
import render_request
from hf_utils import fetch_builtin_manifest, download_builtin_adapter, is_adapter_downloaded

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("KnyholosUI")

app = FastAPI(title="Knyholos Audiobook")

# Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = paths.data_dir()
CONFIG_PATH = paths.config_path()

def _hold_data_root():
    """The lock of the data root, held as long as the caller keeps it, at the latest until this process ends. Ends
    the process while another app has it.
    CLAUDE CODE: What one app puts right at its start, another one that runs is just working on."""
    lock = file_lock(DATA_DIR, timeout=5)
    try:
        lock.__enter__()
    except TimeoutError:
        sys.exit(f"Error: Knyholos already runs on the data root {DATA_DIR}. Use that one, or stop it before you "
                 "start another. Nothing was changed.")
    return lock

if __name__ == "__main__":
    _data_root_lock = _hold_data_root()     # before anything there is read or written

VOICE_CONFIG_PATH = os.path.join(DATA_DIR, "voice_config.json")
SCRIPT_PATH = os.path.join(DATA_DIR, "annotated_script.json")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
CHUNKS_PATH = os.path.join(DATA_DIR, "chunks.json")
DESIGNED_VOICES_DIR = os.path.join(DATA_DIR, "designed_voices")
CLONE_VOICES_DIR = os.path.join(DATA_DIR, "clone_voices")
LORA_MODELS_DIR = os.path.join(DATA_DIR, "lora_models")
LORA_DATASETS_DIR = os.path.join(DATA_DIR, "lora_datasets")
BUILTIN_LORA_DIR = os.path.join(DATA_DIR, "builtin_lora")
DATASET_BUILDER_DIR = os.path.join(DATA_DIR, "dataset_builder")
PREPARER_SCRIPT_PATH = os.path.join(BASE_DIR, "knyholos_preparer.py")
PREPARER_OUTPUT_DIR = os.path.join(DATA_DIR, "preparer_output")

os.makedirs(UPLOADS_DIR, exist_ok=True)
os.makedirs(DESIGNED_VOICES_DIR, exist_ok=True)
os.makedirs(CLONE_VOICES_DIR, exist_ok=True)
os.makedirs(LORA_MODELS_DIR, exist_ok=True)
os.makedirs(LORA_DATASETS_DIR, exist_ok=True)
os.makedirs(DATASET_BUILDER_DIR, exist_ok=True)
os.makedirs(PREPARER_OUTPUT_DIR, exist_ok=True)

# Mount static files with absolute path
STATIC_DIR = os.path.join(BASE_DIR, "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Create voicelines directory if it doesn't exist to prevent startup error
VOICELINES_DIR = os.path.join(DATA_DIR, "voicelines")
os.makedirs(VOICELINES_DIR, exist_ok=True)
app.mount("/voicelines", StaticFiles(directory=VOICELINES_DIR), name="voicelines")

# Designed voices directory for voice designer feature
app.mount("/designed_voices", StaticFiles(directory=DESIGNED_VOICES_DIR), name="designed_voices")

# Clone voices directory for user-uploaded reference audio
app.mount("/clone_voices", StaticFiles(directory=CLONE_VOICES_DIR), name="clone_voices")

# LoRA models directory for trained adapter test audio
app.mount("/lora_models", StaticFiles(directory=LORA_MODELS_DIR), name="lora_models")

# Built-in LoRA adapters directory
os.makedirs(BUILTIN_LORA_DIR, exist_ok=True)
app.mount("/builtin_lora", StaticFiles(directory=BUILTIN_LORA_DIR), name="builtin_lora")

# Dataset builder directory for preview audio
app.mount("/dataset_builder", StaticFiles(directory=DATASET_BUILDER_DIR), name="dataset_builder")

activity_log = activity.Activity()
# Initialize Project Manager
project_manager = ProjectManager(DATA_DIR, lambda who, text: activity_log.add(who, text))
# CLAUDE CODE: Opens and closes the model servers for the jobs; the venv is where the programs of the app are.
models = model_manager.ModelManager(
    local_models.LocalServers(paths.models_dir(), paths.run_dir(), os.path.dirname(os.path.dirname(sys.executable))),
    lambda: config_store.effective(CONFIG_PATH),
    types.SimpleNamespace(loaded=lambda: bool(tts.placements()), unload=lambda: tts.unload_models()),
    lambda text: activity_log.add("Models", text),
    lambda: job.running_text if (job := project_manager.jobs.active()) else "other work")

@app.exception_handler(ProjectFileError)
async def project_file_error(request: Request, e: ProjectFileError):
    return JSONResponse({"detail": str(e), "file": os.path.basename(e.path)}, status_code=409)

@app.exception_handler(config_store.InvalidSettings)
async def invalid_settings(request: Request, e: config_store.InvalidSettings):
    return JSONResponse({"detail": str(e), "problems": e.problems}, status_code=422)

@app.exception_handler(project_store.RevisionError)
async def revision_error(request: Request, e: project_store.RevisionError):
    return JSONResponse({"detail": str(e), "problems": e.problems}, status_code=422)

class VoicesChanged(HTTPException):
    """409: the request was made with other voices than the saved ones (voice_assets.voices_revision)."""
    def __init__(self, detail: str):
        super().__init__(status_code=409, detail=detail)

@app.exception_handler(VoicesChanged)
async def voices_changed(request: Request, e: VoicesChanged):
    return JSONResponse({"detail": e.detail, "voices_changed": True}, status_code=e.status_code)

class LinesNotReady(HTTPException):
    """409: the lines may not be rendered or exported yet; `named` joins the detail in the reply."""
    def __init__(self, detail: str, **named):
        super().__init__(status_code=409, detail=detail)
        self.named = named

@app.exception_handler(routing.RouteError)
async def route_error(request: Request, e: routing.RouteError):
    return JSONResponse({"detail": str(e), "route_errors": {e.speaker: e.reason}}, status_code=409)

@app.exception_handler(devices.DeviceError)
async def device_error(request: Request, e: devices.DeviceError):
    return JSONResponse({"detail": str(e), "device_error": True}, status_code=409)

@app.exception_handler(LinesNotReady)
async def lines_not_ready(request: Request, e: LinesNotReady):
    return JSONResponse({"detail": e.detail, **e.named}, status_code=e.status_code)

@app.exception_handler(jobs.JobConflict)
async def job_conflict(request: Request, e: jobs.JobConflict):
    return JSONResponse({"detail": str(e), "job": {"id": e.job.id, "kind": e.job.kind}}, status_code=409)

@app.exception_handler(model_manager.ModelError)
async def model_error(request: Request, e: model_manager.ModelError):
    return JSONResponse({"detail": str(e), "model_error": True}, status_code=409)

@app.exception_handler(LineGone)
async def line_gone(request: Request, e: LineGone):
    return JSONResponse({"detail": str(e), "line_gone": True}, status_code=409)

class AnswersWait(Exception):
    """The answers of a script retry could not be put into the lines and stay in its checkpoint."""


_put_error: str | None = None       # why the last _put_retried_parts failed


def _answers_wait() -> str:
    reason = f" ({_put_error})" if _put_error else ""
    return (f"The answers of the last script retry wait: they could not be put into the lines{reason}. Once that is "
            "possible, \"Put them in\" does it without asking the LLM for them again.")


def _put_retried_parts(log) -> dict | None:
    """ProjectManager.put_retried_parts: put the answers of a script retry that wait in its checkpoint into the
    lines and the script. log(message) gets what changed. Raises AnswersWait when that fails."""
    global _put_error
    try:
        report = project_manager.put_retried_parts()
    except (ProjectFileError, OSError) as e:
        _put_error = str(e)
        raise AnswersWait(_answers_wait()) from e
    _put_error = None
    if report and report["new"]:
        log(f"{report['replaced']} line(s) without their speakers were replaced by {report['new']} line(s); every "
            "other line and its clip stay as they were.")
    for place in report["left"] if report else []:
        log(f"{place} was edited since the LLM was asked for it and stays as it is.")
    return report


def _waiting_answers() -> str | None:
    """That the answers of a script retry wait, and why; None when none do, or while a run may still collect them."""
    if project_manager.jobs.active("script"):
        return None
    checkpoint = failed_parts.finished_checkpoint(os.path.join(DATA_DIR, failed_parts.CHECKPOINT))
    return _answers_wait() if checkpoint and "retried" in checkpoint else None


def _require_no_waiting_answers() -> dict | None:
    """Put in the answers of an earlier script retry that still wait (the report of put_retried_parts); 409 when
    that fails. Call it before a retry or a review reads the script or its rows: it would ask for a line that has
    its answer, or drop the answer."""
    try:
        return _put_retried_parts(logger.info)
    except AnswersWait as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


def _resume_lines(when: str):
    """Put right the lines that a script retry, a render or a clip check of another session left unfinished.
    CLAUDE CODE: An unreadable project file must not stop the app: it is where the user recovers."""
    try:
        _put_retried_parts(lambda message: print(f"{when}: {message}"))
    except AnswersWait as e:
        print(f"{when}: {e}")
    try:
        reset = project_manager.reset_interrupted_renders()
        if reset:
            print(f"{when}: {reset} line(s) left 'generating' have the status of their clips again")
        # CLAUDE CODE: The queue of the clip checks lives only in memory.
        resumed = project_manager.resume_interrupted_checks()
        if resumed:
            print(f"{when}: checking {resumed} clip(s) again that were left unchecked")
        # CLAUDE CODE: While an open was interrupted, the lines and the clips may be of two projects.
        if not project_store.interrupted_open(DATA_DIR):
            removed = project_manager.remove_render_leftovers()
            if removed:
                print(f"{when}: deleted {removed} clip(s) that a stopped render left and no line names")
    except (ProjectFileError, OSError) as e:
        print(f"{when}: {e}")

def _follow_earlier_stage(job: jobs.Job, release):
    """Wait for the stage process of `job`, which an earlier run of the app started, and end the job as it ended.
    `release` gives back the models that the process uses."""
    exit_code = None
    try:
        exit_code = jobs.wait_for_stage(DATA_DIR, job.cancel)
        _resume_lines("After the earlier run")
    finally:
        release()
        if exit_code == 0:
            project_manager.jobs.finish(job, "succeeded")
        elif exit_code is None and job.cancel.is_set():
            project_manager.jobs.finish(job, "cancelled")
        else:
            project_manager.jobs.finish(job, "failed", "The run stopped before its end." if exit_code is None else
                                        f"The run failed with return code {exit_code}.")

def _adopt_earlier_stage() -> bool:
    """Whether a script, review or persona process of an earlier run of the app still works on the project; it is a
    job of this app then."""
    kind = jobs.running_stage(DATA_DIR)
    if kind is None:
        return False
    job = project_manager.jobs.adopt(kind, from_earlier_app=True)
    job.log("This run was started before the app was started again, so its output is not shown here.")
    print(f"Startup: {job.running_text}")
    release = models.hold(("text", "voice") if kind == "persona" else ("text",))
    threading.Thread(target=_follow_earlier_stage, args=(job, release), daemon=True).start()
    return True

def _put_right_at_startup():
    """Finish or undo what an earlier run of the app left unfinished in the data root, which this process holds."""
    for restored in project_store.recover_interrupted_saves(DATA_DIR):
        print(f"Startup: brought back the saved project {restored}, which an interrupted save or deletion had moved aside")
    if not _adopt_earlier_stage():
        project_store.remove_write_leftovers(DATA_DIR, CONFIG_PATH)
        _resume_lines("Startup")

# CORS for development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class FileSends:
    """The GET responses that are being sent.

    CLAUDE CODE: The response of a file keeps it open, and Windows does not replace an open
    file. Starlette reads a file to its end even when the client has gone (a stopped
    player), so a response without a client is ended here."""
    active = 0

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return

        async def send_to_client(message):
            if message.get("more_body") and await Request(scope, receive).is_disconnected():
                raise ClientDisconnect()
            await send(message)

        FileSends.active += 1
        try:
            await self.app(scope, receive, send_to_client)
        except ClientDisconnect:
            pass
        finally:
            FileSends.active -= 1

    @classmethod
    async def finished(cls):
        """Wait until there are none, for about a second at most."""
        for _ in range(20):
            if not cls.active:
                return
            await asyncio.sleep(0.05)

app.add_middleware(FileSends)

# --- System Helpers ---

def get_gpu_stats():
    """The memory of the GPU that Knyholos renders on: what this process uses of it (the TTS models), in GB, and what
    all programs do, in GiB like Task Manager. None without a usable GPU.
    CLAUDE CODE: The page polls it, so what all programs use comes from nvidia-smi: torch would make a CUDA context."""
    try:
        setting = config_store.load(CONFIG_PATH).tts.device
    except ProjectFileError:
        setting = "auto"
    try:
        device = devices.resolve(setting)
    except devices.DeviceError:
        return None
    own, total = devices.own_memory(device), device.total_bytes
    stats = {"name": device.name, "allocated_gb": own["allocated"] / 1e9, "reserved_gb": own["reserved"] / 1e9,
             "total_gb": total / 1e9, "allocated_percent": own["allocated"] / total * 100}
    card = (devices.cards() or {}).get(device.uuid)
    if card and card["total_bytes"] and card["used_bytes"] is not None:
        stats.update(device_used_gb=card["used_bytes"] / 1024 ** 3, device_total_gb=card["total_bytes"] / 1024 ** 3,
                     device_used_percent=card["used_bytes"] / card["total_bytes"] * 100)
    return stats

def get_ram_stats():
    """(used GB, total GB) of system RAM across all processes, in GiB like Task Manager."""
    try:
        import psutil
        mem = psutil.virtual_memory()
        return {
            "used_gb": (mem.total - mem.available) / 1024 ** 3,
            "total_gb": mem.total / 1024 ** 3,
            "used_percent": mem.percent,
        }
    except Exception as e:
        logger.debug(f"Could not get RAM stats: {e}")
        return None

def check_disk_space(path, required_gb):
    """Check if disk has enough space. Returns (has_space, free_gb)."""
    try:
        stat = shutil.disk_usage(path)
        free_gb = stat.free / (1024 ** 3)
        return free_gb >= required_gb, free_gb
    except Exception:
        return True, 0

@app.get("/api/system/stats")
async def get_system_stats():
    """Return GPU and Disk statistics."""
    gpu = await run_in_threadpool(get_gpu_stats)     # the first import of torch can take a minute
    # Check root dir for disk space
    has_space, free_gb = check_disk_space(DATA_DIR, 1.0) # 1GB threshold for generic warning
    
    return {
        "gpu": gpu,
        "ram": get_ram_stats(),
        "disk": {
            "free_gb": round(free_gb, 2),
            "low_space": not has_space
        }
    }

RUNTIME_WAIT_SECONDS = 3     # for PyTorch, whose first import takes longer

@app.get("/api/runtime")
async def get_runtime():
    """Where each stage computes: {stage: {"process": {"pid", "name"}, "device", "precision", "detail"}} for the TTS models
    in this process, TinyASR of the clip checks, and the servers of the LLM, Drama 3 and voice design. What the app cannot
    know is null, and `detail` says why. It loads no model and asks no server, so it answers also while they work."""
    config = config_store.effective(CONFIG_PATH)
    here = {"pid": os.getpid(), "name": os.path.basename(sys.executable)}
    servers = {"llm": config["llm"]["base_url"], "drama3": config["tts"]["drama3_url"]}
    local = {"tts": False}      # {stage in this process: whether it is that of the voice design model}
    if routing.design_route(config).provider == "local":
        local["design"] = True
    else:
        servers["design"] = config["tts"]["voice_design_url"]
    # CLAUDE CODE: Persona generation designs with a model in its own process, which reports nothing.
    designs_elsewhere = "design" in local and project_manager.jobs.active("persona") is not None
    if designs_elsewhere:
        del local["design"]
    loaded = {placement.model_id == routing.QWEN_DESIGN_MODEL: placement for placement in tts.placements()}
    device, detail = None, None

    async def next_device():
        nonlocal device, detail
        if all(design in loaded for design in local.values()):
            return
        try:
            device = await asyncio.wait_for(asyncio.to_thread(devices.resolve, config["tts"]["device"]), RUNTIME_WAIT_SECONDS)
            detail = "No model is loaded. The next one goes to this device, and its precision is chosen then."
        except asyncio.TimeoutError:
            detail = "No model is loaded, and PyTorch, which knows the devices, is still being loaded: ask again."
        except devices.DeviceError as e:
            detail = f"No model is loaded, and none can be: {e}"

    stages, _ = await asyncio.gather(asyncio.to_thread(server_stages, servers), next_device())
    for stage, design in local.items():
        placement = loaded.get(design)
        stages[stage] = (runtime_stage(here, placement.device, placement.precision) if placement else
                         runtime_stage(here, device, detail=detail))
    if designs_elsewhere:
        stages["design"] = await asyncio.to_thread(lambda: persona_stage(jobs.stage_pid(DATA_DIR, "persona")))
    stages["tinyasr"] = runtime_stage(here, devices.CPU, "int4", None if tinyasr.is_loaded() else
                                      "Not loaded yet: the first clip check loads it.")
    return {"stages": {stage: stages[stage] for stage in ("tts", "tinyasr", "llm", "drama3", "design")}}

@app.get("/api/readiness")
async def get_readiness(features: Annotated[List[Literal[readiness.FEATURES]], Query(min_length=1)], installed_only: bool = False):
    """Whether these features work: {"ready", "checks": [{"name", "ok", "detail"}]}, and nothing about any other. It asks the
    servers of the settings and makes a short clip with each engine, unless a render or persona generation runs.
    `installed_only`: only the packages, the GPU and ffmpeg, for a time when no server runs."""
    checks = await run_in_threadpool(readiness.checks, project_manager, list(dict.fromkeys(features)), installed_only)
    return {"ready": all(check["ok"] for check in checks), "checks": checks}

# Data Models
class VoiceConfigItem(BaseModel):
    type: Annotated[str, config_store.offered("voice_types")] = "custom"
    voice: Optional[str] = None
    character_style: Optional[str] = ""
    default_style: Optional[str] = ""  # backward compat, prefer character_style
    seed: Optional[int] = Field(default=-1, strict=True, ge=-1, le=config_store.MAX_SEED)
    ref_audio: Optional[str] = None
    ref_text: Optional[str] = None
    adapter_id: Optional[str] = None
    adapter_path: Optional[str] = None
    description: Optional[str] = ""  # what the clip was designed from
    alias_of: Optional[str] = None  # speaker whose voice this speaker reuses
    persona_ref: Optional[str] = None  # per-character reference file from advanced persona generation
    not_same_as: Optional[List[str]] = None  # speakers that the user said are other people

class ChunkUpdate(BaseModel):
    text: Optional[str] = None
    instruct: Optional[str] = None
    speaker: Optional[str] = None
    pause_after: Optional[int] = None

class SaveVoicesRequest(BaseModel):
    revision: str       # voice_assets.voices_revision of the voices that these settings change
    voices: Dict[str, VoiceConfigItem]

def _each_once(uids: List[str]) -> List[str]:
    if len(set(uids)) != len(uids):
        raise ValueError("a line is named more than once")
    return uids

LineUids = Annotated[List[str], AfterValidator(_each_once)]     # in the order in which the lines are rendered

class RenderRequest(BaseModel):
    voice_revision: str     # of the voices that the lines are to be rendered with

class BatchGenerateRequest(RenderRequest):
    model_config = ConfigDict(extra="forbid")
    uids: LineUids
    chunks_version: str     # X-Chunks-Version of the list that the lines were chosen from (GET /api/chunks)

class CheckClipsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uids: Optional[LineUids] = None  # None = every line
    again: bool = False              # also clips whose check has ended, except the accepted ones

class VoiceDesignPreviewRequest(BaseModel):
    description: str
    sample_text: str
    language: Optional[Annotated[str, config_store.offered("languages")]] = None  # None = the book's language

class VoiceDesignSaveRequest(BaseModel):
    """The audio of the new voice is a preview or that of another designed voice."""
    name: str
    description: str
    sample_text: str
    preview_file: Optional[str] = None
    copy_of: Optional[str] = None       # id of a designed voice, whose language the new voice has too
    # The language of the preview, which its reply names; None = the book's language
    language: Optional[Annotated[str, config_store.offered("languages")]] = None

    @model_validator(mode="after")
    def _one_source(self):
        if (self.preview_file is None) == (self.copy_of is None):
            raise ValueError("send either preview_file or copy_of")
        return self

class VoiceDesignUpdateRequest(BaseModel):
    name: str
    description: str
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]    # what the audio says
    preview_file: Optional[str] = None  # new audio; None keeps the clip
    # The language of the preview, as in VoiceDesignSaveRequest
    language: Optional[Annotated[str, config_store.offered("languages")]] = None

class RecordingUpdateRequest(BaseModel):
    name: str
    sample_text: Optional[str] = None   # what the recording says, word for word; None: not known

class LoraTrainingRequest(BaseModel):
    name: str
    dataset_id: str
    epochs: int = 5
    lr: float = 5e-6
    batch_size: int = 1
    lora_r: int = 32
    lora_alpha: int = 128
    gradient_accumulation_steps: int = 8
    language: str = "english"

class LoraTestRequest(BaseModel):
    adapter_id: str
    text: str
    instruct: str = ""

class LoraDatasetSample(BaseModel):
    emotion: str = ""
    text: str

class LoraGenerateDatasetRequest(BaseModel):
    name: str
    description: str  # root voice description
    samples: Optional[List[LoraDatasetSample]] = None  # emotion+text pairs
    texts: Optional[List[str]] = None  # legacy: flat text list (no emotions)
    language: Optional[str] = None

class DatasetSampleGenRequest(BaseModel):
    description: str      # full voice description (root + emotion already combined by frontend)
    text: str
    dataset_name: str     # working directory name
    sample_index: int     # row number
    seed: int = -1        # -1 = random, >= 0 = manual seed

class DatasetBatchGenRequest(BaseModel):
    name: str
    description: str      # root voice description
    samples: List[LoraDatasetSample]
    indices: Optional[List[int]] = None  # which rows to generate (None = all)
    global_seed: int = -1 # -1 = random, >= 0 = same seed for all lines
    seeds: Optional[List[int]] = None  # per-line seeds (overrides global_seed)

class DatasetSaveRequest(BaseModel):
    name: str
    ref_index: int = 0    # which sample to use as ref.wav

class DatasetBuilderCreateRequest(BaseModel):
    name: str

class DatasetBuilderUpdateMetaRequest(BaseModel):
    name: str
    description: str = ""
    global_seed: str = ""

class DatasetBuilderUpdateRowsRequest(BaseModel):
    name: str
    rows: List[dict]  # [{emotion, text, seed}]

class ContextualReviewRequest(BaseModel):
    window_size: int = Field(default=4, ge=1, le=12)     # entries shown on each side of a batch

class GeneratePersonasRequest(BaseModel):
    advanced: bool = False
    batch_size: int = Field(default=40, ge=1, le=200)   # script entries in one discovery request
    speakers: List[str] = []  # CLAUDE CODE: only these speakers; empty = every speaker
    new_only: bool = False  # CLAUDE CODE: only speakers without a voice that can be used (--new-only)
    discovery_only: bool = False  # CLAUDE CODE: advanced discovery only (generate_personas --discovery-only)
    compile_only: bool = False  # CLAUDE CODE: advanced discovery and compilation, no voice design (--compile-only)
    design_only: bool = False  # CLAUDE CODE: advanced voice design of the compiled personas, no LLM (--design-only)

class DescribeVoicesRequest(BaseModel):
    again: bool = False         # also the speakers that have a description (--anew), after a backup
    speakers: List[str] = []    # only these speakers; empty = every speaker

class VoiceTextRequest(BaseModel):
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    ref_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

class CreateVoicesRequest(BaseModel):
    speakers: Optional[List[str]] = None    # None = every speaker of the lines without a voice that can be used

class VersionRequest(BaseModel):
    id: str                                 # of the version beside the voice (voice_maker)

class KeepVoiceRequest(BaseModel):
    name: str

class PreparerConfig(BaseModel):
    audio_filename: str
    output_filename: str = "knyholos_dataset.zip"
    lang: str = "en"
    min_confidence: float = 0.85
    min_snr: int = 25

class BatchPreparerTask(BaseModel):
    audio_filename: str
    output_filename: str

class BatchPreparerRequest(BaseModel):
    tasks: List[BatchPreparerTask]
    lang: str = "en"
    min_confidence: float = 0.85
    min_snr: int = 25

# CLAUDE CODE: Only for the tasks of features that this release does not offer (see deferred). All other work is a
# job (jobs.py).
process_state = {
    "dataset_gen": {"running": False, "logs": []},
    "dataset_builder": {"running": False, "logs": [], "cancel": False},
    "preparer": {"running": False, "logs": [], "cancel": False, "status": "idle", "output_file": None},
    "batch_preparer": {"running": False, "logs": [], "cancel": False, "tasks": [], "current_task_idx": -1},
}

# CLAUDE CODE: The tasks of features that this release does not offer (see deferred).
_DEFERRED_TASKS = {"lora_training": "LoRA training", "dataset_gen": "LoRA training",
                   "dataset_builder": "The dataset builder", "preparer": "The dataset preparer",
                   "batch_preparer": "The dataset preparer"}


# CLAUDE CODE: The jobs have threads of their own. The others of the server answer requests, also those for clips, and
# renders that wait for each other would hold them all.
_JOB_THREADS = anyio.CapacityLimiter(40)


async def _on_a_job_thread(run, *args):
    """run(*args) in one of the _JOB_THREADS; the jobs that wait for one get it in the order of their acceptance."""
    await anyio.to_thread.run_sync(run, *args, limiter=_JOB_THREADS)


def _with_models(work, needs: tuple, not_started: dict | None, failed_before, job: jobs.Job):
    """work(job) with the models `needs`, which stay open while it works. When they cannot be there, the job fails with
    the outputs failed_before(error), else `not_started`, its models have the state "failed", and work is not called."""
    try:
        release = models.acquire(needs, job)
    except model_manager.ModelError as e:
        job.log(f"Error: {e}")
        plan = job.models or {"needs": list(needs), "closes": [], "opens": [], "why": ""}
        job.models = {**plan, "state": "failed"}
        raise jobs.JobFailed(str(e), failed_before(str(e)) if failed_before else not_started)
    except jobs.JobCancelled:
        raise jobs.JobCancelled(not_started)
    try:
        return work(job)
    finally:
        release()


def _start_job(background_tasks: BackgroundTasks, kind: str, work, scope: str = "project",
               not_started: dict | None = None, needs=(), failed_before=None) -> jobs.Job:
    """Do work(job) after the response, as a new job (jobs.JobRegistry.run, also for `not_started`) with the models
    `needs` (_with_models), which the request checked with models.plan.
    CLAUDE CODE: Call it right after the checks of the request, without an await in between: the job excludes other
    work from now on. A check that comes before a backup or other changes needs require_free or _require_project_idle."""
    job = project_manager.jobs.reserve(kind, scope)
    activity_log.add("You", jobs.KINDS[kind].title)
    background_tasks.add_task(_on_a_job_thread, project_manager.jobs.run, job,
                              functools.partial(_with_models, work, tuple(needs), not_started, failed_before), not_started)
    return job


def _start_stage(background_tasks: BackgroundTasks, kind: str, command: List[str], after=None,
                 check=None, before=None, scope: str = "project", needs=()) -> jobs.Job:
    """_start_job for a script, review or persona process (run_process)."""
    return _start_job(background_tasks, kind,
                      functools.partial(run_process, command, after=after, check=check, before=before), scope, needs=needs)


def _script_written():
    """run_process's `check` of a stage that replaces the script: call this before the stage starts."""
    def stamp():
        try:
            found = os.stat(SCRIPT_PATH)
        except FileNotFoundError:
            return None
        return found.st_ino, found.st_mtime_ns, found.st_size

    before = stamp()

    def check():
        written = stamp() not in (None, before)
        return {"script_written": written}, None if written else "The run wrote no script."
    return check


def _voices_made(speakers):
    """run_process's `check` of a persona run that designs the voices of these speakers: call this before it starts."""
    config = config_store.effective(CONFIG_PATH)

    def lacks_voice(speaker, voices):
        try:
            owner = routing.canonical_speaker(speaker, voices)      # nothing makes a voice for an alias
        except routing.RouteError:
            return True
        return bool(persona_stages.speakers_to_voice([owner], voices, config, new_only=True)[0])

    def check():
        voices = read_voices(VOICE_CONFIG_PATH)
        without = [speaker for speaker in sorted(speakers) if lacks_voice(speaker, voices)]
        return {"without_voice": without}, (
            f"{len(without)} speaker(s) have no voice that can be used: {', '.join(without)}." if without else None)
    return check


def _project_busy() -> str | None:
    """What reads or writes the working project in the background, else None.
    CLAUDE CODE: A line's status does not tell: after a crash, or with a damaged config.json at
    startup, a line is "generating" or the check of its take "checking" although nothing works on it."""
    job = project_manager.jobs.active()
    return job.running_text if job else None


def _require_project_idle():
    """409 (JobConflict) while background work uses the project: for work that needs no job, since it is done before
    the reply."""
    job = project_manager.jobs.active()
    if job:
        raise jobs.JobConflict(job)


def _interrupted_open() -> dict | None:
    """project_store.interrupted_open; 409 when that cannot be told."""
    try:
        return project_store.interrupted_open(DATA_DIR)
    except OSError as e:
        raise HTTPException(status_code=409, detail=_unknown_open_message(e))


def _unknown_open_message(error: OSError) -> str:
    return (f"It is not known whether the last opened project is complete: {project_store.OPEN_JOURNAL} "
            f"cannot be read ({error}). Try again.")


def _interrupted_upload_message(journal: dict) -> str:
    return (f"Replacing the book by {journal['upload']} was interrupted: open the backup {journal['backup']} and then "
            "upload again.")


def _require_project_ready():
    """409 while the working project is a mix of two, left by an interrupted open or upload."""
    journal = _interrupted_open()
    if journal is None:
        return
    if journal["upload"]:
        detail = _interrupted_upload_message(journal)
    elif not journal["revision"]:
        detail = "Opening a project was interrupted: open a saved project."
    else:
        backup = f", or open the backup {journal['backup']}" if journal["backup"] else ""
        detail = f"Opening project {journal['revision']} was interrupted: open it again{backup}."
    raise HTTPException(status_code=409, detail=detail)


def _require_settings():
    """409 (ProjectFileError) while config.json or voice_config.json cannot be used. Call it before
    work that reads them starts, and before its backup: one with damaged voices cannot be opened."""
    config_store.load(CONFIG_PATH)
    read_voices(VOICE_CONFIG_PATH)


def _require_current_voices(voice_revision: str):
    """409 unless the saved voices are those that a render was asked for with: one that starts beside a save, or
    from a page that shows older voices, would use a voice that the user does not expect. Call it for every
    render, after _require_settings and before _require_text_integrity."""
    if voice_revision != project_manager.voices_revision():
        raise VoicesChanged("The voices changed: wait for the save and try again.")


def _narration() -> dict:
    """The narration mode of the working project (utils.read_narration)."""
    return read_narration(DATA_DIR)


def _require_multi_voice():
    """409 while the script has one narrator: its lines are not for the review and persona generation."""
    if _narration()["mode"] == "single":
        raise HTTPException(status_code=409, detail=ONE_NARRATOR)


def _require_lines_kept():
    """409 while a change of the lines or their clips would be lost: a script or review run
    replaces chunks.json when it ends, and the backup it took does not have the change."""
    _require_project_ready()
    job = project_manager.jobs.active("script", "review")
    if job:
        raise jobs.JobConflict(job, f"{job.running_text} and will replace the lines: wait until it has finished.")


def _require_text_integrity() -> str:
    """409 while a difference between the book and the lines is neither fixed nor
    approved. Call it for every render and export, a preview included, after the checks that
    the project is complete and idle, and without an await before the work starts. Returns the
    lines_digest of the checked lines. An export must hand it to its job, which reads the lines
    again."""
    project_manager.load_chunks()
    check = project_manager.text_check()
    if check is None:
        return text_integrity.lines_digest([])
    unresolved = [d for d in check["discrepancies"] if not d["approved"]]
    if unresolved:
        raise LinesNotReady(text_integrity.OTHER_BOOK if unresolved[0].get("other_book") else
                            f"{len(unresolved)} text discrepancies are unresolved: settle the differences from the "
                            "book on Script.", discrepancies=unresolved[:5])
    return check["lines_digest"]


def _require_lines_of_this_book():
    """409 while the lines were made from another book: a review would compare them with this one. The text gate
    says the same of them (_require_text_integrity). Call it before the backup of a review."""
    if project_manager.lines_of_another_book():
        raise HTTPException(status_code=409, detail=text_integrity.OTHER_BOOK)


def _require_final(plan=None) -> tuple[str, str]:
    """409 unless the lines can make a final export: the one rule for making one, for its download and for what
    GET /api/exports says. After the text gate no line may lack its speaker (ProjectManager.fallback_rows: renders skip
    them, so only a preview can do without them), and every line needs a current clip whose check does not block
    (ProjectManager.final_refusal; `unready`: {uid: why}). `plan`: ProjectManager.export_plan, when it was made just
    now. Returns (the lines_digest of _require_text_integrity, the timeline of that final)."""
    lines_digest = _require_text_integrity()
    rows = project_manager.fallback_rows()
    if rows:
        raise LinesNotReady(f"{len(rows)} lines lost their speakers in a failed script chunk: choose or keep the speaker of each "
                            "on Script, or make the script again.", fallback_rows=rows[:5])
    plan = plan or project_manager.export_plan()
    refusal = project_manager.final_refusal(plan)
    if refusal:
        raise LinesNotReady(refusal, unready={c["uid"]: why for c, why in plan.problems + plan.unchecked})
    return lines_digest, plan.timeline(allow_partial=False)


def _require_export(kind: str, allow_partial: bool) -> str:
    """409 unless a job of this kind may start to export the lines now, as a final or a preview; returns their
    lines_digest, which the job must compare (_require_text_integrity)."""
    _require_project_ready()
    project_manager.jobs.require_free(kind)
    return _require_text_integrity() if allow_partial else _require_final()[0]


def _require_lines(uids: List[str]):
    """LineGone (409, `line_gone`) while a request names a line that is not there."""
    if set(uids) - {chunk["uid"] for chunk in project_manager.load_chunks()}:
        raise LineGone


def _require_current_lines(request: BatchGenerateRequest):
    """409 when the lines of the request were chosen from a list that is not one of the last that were sent
    (ProjectManager.chunk_list_changes), or when one of them is gone."""
    if not project_manager.knows_chunk_list(request.chunks_version):
        raise LinesNotReady("The lines changed since they were loaded, so nothing was rendered: load them again and "
                            "start the render once more.", lines_changed=True)
    _require_lines(request.uids)


def _without_fallback_rows(uids: List[str]) -> tuple[List[str], List[str]]:
    """(those of the lines `uids` to render, those that have lost their speakers)."""
    lost = set(project_manager.fallback_rows())
    return [uid for uid in uids if uid not in lost], [uid for uid in uids if uid in lost]


def _without_empty_lines(uids: List[str]) -> tuple[List[str], List[str]]:
    """(those of the lines `uids` to render, those without a word: script_check.has_word)."""
    empty = {chunk["uid"] for chunk in project_manager.load_chunks() if not has_word(chunk.get("text", ""))}
    return [uid for uid in uids if uid not in empty], [uid for uid in uids if uid in empty]


def _rendered_here(speakers) -> bool:
    """Whether a model in this process renders one of these speakers."""
    return any(getattr(route, "provider", None) == "local" for route in project_manager.routes(speakers).values())


async def _know_devices():
    """Let a thread import PyTorch, which can take a minute, when a voice is rendered in this process: _require_routes
    asks it for the device and must not wait. Call it before the first check of a render."""
    try:
        needed = _rendered_here(read_voices(VOICE_CONFIG_PATH))
    except (ProjectFileError, OSError):
        return      # the checks say it
    if needed:
        await run_in_threadpool(devices.usable)


def _speakers_of(uids: List[str]) -> set:
    """The speakers of the lines `uids` that have a word."""
    asked = set(uids)
    return {get_speaker(chunk) for chunk in project_manager.load_chunks()
            if chunk["uid"] in asked and has_word(chunk.get("text", ""))}


def _line_needs(uids: List[str]) -> tuple[str, ...]:
    """The models that render the lines `uids`: Drama 3 ("speech"), and the models of a process of the app."""
    routes = project_manager.routes(_speakers_of(uids)).values()
    needs = ("speech",) if any(getattr(route, "engine", None) == "drama3" for route in routes) else ()
    return (*needs, "inside") if any(getattr(route, "provider", None) == "local" for route in routes) else needs


def _require_routes(uids: List[str]):
    """409 while nothing renders the voice of one of the lines `uids` (routing.resolve; all such
    speakers are named), the direction of one is too long (all such lines are named), or this process renders one and
    the device of the settings cannot be used (DeviceError). Call it for every render, after _require_text_integrity and
    _without_fallback_rows, and without an await before the work starts; _know_devices comes before all checks."""
    speakers = _speakers_of(uids)
    errors = project_manager.route_errors(speakers)
    if errors:
        named = "; ".join(str(routing.RouteError(speaker, reason)) for speaker, reason in list(errors.items())[:5])
        more = f"; and {len(errors) - 5} more" if len(errors) > 5 else ""
        raise LinesNotReady(f"Speakers without a voice that can be rendered ({len(errors)}): {named}{more}",
                            route_errors=errors)
    too_long = project_manager.direction_errors(uids)
    if too_long:
        named = "; ".join(f"#{n} ({speaker}): {reason}" for n, speaker, reason in list(too_long.values())[:5])
        more = f"; and {len(too_long) - 5} more" if len(too_long) > 5 else ""
        raise LinesNotReady(f"Lines whose direction is too long ({len(too_long)}): {named}{more}",
                            direction_errors={uid: reason for uid, (_, _, reason) in too_long.items()})
    if _rendered_here(speakers):
        devices.resolve(config_store.load(CONFIG_PATH).tts.device)


def _log_skipped_rows(job: jobs.Job, skipped: List[str], empty: List[str]):
    if empty:
        rows = project_manager.row_numbers()(empty)
        job.log(f"{len(empty)} line(s) are not rendered, because they have no words{rows}.")
    if skipped:
        job.log(
            f"{len(skipped)} line(s) are not rendered, because they lost their speakers in a failed script chunk: "
            "choose or keep the speaker of each on Script.")


def _finish_script_run(log):
    """run_process's `after` of the script stage: a retry leaves its answers to the app."""
    report = _put_retried_parts(log)
    if report is None:
        return
    check = project_manager.text_check()
    for line in text_integrity.summary([d for d in check["discrepancies"] if not d["approved"]]).splitlines():
        log(line)
    if check["fallback_lines"]:
        log(text_integrity.lost_speakers(check["fallback_lines"]))
    if report["left"]:
        raise RuntimeError(f"{len(report['left'])} part(s) were edited since the LLM was asked for them.")


def _failed_lines() -> tuple[int, int, int]:
    """(how many lines without their speakers a script retry asks the LLM for, how many it leaves as they are,
    how many the settings exclude): generate_script.failed_lines."""
    source = _current_source()
    if not source or not failed_parts.finished_checkpoint(os.path.join(DATA_DIR, failed_parts.CHECKPOINT)):
        return 0, 0, 0
    from generate_script import failed_lines
    return failed_lines(DATA_DIR, config_store.effective(CONFIG_PATH), source[0])


def _require_lines_to_retry() -> int:
    """How many lines a script retry asks the LLM for, after the answers that wait were put in; 409 without any."""
    report = _require_no_waiting_answers()
    asked, kept, _ = _failed_lines()
    if asked:
        return asked
    if report and report["new"]:
        detail = "The answers of the last script retry are in the lines now, and no other line can be asked for again."
    else:
        detail = "No line can be asked for again."
    if kept:
        detail += (f" {kept} failed line(s) were edited since the script was written, or the app cannot tell them from "
                   "others with the same words: choose or keep the speaker of each on Script.")
    elif not report:
        detail += (" A retry needs lines that lost their speakers in a script written with the current book, settings "
                   "and character guide.")
    raise HTTPException(status_code=409, detail=detail)


def _backup_before(reason: str, protect: str | None = None) -> str | None:
    """Save the working project as an automatic revision before it is replaced; returns its
    name, or None without any work. Raises RevisionError when that fails: the caller must
    then change nothing. `protect` is the revision about to be opened."""
    try:
        if not project_store.has_work(DATA_DIR):
            return None
        project_manager.save_check_results()
        return project_store.save_auto_revision(DATA_DIR, CONFIG_PATH, reason, protect=protect)
    except (project_store.RevisionError, OSError) as e:
        raise project_store.RevisionError(
            f"The current project could not be backed up, so nothing was changed: {e}") from e


TASK_LOGS_DIR = os.path.join(DATA_DIR, "logs")


def _log_line(text):
    return f"{time.strftime('%H:%M:%S')} {text}\n"


def run_process(command: List[str], job: jobs.Job, after=None, check=None, before=None):
    """The work of a job that is a process of its own: its output goes to the job's log. `before`() runs first; what
    it raises ends the job, and no process starts. `after`(log) runs when the
    process has ended, however it did and also when it could not start or its log cannot be written, and
    before the job ends; the job fails with what it raises. `check`() then returns the job's outputs and what of the
    promised output is missing (None when all is there): exit code 0 alone is no success. Raises JobFailed or
    JobCancelled.

    CLAUDE CODE: The output is also saved to logs/<kind>_<start time>.log, with the
    time of each line: the in-memory logs keep only the last lines and are gone after
    a restart."""
    if before:
        before()
    logger.info(f"Starting {job.kind}: {' '.join(command)}")
    log_file, errors, log_errors = None, [], []

    def log_line(message):
        if progress := read_progress_line(message):
            job.report(**progress)
            return
        job.log(message)
        if log_file:
            log_file.write(_log_line(message))
            log_file.flush()

    def log(message):
        try:
            log_line(message)
        except OSError as e:
            log_errors.append(e)

    def attempt(step):
        try:
            return step()
        except Exception as e:
            logger.error(f"Error running {job.kind}: {e}")
            errors.append(str(e))

    def run():
        nonlocal log_file
        try:
            os.makedirs(TASK_LOGS_DIR, exist_ok=True)
            log_path = os.path.join(TASK_LOGS_DIR, f"{job.kind}_{time.strftime('%Y%m%d_%H%M%S')}.log")
            log_file = open(log_path, "a", encoding="utf-8")
            log_file.write(_log_line(f"$ {' '.join(command)}"))
        except OSError as e:
            raise RuntimeError(f"the task's log file cannot be written: {e}") from e
        return _stream_subprocess_to_logs(command, BASE_DIR, log_line, job.cancel.is_set)

    return_code = attempt(run)
    if after:
        attempt(lambda: after(log))
    outputs, missing = (attempt(check) if check else None) or ({}, None)
    end = None
    if errors:
        for error in reversed(errors):
            log(f"Error: {error}")
        end = jobs.JobFailed(errors[0], outputs)
    elif return_code == 0 and missing:
        log(f"Error: {missing}")
        end = jobs.JobFailed(missing, outputs)
    elif return_code == 0:
        log(f"Task {job.kind} completed successfully.")
    elif job.cancel.is_set():
        log(f"Task {job.kind} cancelled.")
        end = jobs.JobCancelled(outputs)
    else:
        log(f"Task {job.kind} failed with return code {return_code}.")
        end = jobs.JobFailed(" ".join(filter(None, (f"The process ended with return code {return_code}.", missing))),
                             outputs)
    try:
        if log_file:
            log_file.close()
    except OSError as e:
        log_errors.append(e)
    if log_errors:
        logger.error(f"The log of {job.kind} cannot be written: {log_errors[0]}")
        job.log(f"Error: the task's log file cannot be written: {log_errors[0]}")
    if end:
        raise end
    return outputs


def _stream_subprocess_to_logs(command: List[str], cwd: str, log, cancelled, log_prefix: str = "") -> int:
    """Run a subprocess and call log(line) for each line of its merged stdout/stderr. It is stopped when
    cancelled() is true, and when log raises, which this raises too.

    Uses a reader thread + Queue so the drain loop can check cancelled()
    between reads without any platform-specific I/O multiplexing (e.g. no
    select.select(), which does not work on Windows pipes).

    Returns the process exit code.
    """
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        # CLAUDE CODE: Decode with the same encoding the child is forced to write.
        # With the locale default, one non-ASCII character in the output
        # (e.g. an LLM response preview) can kill the reader thread under a
        # non-UTF-8 locale, freezing the logs while the task keeps running.
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=paths.child_env(),
    )

    log_queue: queue.Queue = queue.Queue()

    def _reader(stream, q):
        try:
            for line in stream:
                q.put(line)
        finally:
            q.put(None)

    reader = threading.Thread(target=_reader, args=(process.stdout, log_queue), daemon=True)
    reader.start()

    try:
        while True:
            if cancelled():
                process.terminate()
            try:
                line = log_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if line is None:
                break
            log_line = line.strip()
            if log_line:
                log(f"{log_prefix}{log_line}")
    except Exception:
        # CLAUDE CODE: The task ends here (its log cannot be written), so its process must
        # not go on changing the project's files.
        process.terminate()
        raise
    finally:
        reader.join()
        process.stdout.close()
        process.wait()
    return process.returncode


# Endpoints

# CLAUDE CODE: a page is asked for again at every load, since its scripts and their names change with it.
_PAGE_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}

@app.get("/")
async def read_index():
    """The page: the build of web/."""
    path = os.path.join(STATIC_DIR, "app", "index.html")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="The page is not built: run npm run build in web/.")
    return FileResponse(path, headers=_PAGE_HEADERS)

@app.get("/favicon.ico")
async def read_favicon():
    favicon_path = os.path.join(paths.REPO_DIR, "icon.png")
    if os.path.exists(favicon_path):
        return FileResponse(favicon_path, media_type="image/png")
    raise HTTPException(status_code=404, detail="Favicon not found")

@app.get("/api/instance")
async def get_instance():
    """The data root and config file this server works on."""
    return {"data_dir": DATA_DIR, "config_path": CONFIG_PATH,
            "test_instance": os.path.exists(os.path.join(DATA_DIR, paths.TEST_MARKER))}

def _read_state() -> dict:
    """state.json of the data root; {} when it is missing or unreadable."""
    try:
        state = read_json(os.path.join(DATA_DIR, "state.json"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _current_source() -> tuple[str, str] | None:
    return project_book(DATA_DIR)


def _note_review(backup: str | None):
    """state.json names the backup that the last speaker check took ("reviewed_from"), which
    GET /api/script/review_changes compares the lines with; None drops it."""
    state = _read_state()
    if not state or state.get("reviewed_from") == backup:     # a state.json that cannot be read is left as it is
        return
    state.pop("reviewed_from", None)
    if backup:
        state["reviewed_from"] = backup
    atomic_json_write(state, os.path.join(DATA_DIR, "state.json"))


def _details(state: dict | None = None) -> dict:
    """The details of the audiobook: those saved in state.json, else the defaults; the title's default is the book's
    file name without its ending."""
    state = _read_state() if state is None else state
    saved = state.get("details") if isinstance(state.get("details"), dict) else {}
    book = str(state.get("input_file_path") or "")
    defaults = {"title": os.path.splitext(os.path.basename(book))[0], "author": "", "narrator": "", "year": "",
                "description": "", "chapter_per_line": False}
    return {name: saved[name] if isinstance(saved.get(name), type(default)) else default
            for name, default in defaults.items()}


class DetailsRequest(BaseModel):
    """What is left out keeps its value."""
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = None
    author: Optional[str] = None
    narrator: Optional[str] = None
    year: Optional[str] = None
    description: Optional[str] = None
    chapter_per_line: Optional[bool] = None


@app.get("/api/project/details")
async def get_project_details():
    return _details()


@app.put("/api/project/details")
async def save_project_details(request: DetailsRequest):
    _require_project_ready()
    return _details(project_manager.save_details(request.model_dump(exclude_none=True)))


def _with_prompt_texts(config: dict) -> dict:
    """`config` with the prompts it leaves empty as they are shipped for its language."""
    prompts = config["prompts"]
    if not all(prompts.values()):
        prompts.update({name: text for name, text in config_store.shipped_prompts(config["language"]).items()
                        if not prompts[name]})
    return config

@app.get("/api/config")
async def get_config():
    """The settings and the current book ("uploaded_sha256": the digest of its file as it was uploaded, before its text
    was taken from it). 409 for an invalid config.json, with `config`: the
    settings that a save starts from."""
    source = _current_source()
    book = {"current_file": os.path.basename(source[0]) if source else None,
            "source_id": source[1] if source else None,
            "uploaded_sha256": _read_state().get("uploaded_sha256") if source else None}
    try:
        return {**_with_prompt_texts(config_store.effective(CONFIG_PATH)), **book}
    except config_store.ConfigError as e:
        if e.usable is None:
            raise
        return JSONResponse({"detail": "config.json is invalid: save Settings again.", "problems": e.problems,
                             "config": _with_prompt_texts(e.usable.model_dump()), **book}, status_code=409)

@app.get("/api/capabilities")
async def get_capabilities():
    """What this release offers: the languages, clone engines, voice types and TTS modes that the
    settings and the voices accept. Everything else is refused. `preset_voices`: the ready-made voices
    of a voice of type custom. `limits`: the smallest and largest value of each number in the settings."""
    return {**config_store.CAPABILITIES, "preset_voices": list(stage_plan.PRESET_VOICES),
            "limits": config_store.limits()}

@app.get("/api/default_prompts")
async def get_default_prompts(language: Annotated[str, config_store.offered("languages")]):
    """The prompts shipped for books in `language`, and in `generation` the default generation settings."""
    return {**config_store.shipped_prompts(language), "generation": config_store.GenerationConfig().model_dump()}

@app.post("/api/config")
async def save_config(partial: Dict[str, Any]):
    """Save the settings in the request; those it leaves out keep their values."""
    try:
        config_store.load(CONFIG_PATH)
        was_unusable = False
    except config_store.ConfigError:
        was_unusable = True
    checked_before = not was_unusable and config_store.load(CONFIG_PATH).tts.check_clips
    project_manager.reset_engine(lambda: config_store.save(CONFIG_PATH, partial))
    # CLAUDE CODE: Without usable settings no clip check can be queued again at startup or after an open.
    if was_unusable and not _project_busy():
        _resume_lines("Settings saved")
    elif checked_before != (check_clips := config_store.load(CONFIG_PATH).tts.check_clips):
        _queue_unheard_clips() if check_clips else project_manager.drop_checks()
    return {"status": "saved"}

def _queue_unheard_clips():
    """CLAUDE CODE: The checks were turned on: queue those of the current takes that nobody heard
    (ProjectManager.resume_interrupted_checks), unless a script or review run is about to replace the lines."""
    try:
        if project_store.interrupted_open(DATA_DIR) or project_manager.jobs.active("script", "review"):
            return
        queued = project_manager.resume_interrupted_checks()
    except (ProjectFileError, OSError) as e:
        print(f"Clip checks turned on: {e}")
        return
    if queued:
        print(f"Clip checks turned on: checking {queued} clip(s) that nobody heard yet")

@app.post("/api/config/impact")
async def config_impact(partial: Dict[str, Any]):
    """How many rendered lines POST /api/config with this body would make stale; in `route_errors` the
    speakers that nothing would render then, with the reasons, and in `loses_route` those of them
    that something renders now. Saves nothing."""
    config = config_store.after_save(CONFIG_PATH, partial).model_dump()
    return {**project_manager.lines_made_stale(config), **project_manager.routes_lost(config)}

class _HTMLTextExtractor(HTMLParser):
    """The text of an XHTML document: blocks on lines of their own, the cells of a table row on one line.
    close() raises EpubError when the document ends in a part that has no text, such as a comment."""
    # CLAUDE CODE: These tags always start a new line, so "</p>\n<p>" is a blank line.
    BLOCK_TAGS = frozenset({
        'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'li', 'blockquote', 'br', 'hr', 'tr', 'section', 'article',
    })
    # CLAUDE CODE: What else HTML displays as a block. These tags, and the end of every block, start a new
    # line only where the text has no line break yet.
    OTHER_BLOCK_TAGS = frozenset({
        'address', 'aside', 'caption', 'center', 'dd', 'details', 'dialog', 'dir', 'dl', 'dt', 'fieldset',
        'figcaption', 'figure', 'footer', 'form', 'header', 'hgroup', 'legend', 'main', 'menu', 'nav', 'ol',
        'optgroup', 'option', 'pre', 'search', 'summary', 'table', 'tbody', 'tfoot', 'thead', 'ul',
    })
    # CLAUDE CODE: A space stands between the cells of a row, also where the file has a line break there:
    # a number alone on its line is a chapter heading (book_structure).
    CELL_TAGS = frozenset({'td', 'th'})
    # CLAUDE CODE: 'title' holds the document title from <head>; HTMLParser reports it as
    # data, so without skipping it every chapter's title is read into the book text.
    SKIP_TAGS = frozenset({'style', 'script', 'title'})

    def __init__(self):
        super().__init__()
        self.parts = []
        self._pending_newline = False
        self._block_edge = False    # a line break is needed if there is none
        self._new_cell = False
        self._after_cell = False
        self._after_br = False
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.rpartition(':')[2]    # "h:p" is a p
        self._after_cell = False
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
        elif tag in self.BLOCK_TAGS:
            self._after_br = tag == 'br' and not self._pending_newline
            self._pending_newline = True
        elif tag in self.OTHER_BLOCK_TAGS:
            self._block_edge = True
        elif tag in self.CELL_TAGS:
            self._new_cell = True

    def handle_endtag(self, tag):
        tag = tag.rpartition(':')[2]
        self._after_cell = tag in self.CELL_TAGS
        if tag in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag in self.BLOCK_TAGS or tag in self.OTHER_BLOCK_TAGS:
            self._block_edge = True

    def unknown_decl(self, data):
        if data.startswith('CDATA['):
            self.handle_data(data[len('CDATA['):])

    def close(self):
        # CLAUDE CODE: The parser has not read on from an open comment, and would drop the text after it.
        if self.rawdata.startswith('<!--'):
            raise EpubError("a comment in it has no end")
        if self._skip_depth > 0:
            raise EpubError("a title, style or script in it has no end")
        super().close()

    def _on_new_line(self):
        for part in reversed(self.parts):
            if part.strip(' \t\r'):
                return part.rstrip(' \t\r').endswith('\n')
        return True

    def handle_data(self, data):
        if self._skip_depth > 0 or (self._after_cell and data.isspace()):
            return
        if self._after_br:
            # CLAUDE CODE: A file can go on in a new line after <br/>. Both together are one line
            # break: a blank line would end the paragraph.
            data = data.lstrip(' \t\r\n')
            self._after_br = False
        if self._pending_newline:
            if self.parts:
                self.parts.append('\n')
            self._pending_newline = self._block_edge = False
        elif self._block_edge:
            text = data.lstrip()
            if '\n' in data[:len(data) - len(text)] or self._on_new_line():
                self._block_edge = False
            elif text:
                self.parts.append('\n')
                self._block_edge = False
        elif self._new_cell and self.parts and not (self.parts[-1][-1:].isspace() or data[:1].isspace()):
            self.parts.append(' ')
        self._new_cell = False
        self.parts.append(data)

    def get_text(self):
        return ''.join(self.parts)


class EpubError(ValueError):
    """An EPUB that cannot be read completely."""


# CLAUDE CODE: A small zip can unpack to more than the memory holds. A long novel has a few MB of XHTML.
MAX_EPUB_TEXT_BYTES = 200_000_000
MAX_EPUB_PACKAGE_BYTES = 20_000_000     # each XML file that says where the text is

_XML_ENCODING = re.compile(rb"""\s*<\?xml\b[^>]*?\bencoding\s*=\s*["']([\w.:-]+)""")
_META_ENCODING = re.compile(rb"""<meta\b[^>]*?\bcharset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)


def _decode_document(data: bytes) -> str:
    """The text of an XHTML or HTML file by its byte order mark, else by the encoding that it names,
    else by UTF-8. EpubError when that is not its encoding."""
    named, encoding = None, "utf-8"
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8):]
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        named = _XML_ENCODING.match(data)
        if not named:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                # CLAUDE CODE: Only here: XHTML readers ignore the tag, so nobody sees a wrong one in a UTF-8 file.
                named = _META_ENCODING.search(data)
        if named:
            encoding = named[1].decode()
    with contextlib.suppress(LookupError, UnicodeError):
        # CLAUDE CODE: As browsers do: a file that names ISO-8859-1 can have the quotation marks of Windows-1252.
        text = data.decode("cp1252" if codecs.lookup(encoding).name == "iso8859-1" else encoding)
        # CLAUDE CODE: UTF-16 read as UTF-8 has a "\0" beside each letter; a file that wrongly names UTF-16
        # becomes Chinese letters without a tag. Neither is an error for decode().
        if "\0" not in text and (not named or "<" in text):
            return text
    raise EpubError(f"its text is not {encoding}")


def epub_chapters(path: str) -> list[tuple[str, str]]:
    """[(file in the EPUB, its text)] of the documents in the EPUB's reading order (the spine of its
    package), without those that have no text. EpubError when the package or one of them is missing, or
    cannot be read."""
    with zipfile.ZipFile(path) as zf:
        files = {_epub_file_name(info): info for info in zf.infolist()}

        def read(name):
            # CLAUDE CODE: The size in the zip directory can be wrong; without a limit all of it is unpacked.
            with zf.open(files[name]) as f:
                return f.read(files[name].file_size)

        def read_xml(name):
            if name not in files:
                raise EpubError(f"it has no {name}")
            if files[name].file_size > MAX_EPUB_PACKAGE_BYTES:
                raise EpubError(f"{name} is too large ({files[name].file_size / 1e6:.0f} MB)")
            try:
                return ET.fromstring(read(name))
            except ET.ParseError as e:
                raise EpubError(f"{name} is no XML ({e})") from e

        rootfile = read_xml("META-INF/container.xml").find(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise EpubError("META-INF/container.xml names no package")
        opf_path = unicodedata.normalize("NFC", rootfile.get("full-path"))
        package = read_xml(opf_path)
        ns = package.tag.split("}")[0] + "}" if "}" in package.tag else ""
        manifest = {item.get("id"): (item.get("href") or "", item.get("media-type") or "")
                    for item in package.iterfind(f".//{ns}item")}

        encrypted = set()
        if "META-INF/encryption.xml" in files:
            encryption = read_xml("META-INF/encryption.xml")
            for reference in encryption.iter("{http://www.w3.org/2001/04/xmlenc#}CipherReference"):
                name = posixpath.normpath(unquote(reference.get("URI") or "").lstrip("/"))
                encrypted.add(unicodedata.normalize("NFC", name))

        documents, missing = [], []
        for itemref in package.iterfind(f".//{ns}itemref"):
            item_id = itemref.get("idref")
            href, media_type = manifest.get(item_id, ("", ""))
            if not href:
                missing.append(f"{item_id} (no file in the manifest)")
                continue
            url_path = href.split("#")[0]
            is_html = "html" in media_type.lower() or url_path.lower().endswith((".xhtml", ".html", ".htm"))
            if not is_html and media_type.lower().startswith("image/"):
                logger.info(f"EPUB: skipped {href} ({media_type}): not a text")
                continue
            # CLAUDE CODE: The href is a URL, but some zips have the file under the encoded name ("ch%201.xhtml").
            names = [unicodedata.normalize("NFC", posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), path)))
                     for path in (unquote(url_path), url_path)]
            name = names[1] if names[0] not in files and names[1] in files else names[0]
            if not is_html:
                missing.append(f"{name} ({media_type or 'no media type'}: the app reads only XHTML)")
            elif name not in files:
                missing.append(name)
            elif name in documents:
                logger.info(f"EPUB: {name} is in the reading order again: read once")
            else:
                documents.append(name)
        # CLAUDE CODE: Only these: many books without copy protection have obfuscated fonts.
        if encrypted.intersection(documents):
            raise EpubError("the book is copy-protected: its text is encrypted")
        size = sum(files[name].file_size for name in documents)
        if size > MAX_EPUB_TEXT_BYTES:
            raise EpubError(f"its text is too large ({size / 1e6:.0f} MB)")

        chapters = []
        for name in documents:
            extractor = _HTMLTextExtractor()
            try:
                extractor.feed(_decode_document(read(name)))
                extractor.close()
            except EpubError as e:
                missing.append(f"{name} ({e})")
                continue
            # CLAUDE CODE: Windows saves "\r\n" in a text as a blank line, which ends a paragraph.
            # The parser also makes an "\r" of "&#13;", which can stand before "\r\n".
            text = re.sub(r'\r+\n', '\n', extractor.get_text()).strip()
            if text:
                chapters.append((name, text))
            else:
                logger.info(f"EPUB: {name} has no text")
        if missing:
            raise EpubError(f"the EPUB is incomplete. Missing or unreadable: {'; '.join(missing)}")
    return chapters


def _epub_file_name(info: zipfile.ZipInfo) -> str:
    """The name of a file in an EPUB, which is UTF-8 by its standard. zipfile reads a name without the
    zip's UTF-8 flag as cp437; macOS saves "й" as two characters."""
    name = info.filename
    if not info.flag_bits & 0x800:
        with contextlib.suppress(UnicodeError):
            name = name.encode("cp437").decode("utf-8")
    return unicodedata.normalize("NFC", name)


def _convert_upload(upload_path: str) -> str:
    """The file to keep for an uploaded book: an EPUB's text in a new .txt file next
    to it, else the upload itself, which must be UTF-8. A .txt has its markup stripped.

    CLAUDE CODE: Plain-text book exports can carry HTML entities and image markers, which TTS
    would read aloud, and EPUBs soft hyphens, which hide a heading (script_check.strip_markup)."""
    from script_check import strip_markup
    stem, ext = os.path.splitext(upload_path)
    if ext.lower() == '.epub':
        try:
            text = strip_markup("\n\n".join(text for _, text in epub_chapters(upload_path)))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Failed to process EPUB: {e}")
        if not text.strip():
            raise HTTPException(status_code=400, detail="No readable text content found in EPUB.")
        txt_path = stem + '.txt'
        with open(txt_path, 'w', encoding='utf-8') as f:
            f.write(text)
        return txt_path
    try:
        with open(upload_path, 'r', encoding='utf-8') as f:
            text = f.read()
    except UnicodeDecodeError as e:
        raise HTTPException(status_code=400, detail="The book is not a UTF-8 text: save it with the encoding UTF-8 and "
                                                    "upload it again.") from e
    if ext.lower() == '.txt' and strip_markup(text) != text:
        with open(upload_path, 'w', encoding='utf-8', newline='') as f:
            f.write(strip_markup(text))
    return upload_path


def _clear_voices():
    """Another book: none of its speakers has a voice before the user, or persona generation, gives it one, also
    when its name is that of a speaker of the book before; the descriptions of the voices go with them. The clips and
    their library entries stay. Call it only after the backup."""
    if read_voices(VOICE_CONFIG_PATH):
        atomic_json_write({}, VOICE_CONFIG_PATH)
    remove_with_retries(os.path.join(DATA_DIR, voice_descriptions.FILE))


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    _require_project_ready()
    _require_project_idle()
    name = os.path.basename(file.filename)
    if name in ("", ".", ".."):
        raise HTTPException(status_code=400, detail="The uploaded file has no name.")
    # CLAUDE CODE: Not splitext for these two: a name such as ".epub" has no extension to it.
    ext = next((e for e in (".epub", ".txt") if name.lower().endswith(e)), os.path.splitext(name)[1])
    stored_name = name[:-len(ext)] + ".txt" if ext == ".epub" else name
    problem = project_store.book_name_problem(DATA_DIR, stored_name)
    if problem:
        raise HTTPException(status_code=400,
                            detail=f'The file name "{name}" cannot be used: {problem}. Rename the file.')
    backup = None
    journalled = False      # from the first change of the project until the new book is the current one

    incoming_dir = os.path.join(UPLOADS_DIR, ".incoming")
    upload_stem = os.path.join(incoming_dir, uuid.uuid4().hex)
    upload_path = upload_stem + ext
    try:
        os.makedirs(incoming_dir, exist_ok=True)
        try:
            async with aiofiles.open(upload_path, 'wb') as out_file:
                await out_file.write(await file.read())
            # CLAUDE CODE: Other requests were served while the file was read.
            _require_project_ready()
            _require_project_idle()
            uploaded_sha256 = file_sha256(upload_path)      # _convert_upload can write over the file
            converted_path = _convert_upload(upload_path)
            book_id = source_id(converted_path)
            state, current = _read_state(), _current_source()
            # CLAUDE CODE: The same book can be uploaded again, also when its file is gone: its folder names it.
            another_book = book_id not in (os.path.basename(os.path.dirname(state.get("input_file_path") or "")),
                                           current and current[1])
            if another_book:    # what _clear_voices reads: 409 before anything changes
                read_voices(VOICE_CONFIG_PATH)
            if current is None or current[1] != book_id:
                backup = _backup_before("before another book was loaded")
            # CLAUDE CODE: A folder per content id: a new text never overwrites another book,
            # even under the same name.
            book_dir = os.path.join(UPLOADS_DIR, book_id)
            os.makedirs(book_dir, exist_ok=True)
            file_path = os.path.join(book_dir, stored_name)
            os.replace(converted_path, file_path)
        finally:
            # The .txt is what _convert_upload writes for an EPUB, also when it fails part way.
            for path in (upload_path, upload_stem + ".txt"):
                if os.path.exists(path):
                    os.remove(path)

        # CLAUDE CODE: The narration mode and the voices belong to the book's script. The voices go first: after a
        # stop in between, the next upload of the new book is still that of another one.
        if another_book:
            journalled = backup is not None and project_store.begin_upload(DATA_DIR, backup, name)
            state.pop("narration", None)
            state.pop("details", None)
            state.pop("reviewed_from", None)
            _clear_voices()
            project_manager.forget_confirmed_hearings()
            project_manager.exports.forget()
        # The book becomes current only once its text is in place.
        state.update(input_file_path=file_path, uploaded_sha256=uploaded_sha256)
        atomic_json_write(state, os.path.join(DATA_DIR, "state.json"))
        if journalled:
            project_store.end_upload(DATA_DIR)
    except OSError as e:    # a file in use, a full disk
        detail = (_interrupted_upload_message({"upload": name, "backup": backup}) if journalled
                  else f"The book {name} was not made the current one: upload it again.")
        raise HTTPException(status_code=500, detail=f"{detail} Cause: {e}") from e

    return {"filename": stored_name, "path": file_path, "source_id": book_id, "backup": backup,
            "voice_revision": project_manager.voices_revision() if another_book else None}   # None: the voices stay

class GenerateScriptRequest(BaseModel):
    source_id: str
    only_failed: bool       # retry the lines that lost their speakers, instead of a new script
    single_speaker: bool = False
    speaker_name: str = "Narrator"
    instruct: str = "Neutral narration."

    @model_validator(mode="after")
    def _one_speaker_has_no_retry(self):
        if self.single_speaker and self.only_failed:
            raise ValueError("only_failed must be false with single_speaker, which never loses a speaker")
        return self

@app.post("/api/generate_script")
async def generate_script(background_tasks: BackgroundTasks, request: GenerateScriptRequest):
    """Write a new script, which replaces every line, or with only_failed ask the LLM again only for the lines
    without their speakers (retry_lines in GET /api/project/status) and keep all others."""
    _require_project_ready()
    _require_project_idle()
    source = _current_source()
    if not source:
        raise HTTPException(status_code=400, detail="No input file selected")
    input_file, current_id = source
    if request.source_id != current_id:
        raise HTTPException(status_code=409,
                            detail="The book changed since it was selected: select it again or reload the page.")
    _require_settings()
    retry_lines = _require_lines_to_retry() if request.only_failed else 0

    cmd = [sys.executable, "-u", "generate_script.py", input_file]
    if request.single_speaker:
        cmd += [
            "--single-speaker",
            "--speaker-name", request.speaker_name or "Narrator",
            "--instruct", request.instruct or "Neutral narration.",
        ]
    if request.only_failed:
        cmd.append("--only-failed")
    needs = () if request.single_speaker else ("text",)
    models.plan(needs)
    backup = _backup_before("before the missing speakers were asked for" if request.only_failed
                            else "before the script was made again")
    if not request.only_failed:
        _note_review(None)
    job = _start_stage(background_tasks, "script", cmd, _finish_script_run, _script_written(),
                       scope="lost_speakers" if request.only_failed else "project", needs=needs)
    return {"status": "started", "job_id": job.id, "backup": backup, "retry_lines": retry_lines}

@app.post("/api/review_script")
async def review_script(background_tasks: BackgroundTasks):
    _require_project_ready()
    _require_project_idle()
    _require_multi_voice()
    if not os.path.exists(SCRIPT_PATH):
        raise HTTPException(status_code=400, detail="No annotated script found. Generate a script first.")
    _require_settings()
    _require_lines_of_this_book()
    _require_no_waiting_answers()

    models.plan(("text",))
    backup = _backup_before("before the speakers were checked")
    _note_review(backup)
    job = _start_stage(background_tasks, "review", [sys.executable, "-u", "review_script.py"],
                       check=_script_written(), needs=("text",))
    return {"status": "started", "job_id": job.id, "backup": backup}

@app.post("/api/review_script_contextual")
async def review_script_contextual(request: ContextualReviewRequest, background_tasks: BackgroundTasks):
    _require_project_ready()
    _require_project_idle()
    _require_multi_voice()
    if not os.path.exists(SCRIPT_PATH):
        raise HTTPException(status_code=400, detail="No annotated script found. Generate a script first.")
    _require_settings()
    _require_lines_of_this_book()
    _require_no_waiting_answers()

    script_entries = []
    try:
        with open(SCRIPT_PATH, "r", encoding="utf-8") as f:
            script_entries = json.load(f)
    except (json.JSONDecodeError, ValueError, OSError):
        script_entries = []
    total_entries = len(script_entries)

    review_batch_size = config_store.load(CONFIG_PATH).generation.review_batch_size
    from review_script import plan_review_batches
    estimated_calls = len(plan_review_batches(script_entries, review_batch_size))
    models.plan(("text",))
    backup = _backup_before("before the speakers were checked")
    _note_review(backup)
    job = _start_stage(background_tasks, "review",
                       [sys.executable, "-u", "review_script.py", "--context-window", str(request.window_size)],
                       check=_script_written(), needs=("text",))
    return {
        "status": "started",
        "job_id": job.id,
        "backup": backup,
        "mode": "contextual",
        "window_size": request.window_size,
        "batch_size": review_batch_size,
        "total_entries": total_entries,
        "estimated_calls": estimated_calls,
    }

@app.get("/api/annotated_script")
async def get_annotated_script():
    """Return the current working annotated_script.json."""
    if not os.path.exists(SCRIPT_PATH):
        raise HTTPException(status_code=404, detail="No annotated script found")
    with open(SCRIPT_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

@app.get("/api/status/{task_name}")
async def get_status(task_name: str):
    """The latest job of the task (jobs.KINDS). `running` is true from the request that started it until its end,
    which `state` and `error` tell; `job_id` is null when there was none."""
    if task_name in _DEFERRED_TASKS:
        raise _not_available(_DEFERRED_TASKS[task_name])
    if task_name not in jobs.TASKS:
        raise HTTPException(status_code=404, detail="Task not found")
    job = project_manager.jobs.latest(task_name)
    if job is None:
        return {"running": False, "logs": [], "cancel": False, "job_id": None, "state": None, "error": None,
                "outputs": {}}
    # CLAUDE CODE: The state first: a job that ends meanwhile then has its last lines in the logs.
    state = job.state
    return {"running": state in ("queued", "running"), "logs": list(job.logs), "cancel": job.cancel.is_set(),
            "job_id": job.id, "state": state, "error": job.error, "outputs": job.outputs}

def _job(job_id: str) -> jobs.Job:
    job = project_manager.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="There is no such job (any more)")
    return job

@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    """One job: its `state` is queued, running, succeeded, failed or cancelled."""
    return _job(job_id).summary()

@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    """Ask one job to stop, whatever else runs. What it has finished stays; its `state` tells when it has ended."""
    job = _job(job_id)
    if not project_manager.jobs.cancel(job_id):
        return {"status": "ended", "job_id": job_id, "state": job.state}
    activity_log.add("You", f"Stopped: {jobs.KINDS[job.kind].title}")
    if job.kind == "clip_check":
        project_manager.cancel_checks()
    return {"status": "cancelling", "job_id": job_id, "state": job.state}

@app.get("/api/jobs")
async def get_jobs():
    """The jobs that have not ended, and the last ended one of each kind, without their logs."""
    return project_manager.jobs.overview()

@app.get("/api/activity")
async def get_activity(since: int = 0):
    """What happened after the entry number `since` (activity.Activity.since)."""
    return activity_log.since(since)

def _record_needs() -> tuple[str, ...]:
    """The models that "Record the rest" needs: by its lines, and while the script is not divided into lines,
    by the engine of clone voices."""
    try:
        to_render = project_manager.stages()["to_render"]
        if to_render is not None:
            return _line_needs(to_render)
    except (ProjectFileError, OSError):
        pass        # the project status says it
    return ("speech",) if config_store.effective(CONFIG_PATH)["tts"]["clone_engine"] == "drama3" else ("inside",)

def _models_overview(record: tuple) -> dict:
    ram = get_ram_stats()
    actions = {"script": ("text",), "review": ("text",), "describe": ("text",), "create": _design_needs(),
               "record": record, "line": record}
    plans = {}
    for action, plan in models.plans(actions).items():
        if isinstance(plan, model_manager.ModelError):
            plans[action] = {"needs": list(actions[action]), "closes": [], "opens": [], "why": "", "problem": str(plan)}
        else:
            plans[action] = {"needs": list(plan.needs), "closes": list(plan.closes), "opens": list(plan.opens),
                             "why": plan.why}
    return {"can_open": config_store.can_open_models(), "card": models.card(),
            "ram": ram and {"used_gb": round(ram["used_gb"], 1), "total_gb": round(ram["total_gb"], 1)},
            "disk_free_gb": round(check_disk_space(DATA_DIR, 0)[1], 1), "models": models.rows(), "plans": plans}

@app.get("/api/models")
async def get_models():
    """The models that the settings use or that are open, the graphics card, and what each action would close and open.
    Opens nothing and loads no PyTorch."""
    record = _record_needs()        # reads the project, so not in a thread
    return await run_in_threadpool(_models_overview, record)

@app.post("/api/models/{model_id}/close")
async def close_model(model_id: str):
    """Close an open model that no work uses."""
    if model_id not in model_manager.NAMES:
        raise HTTPException(status_code=404, detail="There is no such model")
    await run_in_threadpool(models.close, model_id)     # a model inside waits for the call that runs
    return {"status": "closed"}

@app.get("/api/voices")
async def get_voices(response: Response):
    """The speakers of the lines with their voices. The header X-Voices-Revision names these voices: a save and a
    render send it back."""
    voice_config = read_voices(VOICE_CONFIG_PATH)
    response.headers["X-Voices-Revision"] = voice_assets.voices_revision(voice_config)

    try:
        settings = config_store.effective(CONFIG_PATH)
    except ProjectFileError:
        settings = None     # the page reports it; the voices can be read all the same

    # CLAUDE CODE: Speakers of the lines of chunks.json, so a speaker
    # relabelled or added there gets a voice.
    lines = editor_lines(DATA_DIR, settings) if settings else load_speaker_lines(DATA_DIR)
    counts = collections.Counter(line["speaker"] for line in lines if line["speaker"])
    voices_list = sorted(counts)

    if not voices_list:
        return []

    similar = similar_speakers([name for name in voices_list if not (voice_config.get(name) or {}).get("alias_of")])

    missing_speakers = {voice_name for voice_name in voices_list if voice_name not in voice_config}
    different = {frozenset((name, other)) for name, voice in voice_config.items()
                 for other in (voice or {}).get("not_same_as") or []}
    try:
        descriptions = voice_descriptions.read(DATA_DIR)
    except (ProjectFileError, OSError):
        descriptions = None     # the project status reports it

    result = []
    for voice_name in voices_list:
        config = voice_config.get(voice_name, {})
        has_voice = routing.chosen_voice(voice_name, voice_config) is not None
        type_refused = routing.refused_type(config.get("type"))
        # The card has a text of its own for a type that is not available and for an alias.
        own_voice = has_voice and not type_refused and not config.get("alias_of")
        result.append({
            "name": voice_name,
            "config": {key: value for key, value in config.items() if key != "version"},
            # speakers without an alias that may be the same person
            "similar": [other for other in similar.get(voice_name, []) if frozenset((voice_name, other)) not in different],
            "lines": counts[voice_name],
            **_voice_details(voice_name, voice_config, descriptions, settings),
            "has_voice": has_voice,
            "type_refused": type_refused,
            "problems": voice_assets.voice_problems(voice_name, voice_config, settings) if own_voice and settings else [],
            "persona_pending": voice_name in missing_speakers,
            "route": _route_of(voice_name, voice_config, settings) if settings else None
        })
    return result

def _clip_seconds(path) -> Optional[float]:
    """The length of the clip at `path` (of the data root), None when there is none that can be read."""
    if not path or not isinstance(path, str):
        return None
    try:
        return round(audio_duration_seconds(os.path.join(DATA_DIR, path)), 2)
    except (OSError, RuntimeError):     # soundfile's errors are RuntimeErrors
        return None


def _voice_details(speaker: str, voice_config: dict, descriptions: Optional[dict], settings: Optional[dict]) -> dict:
    """What a voice row of GET /api/voices shows of the voice: its texts and whether the voice is behind them, its clip,
    the version beside it and the takes of an open text check."""
    voice = voice_config.get(speaker) or {}
    own_clip = voice.get("type") == "clone" and not voice.get("alias_of") and voice.get("ref_audio")
    description = None if descriptions is None else voice_descriptions.text_of(speaker, descriptions, voice_config)

    # Only against a text of the file, and only for a voice that was made from a text: else the texts of the voice itself
    # are the description, and a sample text that the design shortened would look like a change.
    text_changed = False
    if own_clip and (descriptions or {}).get(speaker) and (voice.get("text_digest") or voice.get("ref_designer")):
        from generate_personas import text_digest
        if voice.get("text_digest"):
            text_changed = text_digest(description["description"], description["ref_text"]) != voice["text_digest"]
        else:
            text_changed = description["description"] != voice.get("description")

    version = voice.get("version")
    if isinstance(version, dict) and version.get("id"):
        version = {**{key: version.get(key) for key in ("id", "ref_audio", "ref_text", "description", "made_at")},
                   "seconds": _clip_seconds(version.get("ref_audio"))}
    else:
        version = None

    check, sample_check = voice.get("ref_check"), None
    if own_clip and isinstance(check, dict) and (voice_assets.clip_key(DATA_DIR, check.get("ref_audio") or "")
                                                 == voice_assets.clip_key(DATA_DIR, own_clip)):
        language = voice.get("ref_language") or (settings or {}).get("language")
        takes = []
        for take in check.get("takes") or []:
            said, heard = clip_check.compared_words(take.get("text") or "", take.get("heard") or "", language)
            takes.append({"audio": take.get("audio"), "match": take.get("match"),
                          "seconds": _clip_seconds(take.get("audio")), "text": take.get("text"),
                          "heard_text": take.get("heard"), "said": said, "heard": heard})
        sample_check = {"takes": takes}
    return {"description": description, "text_changed": text_changed,
            "seconds": _clip_seconds(own_clip), "version": version, "sample_check": sample_check}


def _route_of(speaker: str, voice_config: dict, settings: dict) -> Optional[dict]:
    try:
        return dataclasses.asdict(routing.resolve(speaker, voice_config, settings))
    except routing.RouteError:
        return None


@app.get("/api/book")
async def get_book():
    """The project's book as the text that the script is made from (utils.read_book)."""
    source = _current_source()
    if not source:
        raise HTTPException(status_code=404, detail="No book is loaded.")
    path, book_id = source
    text = read_book(path)
    return {"name": os.path.basename(path), "source_id": book_id, "characters": len(text), "text": text}


@app.get("/api/script/live")
async def get_script_live(run: str = "", since: int = 0):
    """The script while it is made (script_live.read): the characters and lines so far and where in the book the run
    reads. `run` and `since` of the last reply leave out the lines that the caller has."""
    return script_live.read(DATA_DIR, project_manager.jobs.active("script"), run, since)


@app.get("/api/routes")
async def get_routes():
    """{speaker: how its lines are rendered (routing.Route), or {"error": why nothing renders them}}
    for every speaker of the lines."""
    return {speaker: {"error": route.reason} if isinstance(route, routing.RouteError) else dataclasses.asdict(route)
            for speaker, route in project_manager.routes().items()}


def _design_needs() -> tuple[str, ...]:
    """The models of voice design: its server, or "inside" when it runs in a process of the app."""
    route = routing.design_route(config_store.effective(CONFIG_PATH))
    return ("inside",) if route.provider == "local" else ("voice",)


def _persona_needs(request: GeneratePersonasRequest) -> tuple[str, ...]:
    """The models of a persona run: the LLM unless the run only designs voices, and voice design unless it only writes
    personas."""
    if request.discovery_only or request.compile_only:
        return ("text",)
    if request.design_only:
        return _design_needs()
    # A basic run has prompts of its own, so it takes nothing that an advanced one compiled.
    compiled = request.advanced and persona_stages.status(
        DATA_DIR, config_store.effective(CONFIG_PATH), request.new_only, request.speakers)["compile_current"]
    return _design_needs() if compiled else ("text", *_design_needs())


@app.post("/api/generate_personas")
async def generate_personas(background_tasks: BackgroundTasks, request: GeneratePersonasRequest = GeneratePersonasRequest()):
    """Generate LLM-derived voice persona descriptions and VoiceDesign previews.

    This runs `app/generate_personas.py` which:
    - reads the script lines (`chunks.json`, else `annotated_script.json`),
    - asks the configured LLM to produce a short `description` and `ref_text` for each character,
    - uses the VoiceDesign model to synthesize a preview and saves it,
    - updates `voice_config.json` with a clone-style reference for each character.
    `GET /api/personas/status` says which of these stages are done.
    """
    _require_project_ready()
    _require_project_idle()
    _require_multi_voice()
    stages = [name for name in ("discovery_only", "compile_only", "design_only") if getattr(request, name)]
    if stages and not request.advanced:
        raise HTTPException(status_code=400, detail=f"{stages[0]} needs advanced")
    if len(stages) > 1:
        raise HTTPException(status_code=400, detail=f"use either {' or '.join(stages)}")
    if request.new_only and request.speakers:
        raise HTTPException(status_code=400, detail="use either new_only or speakers: named speakers get a new voice")

    known = _require_speakers(request.speakers)
    _require_settings()
    voice_assets.read_library(DATA_DIR, voice_assets.DESIGNED)      # 409 before the backup: the run writes it
    needs = _persona_needs(request)
    models.plan(needs)

    # CLAUDE CODE: Only a run that designs voices replaces the speakers' old ones and their clips.
    partial = request.discovery_only or request.compile_only
    backup = None if partial else _backup_before("before the voices were made")

    # Unload TTS engine to free GPU for the subprocess
    if project_manager.reset_engine():
        logger.info("Unloading TTS engine for persona generation...")
        gc.collect()

    command = [sys.executable, "-u", "generate_personas.py"]
    if request.advanced:
        command.extend(["--advanced", "--batch-size", str(request.batch_size)])
        command.extend("--" + name.replace("_", "-") for name in stages)
    if request.speakers:
        command.extend(["--speakers", ",".join(request.speakers)])
    if request.new_only:
        command.append("--new-only")
    check = None if partial else _voices_made(request.speakers or known - {""})
    # CLAUDE CODE: Dropping the engine leaves the GPU memory of its models reserved. The job unloads them, since that
    # waits for a call of a model that runs (a preview of Saved voices).
    job = _start_stage(background_tasks, "persona", command, check=check, before=tts.unload_models, needs=needs)
    return {"status": "started", "job_id": job.id,
            "advanced": request.advanced, "speakers": request.speakers, "new_only": request.new_only,
            "discovery_only": request.discovery_only, "compile_only": request.compile_only,
            "design_only": request.design_only, "backup": backup}

def _require_speakers(names) -> set:
    """The speakers of the lines; 400 when `names` has another one."""
    # CLAUDE CODE: generate_personas.py takes the list comma-separated and
    # silently skips names that are not speakers of the script lines.
    known = {line["speaker"] for line in load_speaker_lines(DATA_DIR)}
    unknown = [s for s in names if s not in known or "," in s]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Not speakers of the script lines: {', '.join(unknown)}")
    return known


def _voices_described(speakers):
    """run_process's `check` of a run that describes the voices of these speakers."""
    def check():
        voices, entries = read_voices(VOICE_CONFIG_PATH), voice_descriptions.read(DATA_DIR)
        missing = sorted(s for s in speakers if s not in entries and not (voices.get(s) or {}).get("alias_of"))
        return ({"without_description": missing},
                f"{len(missing)} speaker(s) have no description: {', '.join(missing)}." if missing else None)
    return check


@app.post("/api/voices/describe")
async def describe_voices(background_tasks: BackgroundTasks, request: DescribeVoicesRequest = DescribeVoicesRequest()):
    """Write how each speaker's voice should sound and what its sample says (voice_descriptions.json), with the LLM only
    (generate_personas.py --describe); no voice is made. Speakers that have a description keep it, unless `again`."""
    _require_project_ready()
    _require_project_idle()
    narration = _narration()
    single = narration["mode"] == "single"
    if single and not config_store.load(CONFIG_PATH).generation.narrator_voice_description.strip():
        raise HTTPException(status_code=409, detail="This book has one narrator: write how the voice should sound.")
    _require_settings()
    known = _require_speakers(request.speakers)
    needs = () if single else ("text",)
    models.plan(needs)
    backup = _backup_before("before the voices were described again") if request.again else None
    generation = config_store.load(CONFIG_PATH).generation
    command = [sys.executable, "-u", "generate_personas.py", "--describe"]
    if request.again:
        command.append("--anew")
        if backup:
            command.extend(["--backup", backup])
    if generation.persona_from_all_lines:
        command.extend(["--advanced", "--batch-size", str(generation.persona_batch_size)])
    if request.speakers:
        command.extend(["--speakers", ",".join(request.speakers)])
    speakers = set(request.speakers or known - {""})
    if single:
        speakers = {s for s in speakers if persona_stages.is_narrator(s, narration)}
    job = _start_stage(background_tasks, "persona", command, check=_voices_described(speakers), needs=needs)
    return {"status": "started", "job_id": job.id, "speakers": request.speakers, "backup": backup}


@app.put("/api/voices/{speaker}/description")
async def save_description(speaker: str, request: VoiceTextRequest):
    """The user's own texts for a speaker's voice. Allowed while a run describes the voices: what the user writes stays."""
    _require_project_ready()
    if speaker not in {line["speaker"] for line in load_speaker_lines(DATA_DIR)}:
        raise HTTPException(status_code=404, detail=f"{speaker} is no speaker of the lines")
    voices = read_voices(VOICE_CONFIG_PATH)
    try:
        with voice_descriptions.changed(DATA_DIR, timeout=2) as entries:     # a short wait: no other request is served
            current = voice_descriptions.text_of(speaker, entries, voices)
            entry = entries[speaker] = voice_descriptions.edited(current, request.description, request.ref_text)
    except TimeoutError as e:
        raise HTTPException(status_code=409, detail="Another process is saving the descriptions, so nothing was saved: "
                                                    "try again.") from e
    return {"description": entry}


@contextlib.contextmanager
def _changed_voices():
    """The saved voices, to change in place; saved at the end, unless that raises. 409 while another process saves them."""
    # CLAUDE CODE: The persona process and a run that creates voices write them too.
    try:
        with file_lock(VOICE_CONFIG_PATH, timeout=2):     # a short wait: no other request is served meanwhile
            voices = read_voices(VOICE_CONFIG_PATH)
            yield voices
            atomic_json_write(voices, VOICE_CONFIG_PATH)
    except TimeoutError as e:
        raise HTTPException(status_code=409, detail="Another process is saving the voices, so nothing was saved: "
                                                    "try again.") from e


@app.post("/api/voices/create")
async def create_voices(background_tasks: BackgroundTasks, request: CreateVoicesRequest = CreateVoicesRequest()):
    """Make voices from the descriptions (voice_maker.make): a first voice for a speaker without one that can be used,
    else a version beside the voice. Without `speakers`: for all that have none (persona_stages.speakers_to_voice)."""
    _require_project_ready()
    _require_project_idle()
    _require_settings()
    voice_assets.read_library(DATA_DIR, voice_assets.DESIGNED)      # 409 before a voice is made that it cannot list
    voices = read_voices(VOICE_CONFIG_PATH)
    config = config_store.effective(CONFIG_PATH)

    def alias_of(speaker):
        return (voices.get(speaker) or {}).get("alias_of")

    if request.speakers is None:
        lines = sorted({line["speaker"] for line in load_speaker_lines(DATA_DIR) if line["speaker"]})
        speakers = persona_stages.speakers_to_voice([s for s in lines if not alias_of(s)], voices, config,
                                                    new_only=True)[0]
        if not speakers:
            raise HTTPException(status_code=409, detail="Every speaker has a voice.")
    else:
        _require_speakers(request.speakers)
        speakers = list(dict.fromkeys(request.speakers))
        for speaker in speakers:
            if alias_of(speaker):
                raise HTTPException(status_code=409, detail=f"{speaker} uses the voice of {alias_of(speaker)}: "
                                                            "choose another source first.")
    descriptions = voice_descriptions.read(DATA_DIR)
    without = sum(not voice_descriptions.text_of(s, descriptions, voices) for s in speakers)
    if without:
        raise HTTPException(status_code=409, detail=(
            "1 speaker has no description yet: describe it first." if without == 1 else
            f"{without} speakers have no description yet: describe them first."))
    needs = _design_needs()
    models.plan(needs)
    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")
    job = _start_job(background_tasks, "voices", functools.partial(voice_maker.make, DATA_DIR, config, engine, speakers),
                     needs=needs)
    return {"status": "started", "job_id": job.id, "speakers": speakers}


@app.post("/api/voices/{speaker}/version")
async def use_voice_version(speaker: str, request: VersionRequest):
    """The version beside the voice of `speaker` becomes its voice, after a backup."""
    _require_project_ready()
    _require_project_idle()
    try:
        voice_maker.use_version(DATA_DIR, read_voices(VOICE_CONFIG_PATH), speaker, request.id)    # before the backup
        backup = _backup_before("before a voice was changed")
        with _changed_voices() as voices:
            released = voice_maker.use_version(DATA_DIR, voices, speaker, request.id)
    except ValueError as e:
        raise VoicesChanged(f"{e}, so nothing was changed.") from e
    released += voice_maker.library_entry(DATA_DIR, speaker, voices[speaker], logger.warning)
    for path in released:
        voice_assets.delete_if_unused(DATA_DIR, path)
    return {"backup": backup, "voice_revision": voice_assets.voices_revision(voices)}


@app.delete("/api/voices/{speaker}/version")
async def drop_voice_version(speaker: str, id: str):
    """Drop the version beside the voice of `speaker`; the voice stays."""
    _require_project_ready()
    if job := project_manager.jobs.active("persona", "voices"):
        raise jobs.JobConflict(job)
    try:
        with _changed_voices() as voices:
            released = voice_maker.drop_version(voices, speaker, id)
    except ValueError as e:
        raise VoicesChanged(f"{e}, so nothing was changed.") from e
    for path in released:
        voice_assets.delete_if_unused(DATA_DIR, path)
    return {"voice_revision": voice_assets.voices_revision(voices)}


@app.post("/api/voices/{speaker}/keep")
async def keep_voice(speaker: str, request: KeepVoiceRequest):
    """Save the voice of `speaker` in the library of designed voices as the user's own, which nothing replaces."""
    _require_project_ready()
    _require_design_library_free()
    clip_name = _voice_clip_name(request.name)
    voice = read_voices(VOICE_CONFIG_PATH).get(speaker) or {}
    clip = voice.get("ref_audio") if voice.get("type") == "clone" and not voice.get("alias_of") else None
    if not clip or not os.path.isfile(os.path.join(DATA_DIR, clip)):
        raise HTTPException(status_code=409, detail=f"{speaker} has no voice of its own.")
    entry = voice_assets.add_voice(
        DATA_DIR, voice_assets.DESIGNED, clip_name, os.path.join(DATA_DIR, clip), name=request.name,
        description=voice.get("description") or "", sample_text=voice.get("ref_text") or "",
        language=voice.get("ref_language"))
    return {"status": "saved", "voice_id": entry["id"]}


@app.get("/api/personas/status")
async def get_personas_status(new_only: bool = False):
    """How far the last persona run got and whether its results are those of the current lines and settings, for a run
    with this `new_only` (persona_stages.status)."""
    return persona_stages.status(DATA_DIR, config_store.effective(CONFIG_PATH), new_only)


def _reference_language(ref_audio: Optional[str]) -> Optional[str]:
    """The language recorded for a clip that was designed or uploaded here; None for any other file."""
    clip = voice_assets.clip_key(DATA_DIR, ref_audio or "")
    folder = clip.split("/")[0]
    if folder not in (voice_assets.DESIGNED, voice_assets.UPLOADED):
        return None
    return next((entry.get("language") for entry in voice_assets.read_library(DATA_DIR, folder)
                 if voice_assets.clip_key(DATA_DIR, voice_assets.library_clip(folder, entry)) == clip), None)

def _refuse_clip(problems: List[str], start: str = "") -> None:
    """422 when a reference clip has problems (ref_check.reference_problems)."""
    if problems:
        text = "; ".join(problems)
        raise HTTPException(status_code=422, detail=start + text if start else text[:1].upper() + text[1:])

def _clone_route() -> routing.Route:
    return routing.clone_route(config_store.effective(CONFIG_PATH))

def _require_alias_voice(speaker: str, voices: dict) -> None:
    """422 when the alias of `speaker` leads to no voice."""
    try:
        owner = routing.canonical_speaker(speaker, voices)
    except routing.RouteError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if routing.chosen_voice(speaker, voices):
        return
    known = owner in voices or owner in {line["speaker"] for line in load_speaker_lines(DATA_DIR)}
    raise HTTPException(status_code=422, detail=f"{speaker}: its alias leads to {owner}, but " + (
        f"{owner} has no voice: choose one for {owner} first" if known else f"there is no speaker {owner}"))

@app.post("/api/save_voice_config")
async def save_voice_config(request: SaveVoicesRequest):
    """Change the settings of the named voices. The reply has the new revision and these voices as they are saved."""
    _require_project_ready()
    # CLAUDE CODE: One that is saved between the comparison and the write here would be lost, and its old clip is
    # deleted.
    with _changed_voices() as voices:
        if request.revision != voice_assets.voices_revision(voices):
            raise VoicesChanged("The voices changed since they were read, so nothing was saved: read them again.")
        saved = _change_voices(voices, request.voices)
    return {"status": "saved", "revision": voice_assets.voices_revision(voices),
            "voices": {name: voices[name] for name in saved}}

def _change_voices(current_config: dict, config_data: Dict[str, VoiceConfigItem]) -> List[str]:
    """Put the sent settings into the voices and return their speakers; 422 for one that cannot be saved."""
    # CLAUDE CODE: Merge instead of replace. Voice cards only send the fields
    # that the user changed, so a full replace would wipe the others. A field sent as null is
    # removed, which is how the UI clears alias_of. ref_language belongs to the clip.
    new_aliases, new_clips, names = [], [], []
    for voice_name, config in config_data.items():
        voice_name = voice_name.strip()
        if not voice_name:
            raise HTTPException(status_code=422, detail="A voice needs a speaker name.")
        entry = dict(current_config.get(voice_name) or {})
        sent = config.model_dump(exclude_unset=True)
        if any((sent[key] or "") != (entry.get(key) or "") for key in ("type", "ref_audio", "ref_text") if key in sent):
            new_clips.append(voice_name)
        if "ref_audio" in sent and sent["ref_audio"] != entry.get("ref_audio"):
            entry["ref_language"] = _reference_language(sent["ref_audio"])
            voice_assets.forget_design(entry)
        if sent.get("alias_of") and sent["alias_of"] != entry.get("alias_of"):
            new_aliases.append(voice_name)
        entry.update(sent)
        current_config[voice_name] = {k: v for k, v in entry.items() if v is not None}
        names.append(voice_name)
    # CLAUDE CODE: Only of the aliases and clips that this save sets. An alias that lost its voice or a clip that
    # cannot be used since must not stop another change; the route of its lines, or its card and the render, name it.
    for voice_name in new_aliases:
        _require_alias_voice(voice_name, current_config)
    if new_clips:
        settings = config_store.effective(CONFIG_PATH)
        for voice_name in new_clips:
            _refuse_clip(voice_assets.clip_problems(voice_name, current_config, settings), f"{voice_name}: ")
    return names

class RefCheckChoice(BaseModel):
    take: int = 0                      # index into the voice's ref_check.takes (best first)
    use: Literal["script", "heard"]    # reference text: the script text or what speech recognition heard
    ref_audio: str                     # that of the check (ref_check.ref_audio) whose takes the user was shown


@app.post("/api/voices/{speaker}/ref_check")
async def resolve_voice_ref_check(speaker: str, choice: RefCheckChoice):
    """CLAUDE CODE: Fix window of a persona voice whose best take matched its text
    below generate_personas.REF_MATCH_MIN: the chosen take becomes the reference
    clip and the chosen text its reference text."""
    from generate_personas import resolve_ref_check

    _require_project_ready()
    _require_project_idle()     # a batch render uses the clips that the voices had at its start
    voice_config = read_voices(VOICE_CONFIG_PATH)
    if speaker not in voice_config:
        raise HTTPException(status_code=404, detail=f"No voice settings for {speaker}")
    check = (voice_config[speaker] or {}).get("ref_check")
    if check and check.get("ref_audio") != choice.ref_audio:
        raise VoicesChanged(f"{speaker} has another voice now, so nothing was changed: open Fix again.")
    try:
        resolve_ref_check(DATA_DIR, voice_config, speaker, choice.take, choice.use,
                          save=lambda: atomic_json_write(voice_config, VOICE_CONFIG_PATH))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok", "ref_text": voice_config[speaker]["ref_text"],
            "voice_revision": voice_assets.voices_revision(voice_config)}


# CLAUDE CODE: {kind of export: (its name for the user, the name and the type of its download)}.
_EXPORTS = {"mp3": ("audiobook", "audiobook.mp3", "audio/mpeg"),
            "m4b": ("M4B audiobook", "audiobook.m4b", "audio/mp4"),
            "audacity": ("Audacity export", "audacity_export.zip", "application/zip")}

_OUTDATED = "The book changed since this export: export again."

_exports_now = (None, None)     # what _current_timelines found last: (what it depends on, its result)

def _current_timelines() -> dict:
    """{"final": (timeline of the lines as they are now, why they make no final), "preview": (timeline, None)}.
    CLAUDE CODE: The page asks often and a download in parts for each part, so the lines are read
    again only after a change."""
    global _exports_now
    depends = [project_manager.chunks_tag()]
    book = _read_state().get("input_file_path") or ""
    for path in (project_store.TEXT_CHECK, "state.json", project_store.OPEN_JOURNAL, book):
        try:
            stat = os.stat(os.path.join(DATA_DIR, path))
            depends.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
        except OSError:
            depends.append(None)
    if _exports_now[0] != depends:
        try:
            _require_project_ready()
            plan = project_manager.export_plan()
            preview = (plan.timeline(allow_partial=True), None)
            try:
                final = (_require_final(plan)[1], None)
            except HTTPException as e:
                final = (None, e.detail)
        except HTTPException as e:
            final = preview = (None, e.detail)
        _exports_now = (depends, {"final": final, "preview": preview})
    return _exports_now[1]

def _with_copy(kind: str, role: str, entry: dict, title: str) -> dict:
    """An entry of the list of exports as the page gets it: "saved_as", the copy in the audiobook folder while it is
    there and of this export; "folder_problem", why there is none; and "file_name", that of the copy or the one that it would get."""
    saved = entry.get("saved_as")
    saved = saved if saved and not entry.get("folder_problem") and os.path.isfile(saved) else None
    return {**entry, "saved_as": saved, "folder_problem": entry.get("folder_problem"),
            "file_name": os.path.basename(saved) if saved else audiobook_folder.file_name(title, kind, role)}


@app.get("/api/exports")
async def get_exports(request: Request):
    """The finals and previews (exports.Exports.read) whose files are still there. Each has `current`: whether it is of
    the book as it is now, and for a final whether its download is allowed (_send_final); `outdated`, the reason why
    not; and what _with_copy gives. `folder` is the audiobook folder, null while the settings cannot be used."""
    listed = {role: {kind: entry for kind, entry in entries.items() if project_manager.exports.is_there(entry)}
              for role, entries in project_manager.exports.read().items()}
    folder = None
    with contextlib.suppress(ProjectFileError, OSError):
        folder = audiobook_folder.folder(config_store.effective(CONFIG_PATH), DATA_DIR)
    place = {"folder": folder,
             "can_open_folder": audiobook_folder.can_open(request.client.host if request.client else None)}
    if not any(listed.values()):
        return {**listed, **place}
    try:
        now = _current_timelines()
    except (ProjectFileError, OSError) as e:
        now = dict.fromkeys(listed, (None, str(e)))
    title = _details()["title"]
    return {**{role: {kind: {**_with_copy(kind, role, entry, title),
                             "current": (why := _outdated(entry, now[role])) is None, "outdated": why}
                      for kind, entry in entries.items()} for role, entries in listed.items()}, **place}


@app.get("/api/exports/{role}/{kind}/download")
async def download_export(role: str, kind: str):
    """Any export that is listed, also an outdated one, under the name of its copy."""
    _require_project_ready()
    entry = project_manager.exports.read().get(role, {}).get(kind)
    if entry is None or not project_manager.exports.is_there(entry):
        raise HTTPException(status_code=404, detail="There is no such file any more: make it again.")
    return FileResponse(project_manager.exports.path(entry), media_type=_EXPORTS[kind][2],
                        filename=_with_copy(kind, role, entry, _details()["title"])["file_name"])


@app.post("/api/files/open_folder")
async def open_audiobook_folder(request: Request):
    if not audiobook_folder.can_open(request.client.host if request.client else None):
        raise HTTPException(status_code=403, detail="The folder can only be opened on the PC that Knyholos runs on.")
    folder = audiobook_folder.folder(config_store.effective(CONFIG_PATH), DATA_DIR)
    try:
        if not os.path.isdir(folder):
            os.mkdir(folder)
        audiobook_folder.open_folder(folder)
    except OSError as e:
        raise HTTPException(status_code=409, detail=f"The folder {folder} could not be opened: {e}") from e
    return {"status": "ok", "folder": folder}

def _outdated(entry: dict, now: tuple) -> Optional[str]:
    """Why an export is not of the book as it is now; None when it is. `now`: of its role in _current_timelines."""
    timeline, why = now
    return None if timeline == entry["timeline"] else why or _OUTDATED

def _send_final(kind: str):
    """The download of a final; 404 without one, 409 while _require_final refuses one or the book is not the one that it
    was made from."""
    _require_project_ready()
    what, name, media_type = _EXPORTS[kind]
    entry = project_manager.exports.read()["final"].get(kind)
    if entry is None or not project_manager.exports.is_there(entry):
        raise HTTPException(status_code=404, detail=f"There is no {what} yet: export it first.")
    outdated = _outdated(entry, _current_timelines()["final"])
    if outdated:
        raise HTTPException(status_code=409, detail=outdated)
    return FileResponse(project_manager.exports.path(entry), filename=name, media_type=media_type)

@app.get("/api/audiobook")
async def get_audiobook():
    return _send_final("mp3")

@app.get("/exports/{kind}/{name}")
async def get_export_to_listen(kind: str, name: str):
    """An export by its `path` of GET /api/exports, for a player: any preview, and a final that can be heard, both also
    when they are outdated; 404 once another export has taken its place. A final is downloaded with _send_final."""
    _require_project_ready()
    listed = project_manager.exports.read()
    for entry in (listed["preview"].get(kind), listed["final"].get(kind) if kind != "audacity" else None):
        if entry and entry["path"] == f"exports/{kind}/{name}" and project_manager.exports.is_there(entry):
            return FileResponse(project_manager.exports.path(entry), media_type=_EXPORTS[kind][2])
    raise HTTPException(status_code=404, detail="This export is not there any more: load the list of exports again.")

# --- Chunk Management Endpoints ---

def _with_spoken(chunks):
    """The lines as the page gets them: with "spoken" where one is spoken otherwise than written."""
    notes = project_manager.spoken_notes(chunks)
    return [{**chunk, "spoken": notes[chunk["uid"]]} if chunk.get("uid") in notes else chunk for chunk in chunks]

@app.get("/api/chunks")
async def get_chunks(request: Request, since: Optional[str] = None):
    # Lines whose clip no longer matches their text, voice or engine show as pending.
    # CLAUDE CODE: The page polls this during a render; a request whose
    # If-None-Match is the current tag gets 304 without reading or sending the list.
    # X-Chunks-Version names the list sent; a request with since=<that version> gets
    # {"since", "order", "rows"} with only the rows that changed (ProjectManager.chunk_list_changes),
    # or the whole list when that version is no longer known.
    # check_blocks: whether the check of the clip of a rendered line keeps it out of a final (project.check_blocks).
    # has_word: false for a line that is not rendered and is in no export (script_check.has_word).
    # spoken: what is said for a line that is spoken otherwise than written (ProjectManager.spoken_notes).
    # queued: for a "generating" line whose turn has not come (ProjectManager.queued_lines).
    etag = f'"{project_manager.chunks_tag()}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    checks_on, queued = project_manager.checks_on(), project_manager.queued_lines()
    chunks = [{**chunk, "check_blocks": check_blocks(chunk, checks_on), "has_word": has_word(chunk.get("text", "")),
               **({"queued": True} if chunk.get("status") == "generating" and chunk["uid"] in queued else {})}
              for chunk in _with_spoken(project_manager.refresh_stale())]
    version, changes = project_manager.chunk_list_changes(chunks, since)
    headers = {"ETag": etag, "Cache-Control": "no-cache", "X-Chunks-Version": version}
    if changes is None:
        return JSONResponse(chunks, headers=headers)
    return JSONResponse({"since": since, **changes}, headers=headers)

# CLAUDE CODE: A request about one line names it by its uid: its position changes when lines above it
# are inserted or deleted, or when the script is replaced, which the sender may not have seen. No line
# with that uid is a 409 (LineGone).

class ChunkRestoreRequest(BaseModel):
    chunk: dict
    after_uid: Optional[str]    # None: before the first line, which is then `before_uid`
    before_uid: Optional[str] = None

@app.post("/api/chunks/restore")
async def restore_chunk(request: ChunkRestoreRequest):
    """Put a deleted line back; `deleted`, `after_uid` and `before_uid` of the delete reply say what and where."""
    try:    # CLAUDE CODE: Stored as it is, it would make chunks.json unreadable for every request.
        usable_lines(CHUNKS_PATH, [request.chunk])
    except ProjectFileError as e:
        raise HTTPException(status_code=422, detail=f"The line was not put back: {e.reason}.")
    _require_lines_kept()
    return {"status": "ok", "total": len(project_manager.restore_chunk(request.after_uid, request.chunk,
                                                                       request.before_uid))}

class SeenTake(BaseModel):
    """A line's take (clip_version) and the state of its check, as the user saw them."""
    model_config = ConfigDict(extra="forbid")
    take: Annotated[str, StringConstraints(min_length=1)]
    state: Literal["pending", "checking", "passed", "failed", "uncertain", "unverified", "exempt"]

class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    takes: Annotated[Dict[str, SeenTake], Field(min_length=1)]     # {uid: what the user saw of the line}
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

@app.post("/api/chunks/accept")
async def accept_clips(request: AcceptRequest):
    """CLAUDE CODE: Let the current takes of these lines go into a final as they are, with a note: clips whose check
    failed, is uncertain or nobody heard (e.g. a name was misheard, or the checks were off). Each acceptance holds
    for the take that the request names, and only while the line has it with the check state named. `accepted`: the
    uids accepted now, `already`: those whose check was satisfied already. 409 with `refused` {uid: why}, and nothing
    changed, while one of them has another take or check state now or a take that cannot be accepted."""
    _require_lines_kept()
    try:
        accepted, already = project_manager.accept_clips(
            {uid: (seen.take, seen.state) for uid, seen in request.takes.items()}, request.note)
    except AcceptRefused as e:
        return JSONResponse({"detail": str(e), "refused": e.refused}, status_code=409)
    return {"accepted": accepted, "already": already}

class AcceptedTake(BaseModel):
    """The take (clip_version) of a line that the user accepted."""
    model_config = ConfigDict(extra="forbid")
    take: Annotated[str, StringConstraints(min_length=1)]

@app.delete("/api/chunks/{uid}/accept")
async def take_back_acceptance(uid: str, request: AcceptedTake):
    """CLAUDE CODE: Take back the acceptance of the line's take: its check says again what it said before. `state`: that
    check state. 409 (nothing changed) when the line has another take or this one was not accepted."""
    _require_lines_kept()
    try:
        state = project_manager.take_back_acceptance(uid, request.take)
    except NotAccepted as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"state": state}

class SeenHearing(BaseModel):
    """A hearing of an identifier, as the review of a line's take (clip_version) showed it."""
    model_config = ConfigDict(extra="forbid")
    take: Annotated[str, StringConstraints(min_length=1)]
    identifier: Annotated[str, StringConstraints(min_length=1)]
    heard: Annotated[str, StringConstraints(min_length=1)]

@app.post("/api/chunks/{uid}/confirm_hearing")
async def confirm_hearing(uid: str, seen: SeenHearing):
    """CLAUDE CODE: What the check of the line's take heard in the place of the identifier it is uncertain about
    (`confirmable` of the review) counts as that identifier in every line of the book (recognition_variants.json),
    without a render. `passed`: the uids that pass now by it. 409 (nothing changed) when the line has another take, or
    its review offers another hearing or none."""
    _require_lines_kept()
    try:
        passed = project_manager.confirm_hearing(uid, seen.take, seen.identifier, seen.heard)
    except HearingRefused as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"passed": passed}

@app.delete("/api/chunks/{uid}/confirm_hearing")
async def take_back_hearing(uid: str, seen: SeenHearing):
    """CLAUDE CODE: Take back one of the confirmed hearings on which the check of the line's take rests (`confirmed` of
    the review). `uncertain`: the uids that passed and do not any more. 409 as for confirm_hearing."""
    _require_lines_kept()
    try:
        uncertain = project_manager.take_back_hearing(uid, seen.take, seen.identifier, seen.heard)
    except HearingRefused as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"uncertain": uncertain}

@app.post("/api/chunks/{uid}")
async def update_chunk(uid: str, update: ChunkUpdate):
    _require_lines_kept()
    data = update.model_dump(exclude_unset=True)
    logger.info(f"Updating line {uid} with data: {data}")
    chunk = project_manager.update_chunk(uid, data)
    logger.info(f"Line {uid} updated, instruct is now: '{chunk.get('instruct', '')}'")
    return {**_with_spoken([chunk])[0], "has_word": has_word(chunk.get("text", ""))}

@app.post("/api/chunks/{uid}/insert")
async def insert_chunk(uid: str):
    """Insert an empty line after this one."""
    _require_lines_kept()
    return {"status": "ok", "total": len(project_manager.insert_chunk(uid))}

@app.delete("/api/chunks/{uid}")
async def delete_chunk(uid: str):
    """Delete a line. The reply has what /api/chunks/restore needs to put it back."""
    _require_lines_kept()
    result = project_manager.delete_chunk(uid)
    if result is None:
        raise HTTPException(status_code=400, detail="Cannot delete chunk (last remaining chunk)")
    deleted, after_uid, chunks = result
    return {"status": "ok", "deleted": deleted, "after_uid": after_uid,
            "before_uid": None if after_uid else chunks[0]["uid"], "total": len(chunks)}

@app.post("/api/chunks/{uid}/generate")
async def generate_chunk_endpoint(uid: str, request: RenderRequest, background_tasks: BackgroundTasks):
    await _know_devices()
    _require_lines_kept()
    _, line = project_manager.line(uid)
    if not has_word(line.get("text", "")):
        raise HTTPException(status_code=400, detail="Cannot generate audio for a line without words")
    _require_settings()
    _require_current_voices(request.voice_revision)
    _require_text_integrity()
    _, skipped = _without_fallback_rows([uid])
    if skipped:
        raise LinesNotReady("This line lost its speaker in a failed script chunk: choose or keep its speaker on Script, "
                            "or make the script again.", fallback_rows=skipped)
    _require_routes([uid])
    needs = _line_needs([uid])
    models.plan(needs)

    job = _start_render(background_tasks, "line", [uid], {},
                        lambda job, results: project_manager.generate_chunk_audio(uid, results=results), scope=uid,
                        needs=needs)
    return {"status": "started", "job_id": job.id}

class ExportRequest(BaseModel):
    # Export even if some lines have no up-to-date audio (a partial preview).
    allow_partial: bool = False

def _listed_export(role: str, kind: str) -> dict | None:
    """The entry of the list of exports, None without one and while the list cannot be used (the export says that)."""
    with contextlib.suppress(ProjectFileError, OSError):
        return project_manager.exports.read()[role].get(kind)
    return None


def _copy_to_folder(job: jobs.Job, role: str, kind: str, old: dict | None):
    """Copy the export that took the place of `old` into the audiobook folder and note in the list where the copy is,
    or why there is none. Nothing here changes how the job ends."""
    entry = _listed_export(role, kind)
    if not entry or (old and entry["path"] == old["path"]) or not project_manager.exports.is_there(entry):
        return      # no new export
    folder, saved, size, problem = None, None, None, None
    try:
        folder = audiobook_folder.folder(config_store.effective(CONFIG_PATH), DATA_DIR)
        saved = audiobook_folder.put(project_manager.exports.path(entry), folder,
                                     audiobook_folder.file_name(_details()["title"], kind, role), old)
        size = os.path.getsize(saved)
        job.log(f"Saved as {saved}")
    except (ProjectFileError, OSError) as e:
        problem = str(e)
        # CLAUDE CODE: The copy of the export before stays known as the app's own, so that a later export replaces it.
        saved, size = (old or {}).get("saved_as"), (old or {}).get("copy_size")
        job.log(f"The file could not be copied to {folder}: {problem}")
    try:
        project_manager.exports.note_copy(role, kind, entry["path"], saved, size, problem)
    except (ProjectFileError, OSError) as e:
        job.log(f"Warning: the list of exports does not say where the copy is: {e}")


def _export(job: jobs.Job, name: str, kind: str, allow_partial: bool, export):
    """The work of a merge or export job of a kind (exports.KINDS). export(cancel_check) returns (success, message)."""
    role = "preview" if allow_partial else "final"
    old = _listed_export(role, kind)
    job.log(f"Starting {name}...")
    success, message = export(job.cancel.is_set)
    what = "Merge" if job.kind == "merge" else "Export"
    job.log(f"{what} {'complete' if success else 'failed'}: {message}")
    _copy_to_folder(job, role, kind, old)       # also one that a failed export listed: the book changed meanwhile
    if not success:
        raise jobs.JobFailed(message)

@app.post("/api/merge")
async def merge_audio_endpoint(background_tasks: BackgroundTasks, request: ExportRequest = ExportRequest()):
    lines_digest = _require_export("merge", request.allow_partial)

    def work(job):
        try:
            _export(job, "merge", "mp3", request.allow_partial, lambda cancel_check: project_manager.merge_audio(
                lines_digest, allow_partial=request.allow_partial, cancel_check=cancel_check))
        finally:
            # Full conversion is done — free TTS models from VRAM
            try:
                tts.unload_models()
            except Exception as e:
                job.log(f"Model unload warning: {e}")

    job = _start_job(background_tasks, "merge", work)
    return {"status": "started", "job_id": job.id}

@app.post("/api/unload")
async def unload_models_endpoint():
    """Manually free cached TTS models from VRAM, unless a render uses them."""
    rendering = project_manager.jobs.active("render", "line")
    if rendering:
        raise jobs.JobConflict(rendering)
    # CLAUDE CODE: In a thread: it waits for the call of a model that runs, as a preview of Saved voices does.
    unloaded = await run_in_threadpool(tts.unload_models)
    return {"status": "ok", "unloaded": unloaded}

@app.post("/api/export_audacity")
async def export_audacity_endpoint(background_tasks: BackgroundTasks, request: ExportRequest = ExportRequest()):
    lines_digest = _require_export("audacity_export", request.allow_partial)

    def work(job):
        _export(job, "Audacity export", "audacity", request.allow_partial,
                lambda cancel_check: project_manager.export_audacity(
                    lines_digest, allow_partial=request.allow_partial, cancel_check=cancel_check))

    job = _start_job(background_tasks, "audacity_export", work)
    return {"status": "started", "job_id": job.id}

@app.get("/api/export_audacity")
async def get_audacity_export():
    return _send_final("audacity")

class M4bExportRequest(BaseModel):
    per_chunk_chapters: bool = False
    allow_partial: bool = False
    title: str = ""
    author: str = ""
    narrator: str = ""
    year: str = ""
    description: str = ""

@app.post("/api/merge_m4b")
async def merge_m4b_endpoint(request: M4bExportRequest, background_tasks: BackgroundTasks):
    lines_digest = _require_export("m4b_export", request.allow_partial)

    def work(job):
        cover = os.path.join(DATA_DIR, "m4b_cover.jpg")
        meta = {
            "title": request.title,
            "author": request.author,
            "narrator": request.narrator,
            "year": request.year,
            "description": request.description,
            "cover_path": cover if os.path.exists(cover) else "",
        }
        _export(job, "M4B export", "m4b", request.allow_partial, lambda cancel_check: project_manager.merge_m4b(
            lines_digest, per_chunk_chapters=request.per_chunk_chapters, metadata=meta,
            allow_partial=request.allow_partial, cancel_check=cancel_check))

    job = _start_job(background_tasks, "m4b_export", work)
    return {"status": "started", "job_id": job.id}

@app.get("/api/audiobook_m4b")
async def get_audiobook_m4b():
    return _send_final("m4b")

@app.post("/api/m4b_cover")
async def upload_m4b_cover(file: UploadFile = File(...)):
    """Upload a cover image for M4B export."""
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")
    cover_path = os.path.join(DATA_DIR, "m4b_cover.jpg")
    content = await file.read()
    with open(cover_path, "wb") as f:
        f.write(content)
    return {"status": "uploaded", "path": cover_path}

@app.get("/api/m4b_cover")
async def get_m4b_cover():
    """CLAUDE CODE: The cover for the M4B export, 404 without one."""
    cover_path = os.path.join(DATA_DIR, "m4b_cover.jpg")
    if not os.path.exists(cover_path):
        raise HTTPException(status_code=404, detail="There is no cover.")
    return FileResponse(cover_path, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})

@app.delete("/api/m4b_cover")
async def delete_m4b_cover():
    """Remove the uploaded cover image."""
    cover_path = os.path.join(DATA_DIR, "m4b_cover.jpg")
    if os.path.exists(cover_path):
        os.remove(cover_path)
    return {"status": "removed"}

def _skipped_lines(fallback: List[str], empty: List[str]) -> Dict[str, str]:
    """{uid: why} of the lines that _without_fallback_rows and _without_empty_lines left out of a render."""
    return {**dict.fromkeys(fallback, "it lost its speaker in a failed script chunk"),
            **dict.fromkeys(empty, "it has no words")}

def _render(job: jobs.Job, requested: List[str], skipped: Dict[str, str], render) -> dict:
    """The work of a job that renders the lines `requested` (uids) but for `skipped` {uid: why}: render(job, results)
    does it and fills `results` (ProjectManager.new_results). Whatever happens, the job waits for the checks of its own
    clips and ends with ProjectManager.line_counts as its outputs. It fails when render raises, and when a line has no
    clip or one that fails its check; lines that were skipped or changed meanwhile, and those whose check is uncertain
    (the user listens to them), are no failure."""
    results, error = project_manager.new_results(), None
    try:
        render(job, results)
    except Exception as e:
        logger.error(f"Error in {job.kind}: {e}")
        error = str(e) or type(e).__name__
        job.log(f"Error: {error}")
    results["stopped"] |= not project_manager.wait_for_checks(results["checks"], job.cancel.is_set, job.log)
    outputs = project_manager.line_counts(requested, skipped, results, error)
    reasons, unchecked = outputs["reasons"], results["unchecked"]
    uncertain = results["uncertain"]
    failed = [uid for uid in reasons
              if not any(uid in others for others in (skipped, results["invalidated"], unchecked, uncertain))]
    row_numbers = project_manager.row_numbers()
    for text in invalidated_texts(results, row_numbers):
        job.log(text)
    by_reason, by_why = collections.defaultdict(list), collections.defaultdict(list)
    for uid in failed:
        by_reason[reasons[uid]].append(uid)
    for uid, why in unchecked.items():
        by_why[why].append(uid)
    for reason, uids in by_reason.items():
        job.log(f"  {len(uids)} line(s) failed{row_numbers(uids)}: {reason}")
    if results["to_review"]:
        job.log(_failed_clips_text(results["to_review"], row_numbers))
    for text in _uncertain_clips_texts(uncertain, row_numbers):
        job.log(f"  {text}")
    for why, uids in by_why.items():
        job.log(f"  {len(uids)} line(s) are done, but unchecked{row_numbers(uids)}: {why}")
    job.log("{requested} line(s) requested: {done} done{unchecked}, {failed} failed, "
            "{uncertain} uncertain, {cancelled} cancelled, {skipped} skipped, "
            "{invalidated} changed meanwhile; {attempts} render(s), {second_hearings} clip(s) heard twice"
            .format(**outputs, unchecked=f" ({outputs['unverified']} of them not checked)" if outputs["unverified"] else ""))
    if error:
        raise jobs.JobFailed(error, outputs)
    if results["stopped"]:
        raise jobs.JobCancelled(outputs)
    if failed:
        why = f": {next(iter(by_reason))}" if len(by_reason) == 1 else "; the log and the reasons say why."
        raise jobs.JobFailed(reasons[failed[0]] if job.kind == "line" else
                             f"{len(failed)} of {len(requested)} line(s) failed{why}", outputs)
    return outputs

def _failed_clips_text(uids, row_numbers) -> str:
    return (f"{len(uids)} line(s) fail the clip check{row_numbers(uids)}. Listen to them on Recording and press \"It is fine\" "
            "if the line is complete, or record them again.")

def _uncertain_clips_texts(uncertain: Dict[str, str], row_numbers) -> List[str]:
    """One text for each kind of the lines `uncertain` {uid: kind}."""
    by_kind = collections.defaultdict(list)
    for uid, kind in uncertain.items():
        by_kind[kind].append(uid)
    return [f"{len(uids)} line(s) are uncertain ({kind}){row_numbers(uids)}: the check cannot tell; listen to them on "
            "Recording and press \"It is fine\" if the line is complete, or record them again." for kind, uids in by_kind.items()]

def _start_render(background_tasks: BackgroundTasks, kind: str, requested: List[str], skipped: Dict[str, str], render,
                  scope: str = "project", needs=()) -> jobs.Job:
    """_start_job for _render."""
    waiting = {**project_manager.new_results(), "cancelled": [uid for uid in requested if uid not in skipped]}
    return _start_job(
        background_tasks, kind, functools.partial(_render, requested=requested, skipped=skipped, render=render), scope,
        not_started=project_manager.line_counts(requested, skipped, waiting), needs=needs,
        failed_before=lambda error: project_manager.line_counts(requested, skipped, project_manager.new_results(), error))

def _start_batch(background_tasks: BackgroundTasks, start: str, request: BatchGenerateRequest, uids: List[str],
                 skipped: List[str], empty: List[str], batch_size: int, first_pass, needs) -> jobs.Job:
    """Start a batch render of the lines `uids` of the request, whose other lines are `skipped` and `empty`:
    first_pass(uids, progress_callback=, cancel_check=, results=) renders them, then those that fail their clip check
    are rendered again, batch_size lines at a time (ProjectManager.render_with_checks)."""
    def render(job, results):
        def progress(results, total):
            done, failed, left_out = (len(results[key]) for key in ("completed", "failed", "invalidated"))
            job.report("record", done + failed + left_out, total)
            job.log(f"Progress: {done + failed + left_out}/{total} ({done} done, {failed} failed"
                    + (f", {left_out} changed meanwhile)" if left_out else ")"))

        cancel_check = job.cancel.is_set
        job.log(start)
        _log_skipped_rows(job, skipped, empty)
        project_manager.render_with_checks(
            uids, lambda uids: first_pass(uids, progress_callback=progress, cancel_check=cancel_check, results=results),
            batch_size, progress, cancel_check, log=job.log)
        job.log(f"Measured speed: {throughput_text(results)}")

    return _start_render(background_tasks, "render", request.uids, _skipped_lines(skipped, empty), render, needs=needs)

@app.post("/api/generate_batch")
async def generate_batch_endpoint(request: BatchGenerateRequest, background_tasks: BackgroundTasks):
    """Generate multiple chunks in parallel using configured worker count.
    `skipped_fallback` and `skipped_empty` in the reply: the uids of the lines left out (_without_fallback_rows,
    _without_empty_lines)."""
    await _know_devices()
    _require_lines_kept()
    project_manager.jobs.require_free("render")
    _require_current_lines(request)
    _require_settings()
    _require_current_voices(request.voice_revision)
    _require_text_integrity()

    settings = config_store.load(CONFIG_PATH).tts
    workers = settings.parallel_workers

    uids, skipped = _without_fallback_rows(request.uids)
    uids, empty = _without_empty_lines(uids)
    _require_routes(uids)
    needs = _line_needs(uids)
    models.plan(needs)
    total = len(uids)

    job = _start_batch(
        background_tasks, f"Starting parallel generation of {total} chunks with {workers} workers...", request, uids,
        skipped, empty, settings.batch_lines,
        functools.partial(project_manager.generate_chunks_parallel, max_workers=workers), needs)
    return {"status": "started", "job_id": job.id, "workers": workers, "total_chunks": total,
            "skipped_fallback": skipped, "skipped_empty": empty}

@app.post("/api/generate_batch_fast")
async def generate_batch_fast_endpoint(request: BatchGenerateRequest, background_tasks: BackgroundTasks):
    """Generate multiple chunks using batch TTS API: a Qwen model renders several lines in one call.
    `batch_seed` in the reply is the seed of the lines whose voice has none of its own, -1 for a random one.
    `skipped_fallback` and `skipped_empty` in the reply: the uids of the lines left out (_without_fallback_rows,
    _without_empty_lines)."""
    await _know_devices()
    _require_lines_kept()
    project_manager.jobs.require_free("render")
    _require_current_lines(request)
    _require_settings()
    _require_current_voices(request.voice_revision)
    _require_text_integrity()

    settings = config_store.load(CONFIG_PATH).tts
    batch_seed = -1 if settings.batch_seed is None else settings.batch_seed  # not set: random
    batch_size = settings.batch_lines

    uids, skipped = _without_fallback_rows(request.uids)
    uids, empty = _without_empty_lines(uids)
    _require_routes(uids)
    needs = _line_needs(uids)
    models.plan(needs)
    total = len(uids)

    job = _start_batch(
        background_tasks, f"Starting batch generation of {total} chunks (batch_size={batch_size}, seed={batch_seed})...",
        request, uids, skipped, empty, batch_size,
        functools.partial(project_manager.generate_chunks_batch, batch_size=batch_size), needs)
    return {"status": "started", "job_id": job.id, "batch_seed": batch_seed, "batch_size": batch_size,
            "total_chunks": total, "skipped_fallback": skipped, "skipped_empty": empty}

@app.post("/api/check_clips")
async def check_clips_endpoint(request: CheckClipsRequest, background_tasks: BackgroundTasks):
    """CLAUDE CODE: Check rendered, up-to-date clips that were never checked (all lines,
    or request.uids). "Record the rest" renders the lines again whose clip fails the check, never those whose check is
    uncertain: the user listens to them."""
    _require_lines_kept()
    project_manager.jobs.require_free("check_clips")
    if not project_manager.load_chunks():
        raise HTTPException(status_code=409, detail="No lines to check: generate a script or open a project first.")
    _require_lines(request.uids or [])
    _require_settings()

    def work(job):
        job.log("Checking rendered clips with speech recognition...")
        result = project_manager.check_existing_clips(request.uids, cancel_check=job.cancel.is_set, log=job.log,
                                                      again=request.again)
        checked, failed, uncertain, unchecked, gone = (
            result[key] for key in ("checked", "failed", "uncertain", "unchecked", "invalidated"))
        outputs = {"checked": checked, "failed": len(failed), "uncertain": len(uncertain), "unchecked": len(unchecked),
                   "invalidated": len(gone), "waiting": result["waiting"], "reasons": {
                       **failed, **{uid: f"its check is uncertain: {kind}" for uid, kind in uncertain.items()},
                       **unchecked, **gone}}
        job.log("Clip check {}: {checked} clip(s) checked, {failed} fail the clip check, {uncertain} uncertain, "
                "{unchecked} not checked, {invalidated} replaced or deleted meanwhile, {waiting} wait in the queue "
                "already (the clip_check job hears them)".format("stopped" if result["stopped"] else "complete", **outputs))
        row_numbers = project_manager.row_numbers()
        if failed:
            job.log(_failed_clips_text(failed, row_numbers))
        for text in _uncertain_clips_texts(uncertain, row_numbers):
            job.log(text)
        if result["stopped"]:
            raise jobs.JobCancelled(outputs)
        if unchecked:
            raise jobs.JobFailed(f"{len(unchecked)} of {checked + len(unchecked)} clip(s) could not be checked: "
                                 f"{next(iter(unchecked.values()))}", outputs)
        return outputs

    job = _start_job(background_tasks, "check_clips", work)
    return {"status": "started", "job_id": job.id}

@app.get("/api/chunks/{uid}/check_review")
async def chunk_check_review(uid: str):
    """CLAUDE CODE: A line's clip check result, word by word against what speech recognition heard."""
    review, error = project_manager.clip_review(uid)
    if review is None:
        raise HTTPException(status_code=400, detail=error)
    return review

@app.get("/api/speaker_checks")
async def get_speaker_checks():
    """CLAUDE CODE: The lines whose speaker does not fit the dialogue marks of the
    uploaded book (speaker_checks.check_lines), except lines marked fine. `available` is
    false when the book file is gone. The check takes about a second, so it runs in a
    thread, on data read here: see open_project."""
    flags = await run_in_threadpool(project_manager.prepare_speaker_checks())
    return {"available": flags is not None, "flags": flags or []}

@app.get("/api/script/review_changes")
async def get_review_changes():
    """CLAUDE CODE: {"speakers": {uid: label before}} of the lines that the last speaker check gave another speaker
    (review_changes.changed_speakers); none once the backup that it took is gone. The comparison runs in a thread, on
    data read here: see open_project."""
    name = _read_state().get("reviewed_from")
    if not name:
        return {"speakers": {}}
    try:
        before = load_speaker_lines(project_store.saved_files(DATA_DIR, name))
        after = read_json_list(SCRIPT_PATH)
    except (FileNotFoundError, ProjectFileError):
        return {"speakers": {}}
    now = project_manager.load_chunks()
    return {"speakers": await run_in_threadpool(review_changes.changed_speakers, before, after, now)}

@app.get("/api/text_check")
async def get_text_check(force: bool = False):
    """CLAUDE CODE: The whole book compared with the lines the app would read
    (ProjectManager.text_check); `force` compares them again although nothing has changed."""
    _require_project_ready()
    result = project_manager.text_check(force)
    if result is None:
        raise HTTPException(status_code=404, detail="No lines to check.")
    return result

class TextApprovalRequest(BaseModel):
    ids: List[str] = Field(min_length=1)
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

@app.post("/api/text_check/approve")
async def approve_text_discrepancies(request: TextApprovalRequest):
    """CLAUDE CODE: Accept differences between the book and the lines, by their id in the text
    check; an approval ends when a line it is about changes. Returns the new text check."""
    _require_lines_kept()
    try:
        return project_manager.approve_text_discrepancies(request.ids, request.note)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"There is no text discrepancy {e.args[0]} (any more): "
                                                    "load the text check again.")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

class PutBackRequest(BaseModel):
    id: str

@app.post("/api/text_check/put_back")
async def put_back_text(request: PutBackRequest):
    """Correct the line of one difference from the book by the book (ProjectManager.put_back)."""
    _require_lines_kept()
    try:
        uids = project_manager.put_back(request.id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"There is no text discrepancy {request.id} (any more): "
                                                    "load the text check again.")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"uids": uids, "text_check": project_manager.text_check()}

class SpeakerOkRequest(BaseModel):
    ok: bool = True

@app.post("/api/chunks/{uid}/speaker_ok")
async def set_chunk_speaker_ok(uid: str, request: SpeakerOkRequest):
    """CLAUDE CODE: Mark a line's speaker as checked and fine (ok=false clears the mark)."""
    _require_lines_kept()
    return project_manager.set_speaker_ok(uid, request.ok)

class RelabelRequest(BaseModel):
    old: str
    new: str
    uids: LineUids      # the lines labelled `old` that the user saw

def _takes_the_voice(old, new, uids, voices, descriptions) -> bool:
    """Whether giving the lines `uids` of `old` the label `new` is a new name for `old`, which takes its voice along:
    no line keeps the label `old`, `new` is no speaker yet and has no voice, alias or description, and `old` has one of
    these or others use its voice."""
    # Without chunks.json there is no line to rename, and load_chunks would make the file.
    lines = project_manager.load_chunks() if os.path.exists(CHUNKS_PATH) else []
    named = set(uids)
    speakers = {line["speaker"] for line in lines}
    if (not new or new == old or named - {line["uid"] for line in lines} or old not in speakers or new in speakers
            or any(line["speaker"] == old and line["uid"] not in named for line in lines)):
        return False
    if ((voices.get(new) or {}).get("alias_of") or routing.chosen_voice(new, voices)
            or voice_descriptions.text_of(new, descriptions, voices)):
        return False
    return old in voices or old in descriptions or any((v or {}).get("alias_of") == old for v in voices.values())


@contextlib.contextmanager
def _changed_descriptions():
    """voice_descriptions.changed; 409 while another process saves them."""
    try:
        with voice_descriptions.changed(DATA_DIR, timeout=2) as descriptions:
            yield descriptions
    except TimeoutError as e:
        raise HTTPException(status_code=409, detail="Another process is saving the voices, so nothing was saved: "
                                                    "try again.") from e


@app.post("/api/speakers/relabel")
async def relabel_speaker(request: RelabelRequest):
    """CLAUDE CODE: Give those of the lines `uids` that are labelled `old` the label `new`. The uids tell these lines
    from those of another book, which can have the same labels. A new name takes the voice along (_takes_the_voice)."""
    _require_lines_kept()
    old, new = request.old.strip(), request.new.strip()
    # CLAUDE CODE: The lines can be renamed without these two files: one that cannot be used is left as it is.
    try:
        voices = read_voices(VOICE_CONFIG_PATH)
    except ProjectFileError:
        voices = None
    try:
        descriptions = voice_descriptions.read(DATA_DIR)
    except ProjectFileError:
        descriptions = {}
    moves = voices is not None and _takes_the_voice(old, new, request.uids, voices, descriptions)
    described = moves and old in descriptions
    if moves:
        running = project_manager.jobs.active("persona", "voices")
        if running:
            raise jobs.JobConflict(running)
        # Written under both names until the lines have the new one: a stop leaves a voice too many, never a line
        # without one.
        with _changed_voices() as saved:
            if old in saved:
                saved[new] = dict(saved[old] or {})
                if saved[new].get("alias_of") == new:
                    del saved[new]["alias_of"]
        if described:
            with _changed_descriptions() as descriptions:
                descriptions[new] = descriptions[old]
    try:
        changed = project_manager.relabel_speaker(old, new, request.uids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if moves:
        with _changed_voices() as saved:
            saved.pop(old, None)
            for voice in saved.values():
                if (voice or {}).get("alias_of") == old:
                    voice["alias_of"] = new
                if old in ((voice or {}).get("not_same_as") or []):
                    voice["not_same_as"] = [new if name == old else name for name in voice["not_same_as"]]
        if described:
            with _changed_descriptions() as descriptions:
                descriptions.pop(old, None)
    return {"status": "ok", "changed": changed, "voice_moved": moves,
            "voice_revision": None if voices is None else project_manager.voices_revision()}

## ── Projects ───────────────────────────────────────────────────

class ProjectSaveRequest(BaseModel):
    name: str
    overwrite: bool = False

@app.get("/api/projects")
async def list_projects():
    """The saved projects (project_store.list_revisions), automatic backups included."""
    return project_store.list_revisions(DATA_DIR)

@app.post("/api/projects/save")
async def save_project(request: ProjectSaveRequest):
    """Save the working project under a name. `left_out` of the reply names the damaged files that it is saved without:
    with exports/exports.json the exports are missing too."""
    _require_project_ready()
    _require_project_idle()
    try:
        project_manager.save_check_results()
        manifest = project_store.save_revision(DATA_DIR, CONFIG_PATH, request.name, overwrite=request.overwrite)
    except FileExistsError as e:
        # CLAUDE CODE: name_taken tells the page to ask about overwriting; other 409s have no such field.
        return JSONResponse({"detail": str(e), "name_taken": True}, status_code=409)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"The project could not be saved: {e}")
    logger.info(f"Project saved as '{manifest['name']}'")
    return {"status": "saved", "name": manifest["name"], "lines": manifest["lines"], "clips": manifest["clips"],
            "left_out": manifest["left_out"]}

@app.post("/api/projects/{name}/open")
async def open_project(name: str):
    """Make a saved project the working one; the project it replaces is saved as a backup.

    CLAUDE CODE: Nothing else may use the project files meanwhile. So this runs in the event
    loop from the busy check to the reset without an await, and so must every endpoint that
    touches the project (declared with `async def`, no await between its reads and writes).
    The work that runs in threads and child processes has jobs (jobs.py)."""
    await FileSends.finished()
    _require_project_idle()
    try:
        project_store.validate_revision(DATA_DIR, name)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    opened_name = "a backup" if name.startswith(project_store.AUTO_PREFIX) else f'"{name}"'
    backup = _backup_before(f"before {opened_name} was opened", protect=name)
    try:
        opened = project_store.open_revision(DATA_DIR, CONFIG_PATH, name, backup=backup)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Opening project {name} stopped: {e}. Close what uses the "
                                                    "file, then open the project again.")
    finally:
        project_manager.reset_after_open()
    _resume_lines(f"Open {name}")
    logger.info(f"Project '{name}' opened; the previous one is saved as {backup}")
    return {"status": "opened", "name": name, "backup": backup, "skipped_outputs": opened["skipped_outputs"],
            "left_files": opened["left_files"], "config_damaged": opened["config_damaged"],
            "changed_clips": opened["changed_clips"], "voice_revision": project_manager.voices_revision()}

@app.delete("/api/projects/{name}")
async def delete_project(name: str):
    """Delete a saved project, unless an interrupted open or upload needs it."""
    journal = _interrupted_open()
    if journal and (not journal["revision"] or name in (journal["revision"], journal["backup"])):
        detail = (f"Replacing the book by {journal['upload']} was interrupted and may need {name}: open the backup "
                  f"{journal['backup']} first." if journal["upload"] else
                  f"Opening a project was interrupted and may need {name}: open a saved project first.")
        raise HTTPException(status_code=409, detail=detail)
    try:
        project_store.delete_revision(DATA_DIR, name)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Project {name} could not be deleted: {e}")
    logger.info(f"Project '{name}' deleted")
    return {"status": "deleted", "name": name}

@app.get("/api/project/status")
async def get_project_status():
    """Whether the working project is complete and readable, how many lines it has, how many of those without
    their speakers a script retry asks the LLM for (retry_lines) or leaves as they are (retry_skips), or would ask
    for if the settings and the character guide were those of the script (retry_excluded; all three null while a file
    that cannot be used hides them), whether answers of the last one wait, the narration mode, and in earlier_run
    that a stage process runs which was started before the app was started again. `stages`: what is left of the work on
    the lines (ProjectManager.stages), null while a file that cannot be used or an interrupted open hides it."""
    stage = project_manager.jobs.active(*jobs.STAGES)
    interrupted, lines, asked, kept, excluded, waiting, narration, errors = None, None, None, None, None, None, None, []
    stages = None
    try:
        interrupted = project_store.interrupted_open(DATA_DIR)
    except OSError as e:
        interrupted = {"revision": None, "backup": None, "upload": None, "started_at": None}
        errors.append(_unknown_open_message(e))
    try:
        lines = len(load_speaker_lines(DATA_DIR))
    except (ProjectFileError, OSError) as e:
        errors.append(str(e))
    try:
        waiting = _waiting_answers()
        asked, kept, excluded = _failed_lines()
    except (ProjectFileError, OSError) as e:
        errors.append(str(e))
    try:
        narration = _narration()
    except (ProjectFileError, OSError) as e:
        errors.append(str(e))
    try:
        stages = None if interrupted else project_manager.stages()
    except (ProjectFileError, OSError) as e:
        errors.append(str(e))

    def read_guide():
        """As its readers do: only while it is switched on."""
        source = _current_source()
        load_for(DATA_DIR, source and source[1], config_store.load(CONFIG_PATH).generation.character_guide_section_chars > 0)
    for read in (lambda: config_store.load(CONFIG_PATH), lambda: read_voices(VOICE_CONFIG_PATH), read_guide,
                 lambda: voice_descriptions.read(DATA_DIR),
                 lambda: read_json_object(project_manager.text_check_path), project_manager.confirmed_hearings,
                 project_manager.exports.read):
        try:
            read()
        except (ProjectFileError, OSError) as e:
            errors.append(str(e))
    return {"interrupted_open": interrupted, "lines": lines, "retry_lines": asked, "retry_skips": kept,
            "retry_excluded": excluded, "waiting_answers": waiting, "narration": narration, "stages": stages,
            "earlier_run": str(jobs.JobConflict(stage)) if stage and stage.from_earlier_app else None,
            "error": " ".join(dict.fromkeys(errors)) or None}

class NarrationRequest(BaseModel):
    mode: Literal["multi"]

@app.post("/api/project/narration")
async def set_narration(request: NarrationRequest):
    """Convert a book with one narrator to a multi-voice book, which can be reviewed and get personas.
    Its lines and clips stay as they are. NARRATOR, the label that the review gives the narration, gets
    the narrator's voice unless it has one. Until a review has given every line its speaker, the
    narrator's label names none ("unreviewed", see speaker_checks.unnamed_labels)."""
    _require_project_ready()
    _require_project_idle()
    narration, backup = _narration(), None
    if narration["mode"] != request.mode:
        _require_settings()
        backup = _backup_before("before every character got a voice")
        voices = read_voices(VOICE_CONFIG_PATH)
        voice = routing.chosen_voice(narration.get("relabelled", narration["narrator"]), voices)
        if voice and not routing.chosen_voice("NARRATOR", voices):
            atomic_json_write({**voices, "NARRATOR": voice}, VOICE_CONFIG_PATH)
        # CLAUDE CODE: Last, so that a stop before it leaves a book that can be converted.
        save_narration(DATA_DIR, **{**narration, "mode": request.mode, "unreviewed": True})
    return {"narration": _narration(), "backup": backup, "voice_revision": project_manager.voices_revision()}

@app.get("/api/script/export")
async def export_script():
    """The script lines as a JSON download: those of chunks.json, else the generated script's."""
    entries = []
    for path in (CHUNKS_PATH, SCRIPT_PATH):
        if not entries and os.path.exists(path):
            entries = read_json_list(path)
    if not entries:
        raise HTTPException(status_code=404, detail="No script lines to download. Generate a script first.")
    lines = [{"speaker": get_speaker(entry), "text": entry.get("text") or "", "instruct": entry.get("instruct") or "",
              **({"structure": entry["structure"]} if entry.get("structure") else {})} for entry in entries]
    book = os.path.splitext(os.path.basename(_read_state().get("input_file_path") or "project"))[0]
    name = f"{book}_script.json"
    # CLAUDE CODE: HTTP headers hold ASCII only; as in Starlette's FileResponse.
    disposition = f'filename="{name}"' if quote(name) == name else f"filename*=utf-8''{quote(name)}"
    return Response(json.dumps(lines, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f"attachment; {disposition}"})

## ── Voice design ────────────────────────────────────────────────

def _library_voice(library: list, voice_id: str) -> dict:
    entry = next((v for v in library if v["id"] == voice_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail="Voice not found")
    return entry

def _delete_library_voice(folder: str, voice_id: str):
    """Take a voice out of a library; its clip stays while a voice of the project has it.
    CLAUDE CODE: A batch render uses the clips that the voices had at its start, so not while one works."""
    _require_project_ready()
    _require_project_idle()
    read_voices(VOICE_CONFIG_PATH)     # 409: without it nobody knows whether the clip is in use
    with voice_assets.changed_library(DATA_DIR, folder) as library:
        entry = _library_voice(library, voice_id)
        library.remove(entry)
    voice_assets.delete_if_unused(DATA_DIR, voice_assets.library_clip(folder, entry))

def _make_preview(engine, request: VoiceDesignPreviewRequest, language: str) -> dict:
    """Design a preview voice from the description of `request`, as the reply of the preview gives it."""
    wav_path, sr = engine.generate_voice_design(
        description=request.description, sample_text=request.sample_text, language=language)
    # Return relative URL for the static mount
    filename = os.path.basename(wav_path)
    result = {"status": "ok", "audio_url": f"/designed_voices/previews/{filename}", "language": language}
    result["duration"] = round(audio_duration_seconds(wav_path), 2)
    # CLAUDE CODE: A saved preview becomes the reference of a clone voice, so the page warns before that
    # is refused.
    problems = reference_problems(wav_path, request.sample_text, _clone_route())
    if problems:
        result["warning"] = (f"This preview cannot be saved as a voice: {'; '.join(problems)}. "
                             "Change the sample text or the description and generate another one.")
    return result


@app.post("/api/voice_design/sample")
async def voice_design_sample(request: VoiceDesignPreviewRequest, background_tasks: BackgroundTasks):
    """The preview of /api/voice_design/preview as a job, whose outputs are the reply of the preview."""
    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")
    language = request.language or config_store.load(CONFIG_PATH).language
    needs = _design_needs()
    models.plan(needs)
    job = _start_job(background_tasks, "voices", lambda job: _make_preview(engine, request, language), needs=needs)
    return {"status": "started", "job_id": job.id}


@app.post("/api/voice_design/preview")
async def voice_design_preview(request: VoiceDesignPreviewRequest):
    """Generate a preview voice from a text description."""
    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")

    language = request.language or config_store.load(CONFIG_PATH).language
    needs = _design_needs()
    models.plan(needs)

    def design():
        release = models.acquire(needs)
        try:
            return _make_preview(engine, request, language)
        finally:
            release()
    try:
        # CLAUDE CODE: In a thread: the model in this process waits for the calls of a render.
        return await run_in_threadpool(design)
    except (devices.DeviceError, model_manager.ModelError):
        raise
    except Exception as e:
        logger.error(f"Voice design preview failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def _require_design_library_free():
    """409 while the persona process, which writes the library of designed voices too, runs."""
    job = project_manager.jobs.active("persona")
    if job:
        raise jobs.JobConflict(job, f"{job.running_text} and saves its voices in the library: wait until it has finished.")

def _preview_path(preview_file: str) -> str:
    """The file of a preview, named as the reply of the preview names it."""
    if preview_file != os.path.basename(preview_file):
        raise HTTPException(status_code=400, detail="preview_file is the file name of a preview, without a folder")
    path = os.path.join(DATA_DIR, voice_assets.DESIGNED, "previews", preview_file)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Preview file not found")
    return path

def _voice_clip_name(name: str) -> str:
    """The start of the clip's file name for a library voice called `name`."""
    clip_name = project_store.sanitize_name(name)
    if not clip_name:
        raise HTTPException(status_code=400, detail="Invalid voice name")
    return clip_name

@app.post("/api/voice_design/save")
async def voice_design_save(request: VoiceDesignSaveRequest):
    """Save a preview voice as a permanent designed voice."""
    _require_design_library_free()
    clip_name = _voice_clip_name(request.name)
    if request.copy_of is None:
        source = _preview_path(request.preview_file)
        language = request.language or config_store.load(CONFIG_PATH).language
    else:
        original = _library_voice(voice_assets.read_library(DATA_DIR, voice_assets.DESIGNED), request.copy_of)
        source = os.path.join(DATA_DIR, voice_assets.library_clip(voice_assets.DESIGNED, original))
        language = original.get("language")
        if not os.path.isfile(source):
            raise HTTPException(status_code=404, detail="The audio of this voice is missing: generate a preview")
    _refuse_clip(reference_problems(source, request.sample_text, _clone_route()))
    entry = voice_assets.add_voice(DATA_DIR, voice_assets.DESIGNED, clip_name, source, name=request.name,
                                   description=request.description, sample_text=request.sample_text, language=language)
    logger.info(f"Designed voice saved: '{request.name}' as {entry['filename']}")
    return {"status": "saved", "voice_id": entry["id"]}

@app.put("/api/voice_design/{voice_id}")
async def voice_design_update(voice_id: str, request: VoiceDesignUpdateRequest):
    """Change a designed voice in place. With `preview_file` it gets new audio, and the clone voices of the
    project that have the old clip get the new one, after a backup; their rendered lines become pending.
    The reply names them in `moved`. Without it no voice changes."""
    _require_project_ready()
    _require_project_idle()
    entry = _library_voice(voice_assets.read_library(DATA_DIR, voice_assets.DESIGNED), voice_id)
    clip_name = _voice_clip_name(request.name)
    changes = {"name": request.name, "description": request.description, "sample_text": request.text}
    moved, backup, new_clip, released = [], None, None, []
    if request.preview_file is not None:
        preview_path = _preview_path(request.preview_file)
        _refuse_clip(reference_problems(preview_path, request.text, _clone_route()))
        changes["language"] = request.language or config_store.load(CONFIG_PATH).language
        old_clip = voice_assets.library_clip(voice_assets.DESIGNED, entry)
        released = [old_clip]
        voices = read_voices(VOICE_CONFIG_PATH)
        # CLAUDE CODE: Only clone voices. A voice of another type can have the clip from before, and its rendered
        # lines are signed with that file, so it keeps it.
        moved = [speaker for speaker, voice in voices.items()
                 if voice and voice.get("type") == "clone" and voice.get("ref_audio")
                 and voice_assets.clip_key(DATA_DIR, voice["ref_audio"]) == voice_assets.clip_key(DATA_DIR, old_clip)]
        if moved:
            backup = _backup_before("before a voice was changed")
        for speaker in moved:
            voice = voices[speaker]
            released += voice_assets.voice_files(voice)
            voice.pop("ref_check", None)    # it is about the old clip
            if voice.get("description") == entry.get("description"):
                voice["description"] = request.description
    try:
        if request.preview_file is not None:
            new_clip = voice_assets.add_clip(DATA_DIR, voice_assets.DESIGNED, clip_name, preview_path)
            changes["filename"] = os.path.basename(new_clip)
        if moved:
            for speaker in moved:
                voices[speaker].update(ref_audio=new_clip, ref_text=request.text, ref_language=changes["language"])
                voice_assets.forget_design(voices[speaker])
            atomic_json_write(voices, VOICE_CONFIG_PATH)
        with voice_assets.changed_library(DATA_DIR, voice_assets.DESIGNED) as library:
            _library_voice(library, voice_id).update(changes)
    except BaseException:
        if new_clip:
            voice_assets.delete_if_unused(DATA_DIR, new_clip)
        raise
    for path in released:
        voice_assets.delete_if_unused(DATA_DIR, path)
    logger.info(f"Designed voice updated: '{request.name}' ({voice_id})"
                + (f"; new clip for {', '.join(moved)}" if moved else ""))
    return {"status": "updated", "voice_id": voice_id, "moved": moved, "backup": backup,
            "voice_revision": project_manager.voices_revision()}

@app.get("/api/voice_design/list")
async def voice_design_list():
    """List all saved designed voices."""
    return voice_assets.read_library(DATA_DIR, voice_assets.DESIGNED)

@app.delete("/api/voice_design/{voice_id}")
async def voice_design_delete(voice_id: str):
    """Delete a saved designed voice."""
    _delete_library_voice(voice_assets.DESIGNED, voice_id)
    logger.info(f"Designed voice deleted: {voice_id}")
    return {"status": "deleted", "voice_id": voice_id}

## ── Clone Voice Uploads ───────────────────────────────────────

ALLOWED_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg"}

@app.get("/api/clone_voices/list")
async def clone_voices_list():
    """List all uploaded clone voices, each with `seconds`, the length of its clip (None when it cannot be read)."""
    return [{**entry, "seconds": _clip_seconds(voice_assets.library_clip(voice_assets.UPLOADED, entry))}
            for entry in voice_assets.read_library(DATA_DIR, voice_assets.UPLOADED)]

@app.post("/api/clone_voices/upload")
async def clone_voices_upload(file: UploadFile = File(...)):
    """Upload an audio file for voice cloning; it is recorded as speech in the book's language. One that the
    engine of clone voices cannot use is refused; what it says is asked for when a voice gets it."""
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_AUDIO_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported format. Use: {', '.join(ALLOWED_AUDIO_EXTS)}")

    base_name = os.path.splitext(file.filename)[0]
    safe_name = project_store.sanitize_name(base_name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid filename")
    language = config_store.load(CONFIG_PATH).language

    voice_assets.read_library(DATA_DIR, voice_assets.UPLOADED)      # 409 before the file is taken

    received = os.path.join(DATA_DIR, voice_assets.UPLOADED, f".upload_{uuid.uuid4().hex}{ext}")
    try:
        os.makedirs(os.path.dirname(received), exist_ok=True)
        async with aiofiles.open(received, "wb") as out_file:
            await out_file.write(await file.read())
        _refuse_clip(reference_problems(received, None, _clone_route()))
        entry = voice_assets.add_voice(DATA_DIR, voice_assets.UPLOADED, safe_name, received, name=base_name,
                                       language=language)
    finally:
        if os.path.exists(received):
            os.remove(received)

    logger.info(f"Clone voice uploaded: '{base_name}' as {entry['filename']}")
    return {"status": "uploaded", "voice_id": entry["id"], "filename": entry["filename"]}

@app.put("/api/clone_voices/{voice_id}")
async def clone_voices_update(voice_id: str, request: RecordingUpdateRequest):
    """Change the name of an uploaded recording and the words that it says, in its library only: no clip and no voice
    changes."""
    _require_project_ready()
    _voice_clip_name(request.name)      # 400 for a name that cannot be used
    with voice_assets.changed_library(DATA_DIR, voice_assets.UPLOADED) as library:
        entry = _library_voice(library, voice_id)
        entry["name"] = request.name
        if request.sample_text and request.sample_text.strip():
            entry["sample_text"] = request.sample_text
        else:
            entry.pop("sample_text", None)
    return {"status": "updated", "voice_id": voice_id}

@app.delete("/api/clone_voices/{voice_id}")
async def clone_voices_delete(voice_id: str):
    """Delete an uploaded clone voice."""
    _delete_library_voice(voice_assets.UPLOADED, voice_id)
    logger.info(f"Clone voice deleted: {voice_id}")
    return {"status": "deleted", "voice_id": voice_id}

## ── Deferred Features ─────────────────────────────────────────

def _not_available(feature: str) -> HTTPException:
    return HTTPException(status_code=404, detail=config_store.not_available(feature) + ".")


def deferred(feature: str):
    """Decorator that closes the endpoint of a feature this release does not offer: it answers 404.
    CLAUDE CODE: The endpoint that FastAPI gets has no parameters, so it reads nothing of the request."""
    def close(endpoint):
        async def refuse():
            raise _not_available(feature)
        refuse.__name__ = endpoint.__name__
        return refuse
    return close

## ── LoRA Training ──────────────────────────────────────────────

LORA_MODELS_MANIFEST = os.path.join(LORA_MODELS_DIR, "manifest.json")

def _load_manifest(path):
    """Load a JSON manifest file, returning [] on missing or corrupt file."""
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, ValueError):
            pass
    return []

def _save_manifest(path, manifest):
    """Write a JSON manifest file."""
    atomic_json_write(manifest, path)

def _load_builtin_lora_manifest():
    """Load built-in LoRA manifest from HF (with local fallback). Returns ALL entries with download status."""
    entries = fetch_builtin_manifest(BUILTIN_LORA_DIR)
    result = []
    for entry in entries:
        entry = dict(entry)  # avoid mutating cached list
        local_id = entry["id"] if entry["id"].startswith("builtin_") else f"builtin_{entry['id']}"
        downloaded = is_adapter_downloaded(local_id, BUILTIN_LORA_DIR)
        entry["id"] = local_id
        entry["builtin"] = True
        entry["downloaded"] = downloaded
        entry["adapter_path"] = f"builtin_lora/{local_id}" if downloaded else None
        result.append(entry)
    return result

@app.post("/api/lora/upload_dataset")
@deferred("LoRA training")
async def lora_upload_dataset(file: UploadFile = File(...)):
    """Upload a ZIP containing WAV files and metadata.jsonl."""
    if not file.filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="File must be a .zip archive")

    # Derive dataset name from ZIP filename
    dataset_name = re.sub(r'[^\w\- ]', '', os.path.splitext(file.filename)[0]).strip()
    dataset_name = re.sub(r'\s+', '_', dataset_name).lower()
    if not dataset_name:
        raise HTTPException(status_code=400, detail="Invalid dataset name from filename")

    dataset_dir = os.path.join(LORA_DATASETS_DIR, dataset_name)
    if os.path.exists(dataset_dir):
        raise HTTPException(status_code=400, detail=f"Dataset '{dataset_name}' already exists")

    # Save ZIP temporarily, then extract
    tmp_path = os.path.join(LORA_DATASETS_DIR, f"_tmp_{dataset_name}.zip")
    try:
        async with aiofiles.open(tmp_path, "wb") as out_file:
            content = await file.read()
            await out_file.write(content)

        os.makedirs(dataset_dir, exist_ok=True)
        with zipfile.ZipFile(tmp_path, "r") as zf:
            zf.extractall(dataset_dir)

        # Check for metadata.jsonl (may be inside a subdirectory)
        metadata_path = os.path.join(dataset_dir, "metadata.jsonl")
        if not os.path.exists(metadata_path):
            # Check one level deep
            for entry in os.listdir(dataset_dir):
                candidate = os.path.join(dataset_dir, entry, "metadata.jsonl")
                if os.path.isdir(os.path.join(dataset_dir, entry)) and os.path.exists(candidate):
                    # Move contents up
                    nested = os.path.join(dataset_dir, entry)
                    for item in os.listdir(nested):
                        shutil.move(os.path.join(nested, item), os.path.join(dataset_dir, item))
                    os.rmdir(nested)
                    metadata_path = os.path.join(dataset_dir, "metadata.jsonl")
                    break

        if not os.path.exists(metadata_path):
            shutil.rmtree(dataset_dir)
            raise HTTPException(status_code=400, detail="ZIP must contain metadata.jsonl")

        # Count samples
        sample_count = 0
        with open(metadata_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    sample_count += 1

        logger.info(f"LoRA dataset uploaded: '{dataset_name}' ({sample_count} samples)")
        return {"status": "uploaded", "dataset_id": dataset_name, "sample_count": sample_count}

    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

@app.post("/api/lora/generate_dataset")
@deferred("LoRA training")
async def lora_generate_dataset(request: LoraGenerateDatasetRequest, background_tasks: BackgroundTasks):
    """Generate a LoRA training dataset with the voice design model.

    Generates multiple audio samples with the same voice description,
    saving them as a ready-to-train dataset.
    """
    if process_state["dataset_gen"]["running"]:
        raise HTTPException(status_code=400, detail="Dataset generation already running")

    # Build unified sample list from either format
    sample_list = []
    if request.samples:
        for s in request.samples:
            if s.text.strip():
                sample_list.append({"emotion": s.emotion.strip(), "text": s.text.strip()})
    elif request.texts:
        for t in request.texts:
            if t.strip():
                sample_list.append({"emotion": "", "text": t.strip()})

    if not sample_list:
        raise HTTPException(status_code=400, detail="Provide at least one sample text")

    safe_name = project_store.sanitize_name(request.name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid dataset name")

    dataset_dir = os.path.join(LORA_DATASETS_DIR, safe_name)
    if os.path.exists(dataset_dir):
        raise HTTPException(status_code=400, detail=f"Dataset '{safe_name}' already exists")

    total = len(sample_list)
    root_description = request.description.strip()

    def task():
        process_state["dataset_gen"]["running"] = True
        process_state["dataset_gen"]["logs"] = [
            f"Generating {total} samples with VoiceDesign..."
        ]
        try:
            engine = project_manager.get_engine()
            if not engine:
                process_state["dataset_gen"]["logs"].append("Error: TTS engine not initialized")
                return

            os.makedirs(dataset_dir, exist_ok=True)
            metadata_lines = []
            completed = 0

            for i, sample in enumerate(sample_list):
                text = sample["text"]
                emotion = sample["emotion"]
                # Build full description: root + emotion if provided
                description = f"{root_description}, {emotion}" if emotion else root_description

                process_state["dataset_gen"]["logs"].append(
                    f"[{i+1}/{total}] {('[' + emotion + '] ' if emotion else '')}\"{ text[:60]}{'...' if len(text) > 60 else ''}\""
                )
                try:
                    wav_path, sr = engine.generate_voice_design(
                        description=description,
                        sample_text=text,
                        language=request.language,
                    )
                    # Copy to dataset dir with sequential name
                    dest_filename = f"sample_{i:03d}.wav"
                    dest_path = os.path.join(dataset_dir, dest_filename)
                    shutil.copy2(wav_path, dest_path)

                    # Save first successful sample as ref.wav for consistent speaker embedding
                    if completed == 0:
                        shutil.copy2(wav_path, os.path.join(dataset_dir, "ref.wav"))

                    metadata_lines.append(json.dumps({
                        "audio_filepath": dest_filename,
                        "text": text,
                        "ref_audio": "ref.wav",
                    }, ensure_ascii=False))
                    completed += 1
                    process_state["dataset_gen"]["logs"].append(
                        f"  Saved {dest_filename}"
                    )
                except Exception as e:
                    process_state["dataset_gen"]["logs"].append(
                        f"  Failed: {e}"
                    )

            # Write metadata.jsonl
            metadata_path = os.path.join(dataset_dir, "metadata.jsonl")
            with open(metadata_path, "w", encoding="utf-8") as f:
                f.write("\n".join(metadata_lines) + "\n")

            process_state["dataset_gen"]["logs"].append(
                f"Dataset '{safe_name}' complete: {completed}/{total} samples generated."
            )
            logger.info(f"LoRA dataset generated: '{safe_name}' ({completed} samples)")

        except Exception as e:
            process_state["dataset_gen"]["logs"].append(f"Error: {e}")
            logger.error(f"Dataset generation error: {e}")
            # Clean up partial dataset on failure
            if os.path.exists(dataset_dir):
                shutil.rmtree(dataset_dir)
        finally:
            process_state["dataset_gen"]["running"] = False

    background_tasks.add_task(task)
    return {"status": "started", "dataset_id": safe_name, "total": total}

@app.get("/api/lora/datasets")
@deferred("LoRA training")
async def lora_list_datasets():
    """List uploaded LoRA training datasets."""
    datasets = []
    if not os.path.exists(LORA_DATASETS_DIR):
        return datasets

    for name in sorted(os.listdir(LORA_DATASETS_DIR)):
        dataset_dir = os.path.join(LORA_DATASETS_DIR, name)
        if not os.path.isdir(dataset_dir):
            continue
        metadata_path = os.path.join(dataset_dir, "metadata.jsonl")
        sample_count = 0
        if os.path.exists(metadata_path):
            with open(metadata_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        sample_count += 1
        datasets.append({"dataset_id": name, "sample_count": sample_count})
    return datasets

@app.delete("/api/lora/datasets/{dataset_id}")
@deferred("LoRA training")
async def lora_delete_dataset(dataset_id: str):
    """Delete an uploaded dataset."""
    dataset_dir = os.path.join(LORA_DATASETS_DIR, dataset_id)
    if not os.path.isdir(dataset_dir):
        raise HTTPException(status_code=404, detail="Dataset not found")

    shutil.rmtree(dataset_dir)
    logger.info(f"LoRA dataset deleted: {dataset_id}")
    return {"status": "deleted", "dataset_id": dataset_id}

@app.post("/api/lora/train")
@deferred("LoRA training")
async def lora_start_training(request: LoraTrainingRequest, background_tasks: BackgroundTasks):
    """Start LoRA training as a subprocess."""
    project_manager.jobs.require_free("lora_training")

    # Validate dataset exists
    dataset_dir = os.path.join(LORA_DATASETS_DIR, request.dataset_id)
    if not os.path.isdir(dataset_dir):
        raise HTTPException(status_code=400, detail=f"Dataset '{request.dataset_id}' not found")

    # Build output directory
    safe_name = project_store.sanitize_name(request.name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid adapter name")

    adapter_id = f"{safe_name}_{int(time.time())}"
    output_dir = os.path.join(LORA_MODELS_DIR, adapter_id)

    # Unload TTS engine to free GPU
    if project_manager.reset_engine():
        logger.info("Unloading TTS engine for LoRA training...")
        gc.collect()

    # Build subprocess command
    command = [
        sys.executable, "-u", "train_lora.py",
        "--data_dir", dataset_dir,
        "--output_dir", output_dir,
        "--epochs", str(request.epochs),
        "--lr", str(request.lr),
        "--batch_size", str(request.batch_size),
        "--lora_r", str(request.lora_r),
        "--lora_alpha", str(request.lora_alpha),
        "--gradient_accumulation_steps", str(request.gradient_accumulation_steps),
        "--language", request.language,
    ]

    def train(job):
        run_process(command, job, after=lambda log: on_training_complete())

    def on_training_complete():
        """After training subprocess finishes, update manifest if adapter was saved."""
        # Check if training produced an adapter
        if os.path.isdir(output_dir) and os.path.exists(os.path.join(output_dir, "training_meta.json")):
            try:
                with open(os.path.join(output_dir, "training_meta.json"), "r") as f:
                    meta = json.load(f)

                manifest = _load_manifest(LORA_MODELS_MANIFEST)
                manifest.append({
                    "id": adapter_id,
                    "name": request.name,
                    "dataset_id": request.dataset_id,
                    "epochs": meta.get("epochs", request.epochs),
                    "final_loss": meta.get("final_loss"),
                    "sample_count": meta.get("num_samples"),
                    "lora_r": meta.get("lora_r"),
                    "lr": meta.get("lr"),
                    "created": time.time(),
                })
                _save_manifest(LORA_MODELS_MANIFEST, manifest)
                logger.info(f"LoRA adapter registered: {adapter_id}")
            except Exception as e:
                logger.error(f"Failed to update LoRA manifest: {e}")

    _start_job(background_tasks, "lora_training", train)
    return {"status": "started", "adapter_id": adapter_id}

@app.get("/api/lora/models")
@deferred("The LoRA voice library")
async def lora_list_models():
    """List all LoRA adapters (built-in + user-trained)."""
    models = _load_builtin_lora_manifest() + _load_manifest(LORA_MODELS_MANIFEST)
    for m in models:
        is_builtin = m.get("builtin", False)
        is_downloaded = m.get("downloaded", True)  # user-trained are always downloaded

        if not is_downloaded:
            m["preview_audio_url"] = None
            continue

        if is_builtin:
            adapter_dir = os.path.join(BUILTIN_LORA_DIR, m["id"])
            url_prefix = f"/builtin_lora/{m['id']}"
        else:
            adapter_dir = os.path.join(LORA_MODELS_DIR, m["id"])
            url_prefix = f"/lora_models/{m['id']}"
        preview_path = os.path.join(adapter_dir, "preview_sample.wav")
        m["preview_audio_url"] = f"{url_prefix}/preview_sample.wav" if os.path.exists(preview_path) else None
    return models

@app.delete("/api/lora/models/{adapter_id}")
@deferred("The LoRA voice library")
async def lora_delete_model(adapter_id: str):
    """Delete a trained LoRA adapter. Built-in adapters cannot be deleted."""
    builtin = _load_builtin_lora_manifest()
    if any(m["id"] == adapter_id for m in builtin):
        raise HTTPException(status_code=403, detail="Built-in adapters cannot be deleted")
    manifest = _load_manifest(LORA_MODELS_MANIFEST)
    entry = next((m for m in manifest if m["id"] == adapter_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail="Adapter not found")

    # Delete adapter directory
    adapter_dir = os.path.join(LORA_MODELS_DIR, adapter_id)
    if os.path.isdir(adapter_dir):
        shutil.rmtree(adapter_dir)

    # Remove from manifest
    manifest = [m for m in manifest if m["id"] != adapter_id]
    _save_manifest(LORA_MODELS_MANIFEST, manifest)

    logger.info(f"LoRA adapter deleted: {adapter_id}")
    return {"status": "deleted", "adapter_id": adapter_id}

@app.post("/api/lora/download/{adapter_id}")
@deferred("The LoRA voice library")
async def lora_download_builtin(adapter_id: str):
    """Download a built-in LoRA adapter from HuggingFace."""
    manifest = fetch_builtin_manifest(BUILTIN_LORA_DIR)
    hf_name = adapter_id.replace("builtin_", "", 1)
    entry = next((e for e in manifest if e["id"] == hf_name or e["id"] == adapter_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail=f"Unknown built-in adapter: {adapter_id}")

    if is_adapter_downloaded(adapter_id, BUILTIN_LORA_DIR):
        return {"status": "already_downloaded", "adapter_id": adapter_id}

    try:
        download_builtin_adapter(adapter_id, BUILTIN_LORA_DIR)
        logger.info(f"Built-in adapter downloaded: {adapter_id}")
        return {"status": "downloaded", "adapter_id": adapter_id}
    except Exception as e:
        logger.error(f"Download failed for {adapter_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/lora/test")
@deferred("The LoRA voice library")
async def lora_test_model(request: LoraTestRequest):
    """Generate test audio using a LoRA adapter (built-in or user-trained)."""
    # Check both manifests
    builtin = _load_builtin_lora_manifest()
    user_trained = _load_manifest(LORA_MODELS_MANIFEST)
    all_adapters = builtin + user_trained
    entry = next((m for m in all_adapters if m["id"] == request.adapter_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail="Adapter not found")

    is_builtin = entry.get("builtin", False)
    if is_builtin:
        adapter_dir = os.path.join(BUILTIN_LORA_DIR, request.adapter_id)
        audio_url_prefix = f"/builtin_lora/{request.adapter_id}"
    else:
        adapter_dir = os.path.join(LORA_MODELS_DIR, request.adapter_id)
        audio_url_prefix = f"/lora_models/{request.adapter_id}"

    if not os.path.isdir(adapter_dir) and is_builtin:
        try:
            download_builtin_adapter(request.adapter_id, BUILTIN_LORA_DIR)
            adapter_dir = os.path.join(BUILTIN_LORA_DIR, request.adapter_id)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Auto-download failed: {e}")
    elif not os.path.isdir(adapter_dir):
        raise HTTPException(status_code=404, detail="Adapter files not found")

    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")

    try:
        output_filename = f"test_{request.adapter_id}_{int(time.time())}.wav"
        output_path = os.path.join(adapter_dir, output_filename)

        voice_data = {
            "type": "lora",
            "adapter_id": request.adapter_id,
            "adapter_path": adapter_dir,
        }
        voice_config = {"_lora_test_": voice_data}
        engine.generate_voice(
            render_request.RenderRequest(request.text, request.instruct or "", "", render_request.draw_seed(), "random"),
            speaker="_lora_test_",
            voice_config=voice_config,
            output_path=output_path,
        )

        return {
            "status": "ok",
            "audio_url": f"{audio_url_prefix}/{output_filename}",
        }
    except Exception as e:
        logger.error(f"LoRA test generation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

LORA_PREVIEW_TEXT = "The ancient library stood at the crossroads of two forgotten paths, its weathered stone walls covered in ivy that had been growing for centuries."

@app.post("/api/lora/preview/{adapter_id}")
@deferred("The LoRA voice library")
async def lora_preview(adapter_id: str):
    """Generate or return cached preview audio for a LoRA adapter."""
    builtin = _load_builtin_lora_manifest()
    user_trained = _load_manifest(LORA_MODELS_MANIFEST)
    all_adapters = builtin + user_trained
    entry = next((m for m in all_adapters if m["id"] == adapter_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail="Adapter not found")

    is_builtin = entry.get("builtin", False)
    if is_builtin:
        adapter_dir = os.path.join(BUILTIN_LORA_DIR, adapter_id)
        url_prefix = f"/builtin_lora/{adapter_id}"
    else:
        adapter_dir = os.path.join(LORA_MODELS_DIR, adapter_id)
        url_prefix = f"/lora_models/{adapter_id}"

    if not os.path.isdir(adapter_dir) and is_builtin:
        try:
            download_builtin_adapter(adapter_id, BUILTIN_LORA_DIR)
            adapter_dir = os.path.join(BUILTIN_LORA_DIR, adapter_id)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Auto-download failed: {e}")
    elif not os.path.isdir(adapter_dir):
        raise HTTPException(status_code=404, detail="Adapter files not found")

    preview_path = os.path.join(adapter_dir, "preview_sample.wav")

    # Return cached if exists
    if os.path.exists(preview_path):
        return {"status": "cached", "audio_url": f"{url_prefix}/preview_sample.wav"}

    # Generate preview
    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")

    try:
        voice_data = {
            "type": "lora",
            "adapter_id": adapter_id,
            "adapter_path": adapter_dir,
        }
        voice_config = {"_lora_preview_": voice_data}
        engine.generate_voice(
            render_request.RenderRequest(LORA_PREVIEW_TEXT, "", "", render_request.draw_seed(), "random"),
            speaker="_lora_preview_",
            voice_config=voice_config,
            output_path=preview_path,
        )
        return {"status": "generated", "audio_url": f"{url_prefix}/preview_sample.wav"}
    except Exception as e:
        logger.error(f"LoRA preview generation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

## ── Dataset Builder ──────────────────────────────────────────

def _load_builder_state(name):
    """Load project state from dataset builder working directory."""
    state_path = os.path.join(DATASET_BUILDER_DIR, name, "state.json")
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                state = json.load(f)
            # Ensure new fields exist for backward compat
            state.setdefault("description", "")
            state.setdefault("global_seed", "")
            state.setdefault("samples", [])
            return state
        except Exception:
            pass
    return {"description": "", "global_seed": "", "samples": []}

def _save_builder_state(name, state):
    """Save per-sample state to dataset builder working directory."""
    work_dir = os.path.join(DATASET_BUILDER_DIR, name)
    os.makedirs(work_dir, exist_ok=True)
    with open(os.path.join(work_dir, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

@app.get("/api/dataset_builder/list")
@deferred("The dataset builder")
async def dataset_builder_list():
    """List existing dataset builder projects."""
    projects = []
    if os.path.isdir(DATASET_BUILDER_DIR):
        for name in sorted(os.listdir(DATASET_BUILDER_DIR)):
            state_path = os.path.join(DATASET_BUILDER_DIR, name, "state.json")
            if os.path.isfile(state_path):
                state = _load_builder_state(name)
                samples = state.get("samples", [])
                projects.append({
                    "name": name,
                    "description": state.get("description", ""),
                    "sample_count": len(samples),
                    "done_count": sum(1 for s in samples if s.get("status") == "done"),
                })
    return projects

@app.post("/api/dataset_builder/create")
@deferred("The dataset builder")
async def dataset_builder_create(request: DatasetBuilderCreateRequest):
    """Create a new dataset builder project."""
    safe_name = project_store.sanitize_name(request.name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid dataset name")
    work_dir = os.path.join(DATASET_BUILDER_DIR, safe_name)
    if os.path.exists(work_dir):
        raise HTTPException(status_code=400, detail=f"Project '{safe_name}' already exists")
    _save_builder_state(safe_name, {"description": "", "global_seed": "", "samples": []})
    return {"name": safe_name}

@app.post("/api/dataset_builder/update_meta")
@deferred("The dataset builder")
async def dataset_builder_update_meta(request: DatasetBuilderUpdateMetaRequest):
    """Update project description and global seed without touching samples."""
    safe_name = project_store.sanitize_name(request.name)
    work_dir = os.path.join(DATASET_BUILDER_DIR, safe_name)
    if not os.path.exists(work_dir):
        raise HTTPException(status_code=404, detail="Project not found")
    state = _load_builder_state(safe_name)
    state["description"] = request.description
    state["global_seed"] = request.global_seed
    _save_builder_state(safe_name, state)
    return {"status": "ok"}

@app.post("/api/dataset_builder/update_rows")
@deferred("The dataset builder")
async def dataset_builder_update_rows(request: DatasetBuilderUpdateRowsRequest):
    """Update row definitions, preserving existing generation status/audio."""
    safe_name = project_store.sanitize_name(request.name)
    work_dir = os.path.join(DATASET_BUILDER_DIR, safe_name)
    if not os.path.exists(work_dir):
        raise HTTPException(status_code=404, detail="Project not found")
    state = _load_builder_state(safe_name)
    existing = state.get("samples", [])
    # Merge: keep status/audio_url from existing samples where text unchanged
    new_samples = []
    for i, row in enumerate(request.rows):
        sample = {
            "emotion": row.get("emotion", ""),
            "text": row.get("text", "").strip(),
            "seed": row.get("seed", ""),
            "status": "pending",
            "audio_url": None,
        }
        if i < len(existing):
            old = existing[i]
            # Preserve generation state if text unchanged (trimmed comparison)
            if old.get("text", "").strip() == sample["text"]:
                sample["status"] = old.get("status", "pending")
                sample["audio_url"] = old.get("audio_url")
        new_samples.append(sample)
    state["samples"] = new_samples
    _save_builder_state(safe_name, state)
    return {"status": "ok", "sample_count": len(new_samples)}

@app.post("/api/dataset_builder/generate_sample")
@deferred("The dataset builder")
async def dataset_builder_generate_sample(request: DatasetSampleGenRequest):
    """Generate a single dataset sample using VoiceDesign."""
    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")

    work_dir = os.path.join(DATASET_BUILDER_DIR, request.dataset_name)
    os.makedirs(work_dir, exist_ok=True)

    try:
        wav_path, sr = engine.generate_voice_design(
            description=request.description,
            sample_text=request.text,
            seed=request.seed,
        )

        dest_filename = f"sample_{request.sample_index:03d}.wav"
        dest_path = os.path.join(work_dir, dest_filename)
        shutil.copy2(wav_path, dest_path)

        # Update state (cache-bust URL so browser loads fresh audio on regen)
        cache_bust = int(time.time())
        audio_url = f"/dataset_builder/{request.dataset_name}/{dest_filename}?t={cache_bust}"
        state = _load_builder_state(request.dataset_name)
        samples = state.get("samples", [])
        # Ensure list is large enough
        while len(samples) <= request.sample_index:
            samples.append({"status": "pending"})
        existing_sample = samples[request.sample_index] if request.sample_index < len(samples) else {}
        samples[request.sample_index] = {
            **existing_sample,
            "status": "done",
            "audio_url": audio_url,
            "text": request.text.strip(),
            "description": request.description,
        }
        state["samples"] = samples
        _save_builder_state(request.dataset_name, state)

        return {
            "status": "done",
            "sample_index": request.sample_index,
            "audio_url": audio_url,
        }
    except Exception as e:
        logger.error(f"Dataset builder sample generation failed: {e}")
        # Mark as error in state
        state = _load_builder_state(request.dataset_name)
        samples = state.get("samples", [])
        while len(samples) <= request.sample_index:
            samples.append({"status": "pending"})
        samples[request.sample_index] = {"status": "error", "error": str(e)}
        state["samples"] = samples
        _save_builder_state(request.dataset_name, state)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/dataset_builder/generate_batch")
@deferred("The dataset builder")
async def dataset_builder_generate_batch(request: DatasetBatchGenRequest):
    """Batch generate dataset samples as a background task."""
    if process_state["dataset_builder"]["running"]:
        raise HTTPException(status_code=400, detail="Dataset generation already running")

    if not request.samples or len(request.samples) == 0:
        raise HTTPException(status_code=400, detail="No samples provided")

    safe_name = project_store.sanitize_name(request.name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid dataset name")

    work_dir = os.path.join(DATASET_BUILDER_DIR, safe_name)
    os.makedirs(work_dir, exist_ok=True)
    root_desc = request.description.strip()

    # Determine which indices to generate
    if request.indices is not None:
        to_generate = request.indices
    else:
        to_generate = list(range(len(request.samples)))

    total = len(to_generate)

    engine = project_manager.get_engine()
    if not engine:
        raise HTTPException(status_code=500, detail="Failed to initialize TTS engine")

    # Snapshot request data for the thread (request object may not survive)
    samples_snapshot = [(s.emotion.strip(), s.text.strip()) for s in request.samples]
    global_seed = request.global_seed
    per_seeds = request.seeds

    def task():
        process_state["dataset_builder"]["running"] = True
        process_state["dataset_builder"]["logs"] = []
        process_state["dataset_builder"]["cancel"] = False

        state = _load_builder_state(safe_name)
        samples_state = state.get("samples", [])
        # Ensure list is large enough for all samples
        while len(samples_state) < len(samples_snapshot):
            samples_state.append({"status": "pending"})

        completed = 0
        for i, idx in enumerate(to_generate):
            if process_state["dataset_builder"]["cancel"]:
                process_state["dataset_builder"]["logs"].append(f"[CANCEL] Stopped at {completed}/{total}")
                break

            emotion, text = samples_snapshot[idx]
            description = f"{root_desc}, {emotion}" if emotion else root_desc

            # Mark as generating (preserve existing fields like emotion, seed)
            existing_s = samples_state[idx] if idx < len(samples_state) else {}
            samples_state[idx] = {**existing_s, "status": "generating", "text": text, "emotion": emotion, "description": description}
            state["samples"] = samples_state
            _save_builder_state(safe_name, state)

            process_state["dataset_builder"]["logs"].append(
                f"[{i+1}/{total}] {('[' + emotion + '] ' if emotion else '')}\"{text[:60]}{'...' if len(text) > 60 else ''}\""
            )

            try:
                # Resolve seed: per-line > global > random
                seed = -1
                if per_seeds and idx < len(per_seeds) and per_seeds[idx] >= 0:
                    seed = per_seeds[idx]
                elif global_seed >= 0:
                    seed = global_seed

                wav_path, sr = engine.generate_voice_design(
                    description=description,
                    sample_text=text,
                    seed=seed,
                )
                dest_filename = f"sample_{idx:03d}.wav"
                dest_path = os.path.join(work_dir, dest_filename)
                shutil.copy2(wav_path, dest_path)

                samples_state[idx] = {
                    **samples_state[idx],
                    "status": "done",
                    "audio_url": f"/dataset_builder/{safe_name}/{dest_filename}?t={int(time.time())}",
                    "text": text,
                    "emotion": emotion,
                    "description": description,
                }
                completed += 1
            except Exception as e:
                logger.error(f"Dataset builder sample {idx} failed: {e}")
                process_state["dataset_builder"]["logs"].append(f"  Error: {e}")
                samples_state[idx] = {**samples_state[idx], "status": "error", "error": str(e), "text": text, "emotion": emotion}

            state["samples"] = samples_state
            _save_builder_state(safe_name, state)

        process_state["dataset_builder"]["logs"].append(
            f"[DONE] Generated {completed}/{total} samples"
        )
        process_state["dataset_builder"]["running"] = False

    threading.Thread(target=task, daemon=True).start()
    return {"status": "started", "dataset_name": safe_name, "total": total}

@app.post("/api/dataset_builder/cancel")
@deferred("The dataset builder")
async def dataset_builder_cancel():
    """Cancel ongoing batch dataset generation."""
    if process_state["dataset_builder"]["running"]:
        process_state["dataset_builder"]["cancel"] = True
        return {"status": "cancelling"}
    return {"status": "not_running"}

@app.get("/api/dataset_builder/status/{name}")
@deferred("The dataset builder")
async def dataset_builder_status(name: str):
    """Get per-sample generation status for a dataset builder project."""
    state = _load_builder_state(name)
    return {
        "description": state.get("description", ""),
        "global_seed": state.get("global_seed", ""),
        "samples": state.get("samples", []),
        "running": process_state["dataset_builder"]["running"],
        "logs": process_state["dataset_builder"]["logs"],
    }

@app.post("/api/dataset_builder/save")
@deferred("The dataset builder")
async def dataset_builder_save(request: DatasetSaveRequest):
    """Finalize dataset builder project as a training dataset."""
    safe_name = project_store.sanitize_name(request.name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid dataset name")

    work_dir = os.path.join(DATASET_BUILDER_DIR, safe_name)
    if not os.path.exists(work_dir):
        raise HTTPException(status_code=404, detail="Dataset builder project not found")

    state = _load_builder_state(safe_name)
    samples = state.get("samples", [])

    # Collect completed samples
    done_samples = [(i, s) for i, s in enumerate(samples) if s.get("status") == "done"]
    if not done_samples:
        raise HTTPException(status_code=400, detail="No completed samples to save")

    # Check ref_index is valid
    ref_idx = request.ref_index
    ref_sample = next((s for i, s in done_samples if i == ref_idx), None)
    if ref_sample is None:
        # Fall back to first completed sample
        ref_idx = done_samples[0][0]
        ref_sample = done_samples[0][1]

    # Create training dataset directory
    dataset_dir = os.path.join(LORA_DATASETS_DIR, safe_name)
    if os.path.exists(dataset_dir):
        raise HTTPException(status_code=400, detail=f"Dataset '{safe_name}' already exists in training datasets")

    os.makedirs(dataset_dir, exist_ok=True)

    try:
        metadata_lines = []
        for i, sample in done_samples:
            src_filename = f"sample_{i:03d}.wav"
            src_path = os.path.join(work_dir, src_filename)
            if not os.path.exists(src_path):
                continue

            dest_filename = f"sample_{i:03d}.wav"
            shutil.copy2(src_path, os.path.join(dataset_dir, dest_filename))

            metadata_lines.append(json.dumps({
                "audio_filepath": dest_filename,
                "text": sample.get("text", ""),
                "ref_audio": "ref.wav",
            }, ensure_ascii=False))

        # Copy ref sample and save its text for correct clone prompt alignment
        ref_src = os.path.join(work_dir, f"sample_{ref_idx:03d}.wav")
        if os.path.exists(ref_src):
            shutil.copy2(ref_src, os.path.join(dataset_dir, "ref.wav"))
        ref_text = ref_sample.get("text", "")
        with open(os.path.join(dataset_dir, "ref_text.txt"), "w", encoding="utf-8") as f:
            f.write(ref_text)

        # Write metadata
        with open(os.path.join(dataset_dir, "metadata.jsonl"), "w", encoding="utf-8") as f:
            f.write("\n".join(metadata_lines) + "\n")

        sample_count = len(metadata_lines)
        logger.info(f"Dataset saved: '{safe_name}' ({sample_count} samples, ref=sample_{ref_idx:03d})")

        return {
            "status": "saved",
            "dataset_id": safe_name,
            "sample_count": sample_count,
        }
    except Exception as e:
        # Clean up on failure
        if os.path.exists(dataset_dir):
            shutil.rmtree(dataset_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/dataset_builder/{name}")
@deferred("The dataset builder")
async def dataset_builder_delete(name: str):
    """Discard a dataset builder working project."""
    work_dir = os.path.join(DATASET_BUILDER_DIR, name)
    if not os.path.exists(work_dir):
        raise HTTPException(status_code=404, detail="Dataset builder project not found")
    shutil.rmtree(work_dir, ignore_errors=True)
    logger.info(f"Dataset builder project discarded: {name}")
    return {"status": "deleted", "name": name}

# ── Preparer ─────────────────────────────────────────────────────────────────

@app.post("/api/preparer/start")
@deferred("The dataset preparer")
async def preparer_start(
    background_tasks: BackgroundTasks,
    config_json: str = Form(...),
    audio_file: UploadFile = File(...),
):
    """Upload audio and run the preparer to generate a voice training dataset."""
    if not os.path.exists(PREPARER_SCRIPT_PATH):
        raise HTTPException(
            status_code=503,
            detail="Preparer script not installed. Add app/knyholos_preparer.py to enable this feature.",
        )
    if process_state["preparer"]["running"]:
        raise HTTPException(status_code=400, detail="Preparer is already running.")

    try:
        config = PreparerConfig(**json.loads(config_json))
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Invalid config: {e}")

    has_space, free_gb = check_disk_space(DATA_DIR, 2.0)
    if not has_space:
        raise HTTPException(status_code=400, detail=f"Insufficient disk space ({free_gb} GB free, 2 GB required).")

    audio_path = os.path.join(UPLOADS_DIR, config.audio_filename)
    async with aiofiles.open(audio_path, "wb") as f:
        while chunk := await audio_file.read(1024 * 1024):
            await f.write(chunk)

    def _run():
        state = process_state["preparer"]
        state["running"] = True
        state["logs"] = []
        state["cancel"] = False
        state["status"] = "running"
        state["output_file"] = None

        cmd = [sys.executable, "-u", PREPARER_SCRIPT_PATH,
               "--audio", audio_path,
               "--output", os.path.join(PREPARER_OUTPUT_DIR, config.output_filename),
               "--lang", config.lang,
               "--min-confidence", str(config.min_confidence),
               "--min-snr", str(config.min_snr)]

        rc = _stream_subprocess_to_logs(cmd, BASE_DIR, state["logs"].append, lambda: state["cancel"])

        if state.get("cancel"):
            state["status"] = "cancelled"
            state["logs"].append("Preparer cancelled.")
        elif rc == 0:
            state["status"] = "done"
            state["output_file"] = config.output_filename
            state["logs"].append("Preparer completed successfully.")
        else:
            state["status"] = "failed"
            state["logs"].append(f"Preparer failed (exit code {rc}).")

        state["running"] = False

    background_tasks.add_task(_run)
    return {"status": "started"}


@app.post("/api/preparer/cancel")
@deferred("The dataset preparer")
async def preparer_cancel():
    state = process_state["preparer"]
    if not state["running"]:
        raise HTTPException(status_code=400, detail="No preparer is currently running.")
    state["cancel"] = True
    return {"status": "cancel_requested"}


@app.get("/api/preparer/list")
@deferred("The dataset preparer")
async def preparer_list_outputs():
    """List completed dataset ZIP files available for download."""
    files = []
    if not os.path.exists(PREPARER_OUTPUT_DIR):
        return {"files": files}
    for fname in sorted(os.listdir(PREPARER_OUTPUT_DIR)):
        if not fname.endswith(".zip"):
            continue
        fpath = os.path.join(PREPARER_OUTPUT_DIR, fname)
        files.append({
            "filename": fname,
            "size_mb": round(os.path.getsize(fpath) / (1024 * 1024), 1),
            "modified": os.path.getmtime(fpath),
        })
    return {"files": files}


@app.get("/api/preparer/download/{filename:path}")
@deferred("The dataset preparer")
async def preparer_download(filename: str):
    """Download a generated dataset ZIP."""
    root = os.path.realpath(PREPARER_OUTPUT_DIR)
    file_path = os.path.realpath(os.path.join(PREPARER_OUTPUT_DIR, filename))
    if not file_path.startswith(root + os.sep) and file_path != root:
        raise HTTPException(status_code=400, detail="Invalid filename.")
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="File not found.")
    return FileResponse(file_path, media_type="application/zip", filename=os.path.basename(file_path))


@app.post("/api/preparer/batch/start")
@deferred("The dataset preparer")
async def preparer_batch_start(request: BatchPreparerRequest, background_tasks: BackgroundTasks):
    """Process multiple audio files sequentially through the preparer script."""
    if not os.path.exists(PREPARER_SCRIPT_PATH):
        raise HTTPException(
            status_code=503,
            detail="Preparer script not installed. Add app/knyholos_preparer.py to enable this feature.",
        )
    if process_state["batch_preparer"]["running"]:
        raise HTTPException(status_code=400, detail="Batch preparer is already running.")

    has_space, free_gb = check_disk_space(DATA_DIR, 5.0)
    if not has_space:
        raise HTTPException(status_code=400, detail=f"Insufficient disk space ({free_gb} GB free, 5 GB recommended).")

    def _run():
        state = process_state["batch_preparer"]
        state["running"] = True
        state["cancel"] = False
        state["logs"] = [f"Starting batch of {len(request.tasks)} tasks..."]
        state["tasks"] = [{"audio": t.audio_filename, "status": "pending"} for t in request.tasks]
        state["current_task_idx"] = -1

        for i, task in enumerate(request.tasks):
            if state["cancel"]:
                state["logs"].append("Batch cancelled.")
                break

            state["current_task_idx"] = i
            state["tasks"][i]["status"] = "running"

            audio_path = os.path.join(UPLOADS_DIR, task.audio_filename)
            if not os.path.exists(audio_path):
                state["logs"].append(f"[{i+1}/{len(request.tasks)}] Skipping — audio not found: {task.audio_filename}")
                state["tasks"][i]["status"] = "failed"
                continue

            state["logs"].append(f"--- [{i+1}/{len(request.tasks)}] {task.audio_filename} ---")

            cmd = [sys.executable, "-u", PREPARER_SCRIPT_PATH,
                   "--audio", audio_path,
                   "--output", os.path.join(PREPARER_OUTPUT_DIR, task.output_filename),
                   "--lang", request.lang,
                   "--min-confidence", str(request.min_confidence),
                   "--min-snr", str(request.min_snr)]

            rc = _stream_subprocess_to_logs(cmd, BASE_DIR, state["logs"].append, lambda: state["cancel"],
                                            log_prefix=f"[{i+1}] ")

            if state.get("cancel"):
                state["tasks"][i]["status"] = "cancelled"
                break
            elif rc == 0:
                state["tasks"][i]["status"] = "done"
                state["logs"].append(f"[{i+1}] Done: {task.audio_filename}")
            else:
                state["tasks"][i]["status"] = "failed"
                state["logs"].append(f"[{i+1}] Failed (exit {rc}): {task.audio_filename}")

        state["running"] = False
        state["logs"].append("Batch processing finished.")

    background_tasks.add_task(_run)
    return {"status": "started", "task_count": len(request.tasks)}


@app.post("/api/preparer/batch/cancel")
@deferred("The dataset preparer")
async def preparer_batch_cancel():
    process_state["batch_preparer"]["cancel"] = True
    return {"status": "cancel_requested"}


if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("KNYHOLOS_HOST", "127.0.0.1")
    port = int(os.environ.get("KNYHOLOS_PORT", "4200"))
    _put_right_at_startup()
    uvicorn.run(app, host=host, port=port, access_log=False)
