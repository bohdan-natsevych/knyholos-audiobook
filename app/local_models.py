"""The model servers of this PC (llama-server and audio.cpp): their programs, model files, commands and constants, and
starting, finding and stopping them. The app and the local notebook use it with the same records in the run folder, so
each sees the servers of the other.

Only the standard library and server_process: the notebook's kernel, another Python than the app's, imports it. Starting
and finding processes is for Windows.
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import server_process

# The LLM: a GGUF on Hugging Face. The server gets the first file and loads the other, Qwen4's n-gram table, beside it.
LLM_NAME = "qwen4-35b-a3b"
LLM_REPO = "unsloth/Qwen4-35B-A3B-GGUF"
LLM_REPO_FOLDER = "UD-Q4_K_M/"
LLM_FILES = ["Qwen4-35B-A3B-UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
             "Qwen4-35B-A3B-UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf"]
# The n-gram table stays in RAM, and the model's own MTP layer drafts 2 tokens at a time.
LLM_ARGS = ["-ngl", "99", "-ot", "per_layer_token_embd=CPU", "--spec-type", "draft-mtp", "--spec-draft-n-max", "2"]
LLAMA_CPP_BUILD = "b13559"  # llama.cpp release used for llama-server (Windows CUDA 12.4 build)
AUDIOCPP_VERSION = "v0.9.8"  # audio.cpp release that runs Drama 3 and voice design (Windows CUDA 13.3 build)
DRAMA3_REPO = "Jmica/Drama-3-GGUF"
DRAMA3_FILE = "drama-3-backbone-8bit-experts-Q4_K_S.gguf"
# text_chunk_size of the Drama 3 server: the most characters per generation pass (audio.cpp default
# 128, counting the [direction] in front of the line). At 128 a long sentence is cut mid-sentence and
# Drama 3 drops, garbles or repeats the piece after the cut; 300 keeps sentences whole (Fish Audio's own
# splitter uses ~300 bytes). Measured 2026-12-06 on the RTX 3060: same peak GPU memory as 128.
# The notebook gives the app the same number. The app builds the lines to fit one pass and renders a
# longer one in segments that do, so the server never cuts a text itself.
DRAMA3_TEXT_CHUNK_SIZE = 300
DESIGN_REPO = "audio-cpp/audio.cpp-gguf"            # Qwen3-TTS VoiceDesign converted for audio.cpp
DESIGN_FOLDER = "Qwen3-TTS-12Hz-1.7B-VoiceDesign-GGUF"
DESIGN_FILE = "qwen3-tts-12hz-1.7b-voicedesign-bf16.gguf"   # bf16 = the precision of the original weights
OLD_LOGS_KEPT = 2   # logs of earlier starts kept per server: <name>.1.log (the previous start) to <name>.2.log
LOAD_SECONDS = 900  # a server that has not loaded its model by then is stopped
# Of the servers "llm" (llama-server), "tts" (Drama 3), "design" (voice design) and of "app" (Knyholos itself).
PORTS = {"llm": 8080, "app": 4200, "tts": 8035, "design": 8036}
IMAGES = {"llm": "llama-server.exe", "app": "python.exe", "tts": "audiocpp_server.exe", "design": "audiocpp_server.exe"}
MODEL_IDS = {"llm": LLM_NAME, "tts": "drama-3", "design": "qwen3-tts-voicedesign"}
_LABELS = {"llm": "The text model", "tts": "The speech model", "design": "The voice model"}
_LOGS = {"app": "knyholos_server.log", "llm": "llama_server.log", "tts": "drama3_server.log",
         "design": "voice_design_server.log"}
_CONFIGS = {"tts": "drama3_server.json", "design": "voice_design_server.json"}


class ServerError(RuntimeError):
    """A server did not start; the text is for the user."""


def gpu_memory() -> tuple[str, float, float] | None:
    """(name, used GB, total GB) of the first NVIDIA GPU, or None."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True,
        ).stdout.strip().splitlines()[0]
        name, used, total = [x.strip() for x in out.split(",")]
        return name, int(used) / 1024, int(total) / 1024
    except Exception:
        return None


def gpu_programs() -> list[str]:
    """The programs that use the GPU, without those of Windows itself, as nvidia-smi names them. On most Windows PCs it
    does not say how much memory each has."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=process_name", "--format=csv,noheader"],
                             capture_output=True, text=True, errors="replace", check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    windows = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
    return sorted({os.path.basename(path.strip()) for path in out.splitlines()
                   if path.strip() and not os.path.normcase(path.strip()).startswith(windows)})


def port_open(port: int) -> bool:
    """Whether anything listens on the port of this PC."""
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def healthy(port: int) -> bool:
    """True when the LLM or audio.cpp server on the port has loaded its model."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


# Starts the server described on stdin, prints which process it is and exits (see LocalServers.start_process).
_LAUNCHER = """\
import json, subprocess, sys
cmd, cwd, log_path, modules = json.loads(sys.stdin.read())
sys.path.append(modules)
import server_process
with open(log_path, "ab") as log:
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
print(json.dumps(server_process.identity(proc.pid)))
"""

_APP_SCRIPT = re.compile(r'(?:^|[\s"\\/])app\.py(?:["\s]|$)', re.IGNORECASE)


def _rotate_log(log_path):
    """Move log_path to <name>.1.log and each older log one number up; the oldest is deleted."""
    log_path = Path(log_path)
    old = [log_path.with_name(f"{log_path.stem}.{n}{log_path.suffix}") for n in range(1, OLD_LOGS_KEPT + 1)]
    for newer, older in reversed(list(zip([log_path] + old[:-1], old))):
        if newer.exists():
            os.replace(newer, older)


def _last_words(log_path) -> str:
    """The last line with text that the server wrote after the first line of its log, which names its command."""
    try:
        with open(log_path, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - 65536))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return "it wrote no log"
    return next((line.strip() for line in reversed(lines) if line.strip() and not line.startswith("===== ")),
                "it wrote nothing")


def _inside(path, folder):
    """True when path is inside folder."""
    path, folder = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:   # different drives
        return False


def _command_lines(pids):
    """{pid: its command line}; None where Windows hides it. Takes about a second."""
    script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter "
              f"'{' OR '.join(f'ProcessId={pid}' for pid in pids)}' | Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    found = json.loads(out) if out else []
    return {process["ProcessId"]: process["CommandLine"] for process in (found if isinstance(found, list) else [found])}


class LocalServers:
    """The servers whose programs and model files are under `models_dir`, and whose records (<name>.pid), logs and
    settings files are in `run_dir`, which is made. `venv_dir` is the app's Python environment (others)."""

    # Layers of the LLM whose experts stay in RAM. Fewer need more VRAM, and a card that is too full is slow: beside an
    # open desktop 26 has half the speed of 30 on 12 GB. If the LLM fails to load, raise it by 4.
    n_cpu_moe = 30
    llm_context = 49152     # LLM context window in tokens; fits the whole-book character guide
    # Drama 3: experts of N of its 40 layers stay in RAM. 32 was fastest on a 12 GB GPU: 1.64 s per second of audio
    # (34: 1.69 s; 30: 1.81 s and one crash out of GPU memory). If the server fails with out of memory, raise it by 4.
    drama3_cpu_expert_layers = 32
    threads = max(1, (os.cpu_count() or 2) // 2)    # physical cores (6 on a Ryzen 5 5600G)

    def __init__(self, models_dir, run_dir, venv_dir):
        self.models_dir, self.run_dir, self.venv_dir = Path(models_dir), Path(run_dir), Path(venv_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def program(self, name) -> Path | None:
        """The program of the server "llm", "tts" or "design", None when it is not there."""
        folder, file = (("llama.cpp", LLAMA_CPP_BUILD), "llama-server.exe") if name == "llm" \
            else (("audio.cpp", AUDIOCPP_VERSION), "audiocpp_server.exe")
        folder = self.models_dir.joinpath(*folder)
        hits = sorted(folder.rglob(file)) if folder.exists() else []
        return hits[0] if hits else None

    def files(self, name) -> list[Path]:
        """The model files that must be there."""
        if name == "llm":
            return [self.models_dir / "gguf" / file for file in LLM_FILES]
        if name == "tts":
            return [self.models_dir / "Drama-3-GGUF" / DRAMA3_FILE]
        return [self.models_dir / DESIGN_FOLDER / DESIGN_FILE]

    def missing(self, name) -> str | None:
        """"its program" or "its model file" when the server cannot start for the lack of it, else None."""
        if self.program(name) is None:
            return "its program"
        return None if all(path.exists() for path in self.files(name)) else "its model file"

    def log_path(self, name) -> Path:
        return self.run_dir / _LOGS[name]

    def config_path(self, name) -> Path | None:
        """The settings file of an audio.cpp server."""
        return self.run_dir / _CONFIGS[name] if name in _CONFIGS else None

    def command(self, name, *, port=None, model_id=None, slots=2) -> tuple[list[str], str | None]:
        """(the command that starts the server, the text of its settings file: None for the LLM). `model_id` is the name
        under which it serves its model, `slots` how many requests the LLM serves at once; they share its context."""
        port, model_id = port or PORTS[name], model_id or MODEL_IDS[name]
        program = str(self.program(name))
        if name == "llm":
            return [program, "-m", str(self.files(name)[0]), "-a", model_id,
                    "--host", "127.0.0.1", "--port", str(port),
                    "-c", str(self.llm_context), "-np", str(slots), "--kv-unified", "-t", str(self.threads),
                    "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
                    "--chat-template-kwargs", '{"enable_thinking": false}',
                    *LLM_ARGS, "--n-cpu-moe", str(self.n_cpu_moe)], None
        path = self.files(name)[0].as_posix()
        if name == "tts":
            # Sampling stays at the server's defaults (the settings Drama 3 was tested with).
            model = {"id": model_id, "family": "fish_drama3", "path": path,
                     # Offline mode: the reference prefix (clip + text) is prefilled once and reused while lines of the
                     # same voice follow, as a render of many lines sends them; the codec decodes 32-frame windows while
                     # generation goes on. Measured on 40 lines grouped by voice: 11% less render time than streaming.
                     # Reusing the prefill changes the sampled audio for a given seed.
                     "task": "tts", "mode": "offline",
                     "session_options": {"moe_cpu_expert_layers": self.drama3_cpu_expert_layers,
                                         "fish_drama3.context_length": 3072,
                                         "fish_drama3.reuse_reference_prefill": True,
                                         "fish_drama3.codec_window_frames": 32,
                                         "fish_drama3.codec_overlap": True},
                     "default_request_options": {"max_tokens": 1024, "text_chunk_size": DRAMA3_TEXT_CHUNK_SIZE}}
        else:
            model = {"id": model_id, "family": "qwen3_tts", "path": path, "task": "vdes", "mode": "offline",
                     # The most precise settings: f32 maths and f32 cache over the bf16 weights (also the server's
                     # defaults). Model settings need the family prefix ("qwen3_tts."); the server silently ignores them
                     # without it.
                     "session_options": {"qwen3_tts.activation_type": "f32", "qwen3_tts.kv_cache_type": "f32"}}
        config = json.dumps({
            "host": "127.0.0.1", "port": port, "backend": "cuda", "threads": self.threads,
            "lazy_load": False, "max_loaded_models": 1, "ui": False,
            "busy_timeout_ms": 1800000,   # Knyholos sends one request at a time; a long one may take minutes
            "models": [model],
        }, indent=2)
        return [program, "--config", str(self.config_path(name))], config

    def record(self, name) -> dict | None:
        """What start_process noted of the server `name` ("llm", "app", "tts" or "design"): its process as
        server_process.identity gives it, and its port. None without a usable note."""
        try:
            record = json.loads((self.run_dir / f"{name}.pid").read_text(encoding="utf-8"))
            return record if {"pid", "path", "created", "port"} <= record.keys() else None
        except (OSError, ValueError, AttributeError):
            return None

    def running(self, name) -> int | None:
        """PID of the server `name` that start_process started, or None."""
        record = self.record(name)
        return record["pid"] if record and server_process.runs(record) else None

    def start_process(self, name, cmd, cwd, env, log_path, port) -> None:
        """Start a server in the background and note which process it is (record). Its output goes to log_path: an
        unread pipe would fill up during long runs and freeze the server. Each start writes a new log, whose first line
        names the command, and keeps the last OLD_LOGS_KEPT, because the Drama 3 server logs every CUDA graph it reuses
        (2 GB over one book's render).
        A short-lived launcher starts it, so the server is not a child of this process: VS Code ends a kernel of the
        notebook with taskkill /T, which also ends the kernel's children, so closing the notebook or restarting the
        kernel would stop the servers and the task using them."""
        _rotate_log(log_path)
        with open(log_path, "w", encoding="utf-8") as log:
            log.write(f"===== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(str(c) for c in cmd)}\n")
        launched = subprocess.run(
            [sys.executable, "-c", _LAUNCHER], env=env, capture_output=True, text=True, errors="replace",
            input=json.dumps([[str(c) for c in cmd], str(cwd), str(log_path), str(Path(server_process.__file__).parent)]),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if launched.returncode != 0:
            raise ServerError(f"Could not start {cmd[0]}:\n{launched.stderr.strip()}")
        process = json.loads(launched.stdout)
        if process:     # else it has ended already: whoever waits for it shows its log
            (self.run_dir / f"{name}.pid").write_text(json.dumps({**process, "port": port}), encoding="utf-8")

    def stop(self, name) -> bool:
        """Stop the server that start_process started, with what it started itself. True if it ran. A note of a process
        that does not run any more is removed, whatever has its PID now: nothing is stopped then."""
        record = self.record(name)
        stopped = record is not None and server_process.stop(record)
        (self.run_dir / f"{name}.pid").unlink(missing_ok=True)
        return stopped

    def others(self) -> list[dict]:
        """The servers of this setup that run and that no record names (started by hand, from another folder, by another
        tool): [{"name": as in PORTS, or None for an audio.cpp server of neither kind, "port", **server_process.identity}].
        Knyholos is the Python of `venv_dir` running app.py, the others are the programs under `models_dir`."""
        everything = server_process.processes()
        own = [record["pid"] for name in IMAGES if (record := self.record(name)) and server_process.runs(record)]
        found = {pid: process for pid, _, image in everything
                 if image.lower() in IMAGES.values() and pid not in own and (process := server_process.identity(pid))
                 and _inside(process["path"], self.venv_dir if image.lower() == "python.exe" else self.models_dir)}
        if not found:
            return []
        commands, listeners = _command_lines(found), server_process.listeners()
        parents = {pid: parent for pid, parent, _ in everything}
        servers = []
        for pid, process in found.items():
            image, command = os.path.basename(process["path"]).lower(), commands.get(pid) or ""
            if image == "python.exe":
                if not _APP_SCRIPT.search(command):
                    continue
                name = "app"
            elif image == "llama-server.exe":
                name = "llm"
            else:
                name = next((name for name in _CONFIGS if _CONFIGS[name] in command), None)
            # The python.exe of a venv only starts the one that listens.
            port = next((port for port, listener in listeners.items() if pid in (listener, parents.get(listener))), None)
            servers.append({"name": name, "port": port, **process})
        return servers

    def started_with(self, name, cmd, config) -> bool:
        """Whether the last start of the server was with this command and, for an audio.cpp server, these settings."""
        try:
            with open(self.log_path(name), encoding="utf-8", errors="replace") as f:
                started = f.readline().rstrip("\n").split(" ", 3)[-1]
            return started == " ".join(str(c) for c in cmd) and (
                config is None or self.config_path(name).read_text(encoding="utf-8") == config)
        except OSError:
            return False

    def start(self, name, cmd, config, port, cancelled=lambda: False) -> bool:
        """Start the server with what command() gave and wait_until_loaded."""
        if config is not None:
            self.config_path(name).write_text(config, encoding="utf-8")
        self.start_process(name, cmd, Path(cmd[0]).parent, os.environ.copy(), self.log_path(name), port)
        return self.wait_until_loaded(name, port, cancelled)

    def wait_until_loaded(self, name, port, cancelled=lambda: False) -> bool:
        """Wait until the server that start_process started has loaded its model. False, and it is stopped, when
        `cancelled()` becomes true meanwhile. Raises ServerError when it does not get there."""
        log_path = self.log_path(name)
        deadline = time.monotonic() + LOAD_SECONDS
        while True:
            if cancelled():
                self.stop(name)
                return False
            if self.running(name) is None:
                raise ServerError(f"{_LABELS[name]} stopped while loading: {_last_words(log_path)}. Its log: {log_path}")
            if healthy(port):
                return True
            if time.monotonic() > deadline:
                self.stop(name)
                raise ServerError(f"{_LABELS[name]} did not become ready in 15 minutes. Its log: {log_path}")
            time.sleep(1)
