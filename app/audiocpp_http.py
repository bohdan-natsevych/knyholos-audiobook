"""Speech requests to an audio.cpp server, shared by the Drama 3 and VoiceDesign clients."""

import http.client
import json
import urllib.error
import urllib.request

from jobs import stop_if_dropped


_MAX_ERROR_BODY_BYTES = 4096


def _read_error_body(error):
    """Best-effort bounded read of an HTTPError body so a broken or huge stream does not hide the status."""
    try:
        return error.read(_MAX_ERROR_BODY_BYTES)
    except http.client.IncompleteRead as e:
        return e.partial[:_MAX_ERROR_BODY_BYTES]
    except (OSError, http.client.HTTPException):
        return b""
    finally:
        error.close()


def post_speech(url, body, timeout, lock, error_cls, server_name, start_step, output_path, no_answer_cls=None):
    """POST body to {url}/v1/audio/speech while holding lock and write the returned WAV
    to output_path (None: throw it away). A request that the server refuses (HTTP 4xx) raises
    error_cls, every other failure no_answer_cls, since it says nothing about the request: the server is
    not reachable, too slow or busy, or has an error of its own. server_name ("Drama 3") and start_step
    ("Step 9") name the server and the notebook step that starts it."""
    no_answer_cls = no_answer_cls or error_cls
    request = urllib.request.Request(f"{url}/v1/audio/speech", method="POST",
                                     data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    with lock:
        stop_if_dropped()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                audio = response.read()
        except urllib.error.HTTPError as e:
            detail = _read_error_body(e).decode("utf-8", errors="replace")
            refused = 400 <= e.code < 500
            raise (error_cls if refused else no_answer_cls)(f"{server_name} server returned HTTP {e.code}: {detail[:300]}") from e
        except (urllib.error.URLError, ConnectionRefusedError) as e:
            raise no_answer_cls(
                f"{server_name} server is not reachable at {url}: start it (notebook {start_step})") from e
        except TimeoutError as e:
            raise no_answer_cls(f"{server_name} server did not answer within {timeout} s ({url})") from e
        except (OSError, http.client.HTTPException) as e:
            raise no_answer_cls(f"{server_name} request to {url} failed: {str(e) or type(e).__name__}") from e
    if len(audio) < 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise no_answer_cls(f"{server_name} server did not return WAV audio: {audio[:200]!r}")
    if output_path is not None:
        with open(output_path, "wb") as f:
            f.write(audio)
