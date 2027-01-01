"""Whether the features that a run needs work on this PC, up to real audio: the checks of GET /api/readiness.

Only the features that are asked for are looked at. Everything here can take long, so nothing of it belongs on the event loop.
"""
import http.client
import importlib
import json
import re
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

import devices
import ref_check
import routing
from utils import http_opener, safe_http_url, safe_url_error, validate_http_url

# The engines of routing.Route, the LLM, the clip checks and the encoders of the finished files. stage_plan names those of
# each stage of the local notebook.
FEATURES = ("llm", "qwen_design", "drama3", "qwen_base", "qwen_custom", "tinyasr", "export")
ENCODERS = ("libmp3lame", "aac")        # of an MP3 and of an M4B
REPLY_SECONDS = 5       # for a server to say that it is there
# How long a test clip may take; a model in this process may have to be downloaded first.
CLIP_SECONDS = {"server": 300, "local": 3600}

_IMPORTS = {"llm": ("openai",), "local": ("torch", "qwen_tts", "soundfile"), "tinyasr": ("wasmtime", "soxr")}

_clip_lock = threading.Lock()
_clip = None    # (engine, thread, result) of the last test clip, which goes on also after nobody waits for it any more


def checks(project_manager, features, installed_only=False) -> list[dict]:
    """[{"name", "ok", "detail"}] for these of FEATURES. `installed_only`: only what can be told while no server runs and
    without loading a model. Raises ConfigError for settings that cannot be used."""
    _, config = project_manager.engine_and_settings()
    found = []

    def check(name, problem, detail):
        """Add a check; False when there is a problem."""
        found.append({"name": name, "ok": problem is None, "detail": problem or detail})
        return problem is None

    for feature in features:
        if feature == "export":
            check("export: ffmpeg", _ffmpeg_problem(), f"It has the encoders {' and '.join(ENCODERS)}.")
        elif feature == "tinyasr":
            _check_imports(check, feature, _IMPORTS["tinyasr"])
        elif feature == "llm":
            llm = config["llm"]
            if not _check_imports(check, feature, _IMPORTS["llm"]):
                continue
            if installed_only:
                _not_asked(check, feature)
            else:
                _check_server(check, feature, llm["base_url"], llm["model_name"], llm["api_key"])
        else:
            _check_engine(check, project_manager, config, feature, installed_only)
    return found


def _check_engine(check, project_manager, config, engine, installed_only):
    """An engine of routing.Route: what it needs, then a clip that it makes."""
    route = {"qwen_design": routing.design_route, "qwen_custom": routing.custom_route}.get(engine, routing.clone_route)(config)
    if route.engine != engine:
        check(f"{engine}: settings", f"Clone Voice Engine in 1. Setup is {config['tts']['clone_engine']}, so nothing is "
                                     f"rendered by {engine}.", None)
        return
    local = route.provider == "local"
    if local:
        if not _check_imports(check, engine, _IMPORTS["local"]) or not _check_device(check, engine, config["tts"]["device"]):
            return
    if installed_only:
        if not local:
            _not_asked(check, engine)
        return
    if not local and not _check_server(check, engine, route.provider.partition(":")[2], route.model_id):
        return
    # CLAUDE CODE: The clip would wait for the engine, or keep a render waiting for it.
    if busy := project_manager.jobs.active("render", "line", "persona"):
        check(f"{engine}: test clip", None, f"Not tried, since {busy.running_text}.")
        return
    problem, seconds = _test_clip(project_manager, engine, CLIP_SECONDS["local" if local else "server"])
    check(f"{engine}: test clip", problem, f"It made {seconds:.1f} s of audio.")


def _not_asked(check, feature):
    check(f"{feature}: server", None, "Not asked: it is checked when its stage starts.")


def _check_imports(check, feature, modules):
    # CLAUDE CODE: An import during a model load can fail (devices.loading_a_model), which would read as a broken install.
    with devices.loading_a_model:
        for module in modules:
            try:
                importlib.import_module(module)
            except Exception as e:      # a DLL that is missing is no ImportError
                return check(f"{feature}: imports",
                             f"{module} cannot be imported: {e}. Install the packages of Knyholos again.", None)
    return check(f"{feature}: imports", None, f"{', '.join(modules)}")


def _check_device(check, feature, setting):
    try:
        device = devices.resolve(setting)
    except devices.DeviceError as e:
        return check(f"{feature}: device", str(e), None)
    return check(f"{feature}: device", None, f"{device.torch_name} ({device.name})")


def _safe_url(url: str) -> str:
    """`url` without userinfo, query or fragment, preserving scheme, host (with IPv6 brackets), port and path."""
    return safe_http_url(url)


def _check_server(check, feature, url, model, api_key=None):
    """The server at `url`, whose list of models must name `model`. The address of an LLM, the only one with a key, ends
    with the /v1 of its API."""
    try:
        clean_url = validate_http_url(url)
    except ValueError as e:
        return check(f"{feature}: server", f"The server address is invalid: {e}.", None)
    raw_parts = urlsplit(clean_url)
    safe_url = _safe_url(clean_url).rstrip("/")
    safe_parts = urlsplit(safe_url)
    root_path = safe_parts.path.removesuffix("/v1") if feature == "llm" else safe_parts.path
    health_url = urlunsplit((safe_parts.scheme, safe_parts.netloc, f"{root_path}/health", "", ""))
    models_path = f"{safe_parts.path}/models" if feature == "llm" else f"{safe_parts.path}/v1/models"
    models_url = urlunsplit((safe_parts.scheme, safe_parts.netloc, models_path, raw_parts.query, ""))
    safe_models = _safe_url(models_url)
    opener = http_opener()

    def ask(address, *, send_auth=False):
        headers = {"User-Agent": "Knyholos"}
        if send_auth and api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(address, headers=headers)
        with opener.open(request, timeout=REPLY_SECONDS) as response:
            return response.read()

    problem = None
    try:
        try:
            ask(health_url, send_auth=False)
        except urllib.error.HTTPError as e:
            # CLAUDE CODE: Only llama-server and audio.cpp have /health, with 503 while they load their model.
            if feature != "llm" or e.code == 503:
                raise
        # Gemini writes "models/" before each name.
        offered = [str(entry["id"]).removeprefix("models/") for entry in json.loads(ask(models_url, send_auth=True))["data"]]
        if model.removeprefix("models/") not in offered:
            problem = f"The server at {safe_url} offers {', '.join(offered[:10]) or 'no model'}, and the settings name {model}."
    except urllib.error.HTTPError as e:
        problem = f"The server at {safe_url} is not ready (HTTP {e.code} for {_safe_url(e.url)})."
    except OSError as e:
        problem = f"No server answers at {safe_url} ({safe_url_error(e, clean_url)}): start it."
    except http.client.HTTPException:
        problem = f"What answers at {safe_url} speaks no HTTP: another program has that port."
    except (ValueError, KeyError, TypeError):
        problem = f"What answers at {safe_models} is no server of models."
    return check(f"{feature}: server", problem, f"{model} at {safe_url}")


def _ffmpeg_problem():
    """Why the ffmpeg that the exports run (project._run_ffmpeg) cannot make the finished files, None when it can."""
    try:
        reply = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
    except FileNotFoundError:
        return "ffmpeg was not found on PATH."
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"ffmpeg does not run: {e}"
    if reply.returncode:
        return f"ffmpeg does not run (exit code {reply.returncode}): {reply.stderr.strip()[-300:]}"
    there = set(re.findall(r"^ [VAS][A-Z.]{5} (\S+)", reply.stdout, re.MULTILINE))
    missing = [name for name in ENCODERS if name not in there]
    return f"This ffmpeg has no encoder {' and no '.join(missing)}: install a complete build." if missing else None


def _test_clip(project_manager, engine, limit):
    """(why the engine makes no usable clip or None, the seconds of the clip)."""
    global _clip

    def work(result):
        try:
            # A folder of its own, outside of the project.
            with tempfile.TemporaryDirectory(prefix="knyholos-ready-", ignore_cleanup_errors=True) as folder:
                path = f"{folder}/clip.wav"
                project_manager.test_clip(engine, path)
                result["seconds"] = ref_check.audible_seconds(path)
        except Exception as e:
            result["problem"] = f"The test clip failed: {e}"

    with _clip_lock:
        if not (_clip and _clip[1].is_alive()):
            result = {}
            _clip = engine, threading.Thread(target=work, args=(result,), daemon=True), result
            _clip[1].start()
        elif _clip[0] != engine:
            return "The test clip of an earlier check is still being made: ask again.", 0
        _, thread, result = _clip
    thread.join(limit)
    if thread.is_alive():
        return f"The test clip was not ready after {limit} seconds. Look at the log of the engine.", 0
    return result.get("problem"), result.get("seconds", 0)
