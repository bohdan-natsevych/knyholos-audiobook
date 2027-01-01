"""Client for Qwen3-TTS VoiceDesign served by the audio.cpp server (persona reference clips,
Designer previews).

The server owns the model and its precision settings (the notebook writes its config);
this client sends the description, the text, the language and the seed.
"""

import threading
import urllib.error
from urllib.parse import urlsplit, urlunsplit

import audiocpp_http
from utils import http_opener, safe_http_url, validate_http_url

REQUEST_TIMEOUT_SECONDS = 1800

# CLAUDE CODE: The server runs one request per model at a time and answers a
# waiting request with HTTP 503 after its busy timeout, so requests from this
# process (Designer previews, dataset samples) queue here instead.
_REQUEST_LOCK = threading.Lock()


class DesignError(RuntimeError):
    pass


class DesignClient:
    def __init__(self, url, model, timeout=REQUEST_TIMEOUT_SECONDS):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def check(self):
        """Raise DesignError unless the server answers /health."""
        try:
            clean_url = validate_http_url(self.url)
        except ValueError as e:
            raise DesignError(f"Voice design server address is invalid: {e}") from None
        safe_url = safe_http_url(clean_url).rstrip("/")
        safe_parts = urlsplit(safe_url)
        health_url = urlunsplit((safe_parts.scheme, safe_parts.netloc, f"{safe_parts.path}/health", "", ""))
        try:
            with http_opener().open(health_url, timeout=10) as response:
                if response.status == 200:
                    return
        except urllib.error.HTTPError as e:
            raise DesignError(f"Voice design server at {safe_url} is not ready (HTTP {e.code})") from e
        except OSError as e:
            raise DesignError(
                f"Voice design server is not reachable at {safe_url}: start it (notebook Step 7)") from e
        raise DesignError(f"Voice design server at {safe_url} is not ready")

    def design(self, description, text, language, seed, output_path):
        """Speak text in a voice designed from description and write the WAV to output_path.
        A negative seed lets the server pick a random one."""
        body = {"model": self.model, "input": text,
                "options": {"instruct": description, "language": language}}
        if seed is not None and seed >= 0:
            body["seed"] = seed
        audiocpp_http.post_speech(self.url, body, self.timeout, _REQUEST_LOCK, DesignError,
                                  "Voice design", "Step 7", output_path)
