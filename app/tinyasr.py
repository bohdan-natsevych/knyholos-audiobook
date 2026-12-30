"""Speech recognition with TinyASR (https://github.com/dkaraush/tinyasr) on the CPU, in this process.

It runs as a WebAssembly module (tinyasr_wasm/, built by its build.py), so one file serves every system that Alexandria
runs on. Its model, 33 MB for English, Russian and Ukrainian, comes from Hugging Face when it is used first.
"""
import gzip
import os
import threading

MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tinyasr_wasm", "tinyasr.wasm")
MODEL_REPO = "TelegramMessenger/TinyASR"
MODEL_FILE = "models/en-ru-uk.tzf.gz"
MODEL_REVISION = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
SAMPLE_RATE = 16000
BEAM = 4    # transcripts that the search keeps in view, TinyASR's default

_recognizer = None
_lock = threading.Lock()


class Recognizer:
    """The WebAssembly module with `model` (the bytes of a .tzf file) in it. For one thread at a time."""

    def __init__(self, model):
        import wasmtime

        engine = wasmtime.Engine()
        self._store = wasmtime.Store(engine)
        self._exports = wasmtime.Instance(self._store, wasmtime.Module.from_file(engine, MODULE), []).exports(self._store)
        if problem := self._ask("load", model, len(model)):
            raise RuntimeError(f"The speech recognition model cannot be used: {problem}")

    def _call(self, function, *args):
        return self._exports[function](self._store, *args)

    def _ask(self, function, data, *args):
        """The text that `function` of the module gives for the bytes `data` and `args`."""
        memory = self._exports["memory"]
        at = self._call("reserve", len(data))
        memory.write(self._store, data, at)
        length = self._call(function, at, *args)
        self._call("release", at, len(data))
        text = self._call("text")
        return bytes(memory.read(self._store, text, text + length)).decode("utf-8")

    def hear(self, audio, language):
        number = self._call("language", int.from_bytes(language.encode("ascii"), "little"))
        if number < 0:
            raise ValueError(f"The speech recognition model does not know the language {language!r}.")
        return self._ask("hear", audio.astype("<f4").tobytes(), len(audio), number, BEAM)


def is_loaded():
    """Whether this process has loaded the model."""
    return _recognizer is not None


def hear(audio, language):
    """What is said in `audio` (one channel of float samples at SAMPLE_RATE, at most about 30 s), in `language` (a value
    of config_store.LANGUAGE_CODES)."""
    global _recognizer
    with _lock:
        if _recognizer is None:
            from huggingface_hub import hf_hub_download

            print("Loading speech recognition (TinyASR, on the CPU) to check clips...")
            with gzip.open(hf_hub_download(MODEL_REPO, MODEL_FILE, revision=MODEL_REVISION)) as f:
                _recognizer = Recognizer(f.read())
        try:
            return _recognizer.hear(audio, language)
        except Exception:
            _recognizer = None      # a call that broke off leaves the module's memory half changed
            raise
