"""On PYTHONPATH, it gives the app and its stage processes the Whisper of harness.Fakes in place of ref_check.transcribe,
and lets a case hold an export: while the file <data root>.gate exists, the encode by ffmpeg waits, and says so by the
file <data root>.gate-arrived."""
import importlib.util
import json
import os
import sys
import time
import urllib.request


def transcribe(wav_path, language=None, last_seconds=None, digits=False, decoding="default"):
    import soundfile as sf
    body = json.dumps({"frames": sf.info(wav_path).frames, "language": language, "last_seconds": last_seconds,
                       "digits": digits}).encode()
    with urllib.request.urlopen(urllib.request.Request(os.environ["FAKE_WHISPER_URL"], data=body), timeout=120) as reply:
        return json.loads(reply.read())["text"]


def _gated(run):
    def run_ffmpeg(*args, **kwargs):
        gate = os.path.abspath(os.environ["ALEXANDRIA_DATA_DIR"]) + ".gate"
        if os.path.exists(gate):
            open(f"{gate}-arrived", "w").close()
            deadline = time.time() + 120
            while os.path.exists(gate) and time.time() < deadline:
                time.sleep(0.02)
        return run(*args, **kwargs)
    return run_ffmpeg


# {module: what is done to it once it is loaded}
_PATCHES = {"ref_check": lambda module: setattr(module, "transcribe", transcribe),
            "project": lambda module: setattr(module, "_run_ffmpeg", _gated(module._run_ffmpeg))}


class _Finder:
    def find_spec(self, name, path=None, target=None):
        if not (patch := _PATCHES.pop(name, None)):
            return None
        spec = importlib.util.find_spec(name)
        load = spec.loader.exec_module

        def exec_module(module):
            load(module)
            patch(module)
        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, _Finder())
