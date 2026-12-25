"""Client for Fish Audio Drama 3 served by the audio.cpp server (Alexandria clone voices).

The server owns sampling, text chunking and context settings (the notebook writes
its config); this client only sends the line, the reference clip and the seed.
"""

import functools
import os
import re
import threading

import audiocpp_http

REQUEST_TIMEOUT_SECONDS = 1800

# CLAUDE CODE: The server runs one request per model at a time and answers a
# waiting request with HTTP 503 after its busy timeout, so every client in the
# process (parallel render workers, Editor auditions) queues here instead.
_REQUEST_LOCK = threading.Lock()

# The references that a server has read: {(url, model): {(path, size, mtime), ...}}. A server that stops
# answering may be another one when it answers again.
_read_references = {}
_PROBE_TEXT = "OK."


class Drama3Error(RuntimeError):
    pass


class Drama3NoAnswer(Drama3Error):
    """The server did not deal with the request: it is not reachable, too slow or busy, or has an error of its own."""


@functools.lru_cache(maxsize=4096)      # a book has few, and the signature of every line needs them
def _direction_part(text):
    part = re.sub(r"\s+", " ", (text or "").replace("[", " ").replace("]", " ")).strip()
    part = part.rstrip(". ")
    return part[:1].lower() + part[1:]


def compose_input(text, instruct="", character_style=""):
    """Drama 3 performs a leading "[direction]" as a director's note for the line."""
    # CLAUDE CODE: Brackets in the book text (footnote marks, editorial notes) would
    # read as directions too; in parentheses Drama 3 reads them as text.
    text = (text or "").replace("[", "(").replace("]", ")")
    parts = [p for p in (_direction_part(instruct), _direction_part(character_style)) if p]
    if not parts:
        return text
    return f"[{'; '.join(parts)}] {text}"


class Drama3Client:
    def __init__(self, url, model, timeout=REQUEST_TIMEOUT_SECONDS):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def synthesize(self, tts_input, ref_audio_path, ref_text, seed, output_path):
        """Render tts_input in the voice of ref_audio_path and write the WAV to output_path (None: throw it away)."""
        body = {"model": self.model, "input": tts_input, "voice_ref": ref_audio_path,
                "reference_text": ref_text, "seed": seed}
        try:
            audiocpp_http.post_speech(self.url, body, self.timeout, _REQUEST_LOCK, Drama3Error,
                                      "Drama 3", "Step 11", output_path, Drama3NoAnswer)
        except Drama3NoAnswer:
            _read_references.pop((self.url, self.model), None)
            raise

    def probe_reference(self, path, text):
        """Raise Drama3Error when the server cannot read the reference clip `path` with its transcript, and
        Drama3NoAnswer when it does not say. It costs one short request for each clip and server session, with a
        seed of its own, whose audio is thrown away."""
        stat = os.stat(path)
        clip = (path, stat.st_size, stat.st_mtime_ns)
        if clip in _read_references.get((self.url, self.model), ()):
            return
        self.synthesize(_PROBE_TEXT, path, text, 0, None)
        _read_references.setdefault((self.url, self.model), set()).add(clip)
