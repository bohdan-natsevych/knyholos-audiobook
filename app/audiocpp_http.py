"""Speech requests to an audio.cpp server, shared by the Drama 3 and VoiceDesign clients."""

import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from jobs import stop_if_dropped
from utils import http_opener, safe_http_url, safe_url_error, validate_http_url


def post_speech(url, body, timeout, lock, error_cls, server_name, start_step, output_path, no_answer_cls=None):
    """POST body to {url}/v1/audio/speech while holding lock and write the returned WAV
    to output_path (None: throw it away). A request that the server refuses (HTTP 4xx) raises
    error_cls, every other failure no_answer_cls, since it says nothing about the request: the server is
    not reachable, too slow or busy, or has an error of its own. server_name ("Drama 3") and start_step
    ("Step 9") name the server and the notebook step that starts it."""
    no_answer_cls = no_answer_cls or error_cls
    try:
        clean_url = validate_http_url(url)
    except ValueError as e:
        raise no_answer_cls(f"{server_name} server address is invalid: {e}") from None
    raw_parts = urlsplit(clean_url)
    safe_url = safe_http_url(clean_url).rstrip("/")
    safe_parts = urlsplit(safe_url)
    speech_url = urlunsplit((safe_parts.scheme, safe_parts.netloc, f"{safe_parts.path}/v1/audio/speech", raw_parts.query, ""))
    request = urllib.request.Request(speech_url, method="POST",
                                     data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    opener = http_opener()
    with lock:
        stop_if_dropped()
        try:
            with opener.open(request, timeout=timeout) as response:
                audio = response.read()
        except urllib.error.HTTPError as e:
            detail = safe_url_error(e.read().decode("utf-8", errors="replace"), clean_url)
            refused = 400 <= e.code < 500
            raise (error_cls if refused else no_answer_cls)(f"{server_name} server returned HTTP {e.code}: {detail[:300]}") from e
        except (urllib.error.URLError, ConnectionRefusedError) as e:
            raise no_answer_cls(
                f"{server_name} server is not reachable at {safe_url}: start it (notebook {start_step})") from e
        except TimeoutError as e:
            raise no_answer_cls(f"{server_name} server did not answer within {timeout} s ({safe_url})") from e
        except OSError as e:
            raise no_answer_cls(f"{server_name} request to {safe_url} failed: {safe_url_error(e, clean_url)}") from e
    if not audio.startswith(b"RIFF"):
        raise no_answer_cls(f"{server_name} server did not return WAV audio: {audio[:200]!r}")
    if output_path is not None:
        with open(output_path, "wb") as f:
            f.write(audio)
