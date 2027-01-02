"""Speech requests to an audio.cpp server, shared by the Drama 3 and VoiceDesign clients."""

import json
import urllib.error
import urllib.request

from jobs import stop_if_dropped


def not_reachable(server_name, url):
    return f"{server_name} server is not reachable at {url}: open it if you run it yourself, then start the work again"


def post_speech(url, body, timeout, lock, error_cls, server_name, output_path, no_answer_cls=None):
    """POST body to {url}/v1/audio/speech while holding lock and write the returned WAV
    to output_path (None: throw it away). A request that the server refuses (HTTP 4xx) raises
    error_cls, every other failure no_answer_cls, since it says nothing about the request: the server is
    not reachable, too slow or busy, or has an error of its own. server_name is "Drama 3" or "Voice design"."""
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
            detail = e.read().decode("utf-8", errors="replace")
            refused = 400 <= e.code < 500
            raise (error_cls if refused else no_answer_cls)(f"{server_name} server returned HTTP {e.code}: {detail[:300]}") from e
        except (urllib.error.URLError, ConnectionRefusedError) as e:
            raise no_answer_cls(not_reachable(server_name, url)) from e
        except TimeoutError as e:
            raise no_answer_cls(f"{server_name} server did not answer within {timeout} s ({url})") from e
        except OSError as e:
            raise no_answer_cls(f"{server_name} request to {url} failed: {e}") from e
    if not audio.startswith(b"RIFF"):
        raise no_answer_cls(f"{server_name} server did not return WAV audio: {audio[:200]!r}")
    if output_path is not None:
        with open(output_path, "wb") as f:
            f.write(audio)
