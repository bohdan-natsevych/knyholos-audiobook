"""On PYTHONPATH, it gives the app and its stage processes the Whisper of harness.Fakes in place of ref_check.transcribe."""
import importlib.util
import json
import os
import sys
import urllib.request


def transcribe(wav_path, language=None, last_seconds=None, digits=False, decoding="default"):
    import soundfile as sf
    body = json.dumps({"frames": sf.info(wav_path).frames, "language": language, "last_seconds": last_seconds,
                       "digits": digits}).encode()
    with urllib.request.urlopen(urllib.request.Request(os.environ["FAKE_WHISPER_URL"], data=body), timeout=120) as reply:
        return json.loads(reply.read())["text"]


class _Finder:
    def find_spec(self, name, path=None, target=None):
        if name != "ref_check":
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        load = spec.loader.exec_module

        def exec_module(module):
            load(module)
            module.transcribe = transcribe
        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, _Finder())
