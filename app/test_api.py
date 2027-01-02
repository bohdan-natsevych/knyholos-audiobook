#!/usr/bin/env python3
"""Automated API test script for Knyholos audiobook generator.

Usage (from app/):
    python test_api.py                              # Quick tests only
    python test_api.py --full --config config.json  # Include TTS/LLM-dependent tests
    python test_api.py --url http://host:port       # Run against a server that is already up

By default the script starts its own app.py on a temporary data root and a free port,
and removes both when it ends. A fresh root has no config.json, so the app's defaults
apply; --config copies one in (--full needs the LLM and TTS settings).
--url attaches only to a test instance: a server whose data root has the file
.knyholos-test-data. Any other server is refused with exit code 2, since the tests
change and delete what they find.
"""

import argparse
import contextlib
import functools
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from unittest import mock

import requests

import paths

# ── Global state ─────────────────────────────────────────────

BASE_URL = ""
FULL_MODE = False
TEST_PREFIX = "_test_"
SERVER_START_SECONDS = 180
FULL_JOB_SECONDS = 900      # a background job of a --full test: a model that loads, then answers

results = {"passed": 0, "failed": 0, "skipped": 0}
failures = []
shared = {}  # state shared between dependent tests


# ── Helpers ──────────────────────────────────────────────────

class TestFailure(Exception):
    pass


def section(title):
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print(f"{'=' * 60}")


def run_test(name, func, requires_full=False):
    if requires_full and not FULL_MODE:
        print(f"  [ SKIP ] {name} (requires --full)")
        results["skipped"] += 1
        return
    try:
        func()
        print(f"  [ PASS ] {name}")
        results["passed"] += 1
    except TestFailure as e:
        msg = str(e)
        if msg.startswith("SKIP:"):
            print(f"  [ SKIP ] {name} ({msg[5:].strip()})")
            results["skipped"] += 1
        else:
            print(f"  [ FAIL ] {name}")
            print(f"           {msg}")
            results["failed"] += 1
            failures.append((name, msg))
    except Exception as e:
        print(f"  [ FAIL ] {name}")
        print(f"           {type(e).__name__}: {e}")
        results["failed"] += 1
        failures.append((name, str(e)))


def assert_status(resp, expected=200, msg=""):
    if resp.status_code != expected:
        body = resp.text[:500]
        raise TestFailure(
            f"Expected {expected}, got {resp.status_code}. {msg}\n"
            f"           Body: {body}"
        )


def assert_key(data, key):
    if key not in data:
        raise TestFailure(f"Missing key '{key}' in: {json.dumps(data)[:300]}")


def get(path, **kwargs):
    return requests.get(f"{BASE_URL}{path}", timeout=30, **kwargs)


def post(path, **kwargs):
    return requests.post(f"{BASE_URL}{path}", timeout=kwargs.pop("timeout", 30), **kwargs)


def put(path, **kwargs):
    return requests.put(f"{BASE_URL}{path}", timeout=30, **kwargs)


def delete(path, **kwargs):
    return requests.delete(f"{BASE_URL}{path}", timeout=30, **kwargs)


def with_voices(**fields):
    """The body of a render of the lines with the voices as they are saved now (GET /api/voices names them)."""
    return {"voice_revision": get("/api/voices").headers.get("X-Voices-Revision", ""), **fields}


def with_lines(positions):
    """The body of a batch render of the lines at these positions of the list, as they and the voices are now."""
    r = get("/api/chunks")
    assert_status(r, 200)
    return with_voices(uids=[r.json()[i]["uid"] for i in positions], chunks_version=r.headers["X-Chunks-Version"])


def post_voices(voices):
    return post("/api/save_voice_config", json={"revision": with_voices()["voice_revision"], "voices": voices})


def wait_for_job(job_id, timeout):
    """The job once it has ended."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = get(f"/api/jobs/{job_id}")
        assert_status(r, 200)
        if r.json()["state"] not in ("queued", "running"):
            return r.json()
        time.sleep(0.2)
    raise TestFailure(f"The job {job_id} did not end within {timeout} s")


def ended_job(r, state="succeeded", timeout=120):
    """The job that the reply `r` started, once it has ended, which must be as `state`."""
    assert_status(r, 200, r.request.url)
    job = wait_for_job(r.json()["job_id"], timeout)
    if job["state"] != state:
        raise TestFailure(f"Expected the {job['kind']} job as {state}, got {job['state']} ({job['error']}): "
                          f"{job['outputs']}, {job['logs'][-10:]}")
    return job


# ── Test server ─────────────────────────────────────────────

def start_test_server(config_src, real_models=False):
    """Start app.py on a new temporary data root and a free port.

    config_src, if given, is copied to the root's config.json. real_models: see launch_server.
    Returns (process, base URL, data root)."""
    data_dir = tempfile.mkdtemp(prefix="knyholos-api-test-")
    try:
        open(os.path.join(data_dir, paths.TEST_MARKER), "w").close()
        if config_src:
            shutil.copyfile(config_src, os.path.join(data_dir, "config.json"))
        return (*launch_server(data_dir, real_models), data_dir)
    except BaseException:
        remove_data_root(data_dir)
        raise


def launch_server(data_dir, real_models: bool = False, port: int = 0):
    """Start app.py on the data root `data_dir` and `port`, else a free one. Returns (process, base URL).

    Without real_models the server sees no models and no model servers of this PC, so it cannot open, use as its own
    or close any."""
    if not port:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    env = {**paths.child_env(), paths.DATA_DIR_ENV: data_dir,
           paths.CONFIG_PATH_ENV: os.path.join(data_dir, "config.json"),
           "KNYHOLOS_HOST": "127.0.0.1", "KNYHOLOS_PORT": str(port), "PYTHONUTF8": "1"}
    if not real_models:
        env[paths.MODELS_DIR_ENV] = os.path.join(data_dir, "no-models")
        env[paths.RUN_DIR_ENV] = os.path.join(data_dir, "run")
    log_path = os.path.join(data_dir, "server.log")
    with open(log_path, "wb") as log:
        process = subprocess.Popen([sys.executable, "-u", "app.py"], cwd=paths.APP_DIR, env=env,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.time() + SERVER_START_SECONDS
        while time.time() < deadline and process.poll() is None:
            try:
                r = requests.get(f"{base_url}/api/instance", timeout=5)
                # Another program may have taken the port: only our root's server counts.
                if r.status_code == 200 and r.json().get("data_dir") == data_dir:
                    return process, base_url
            except (requests.RequestException, ValueError):
                pass
            time.sleep(0.2)
        with open(log_path, encoding="utf-8", errors="replace") as log:
            print("".join(log.readlines()[-40:]))
        raise RuntimeError("The test server exited while starting" if process.poll() is not None
                           else f"The test server did not answer within {SERVER_START_SECONDS} s")
    except BaseException:
        stop_server(process)
        raise


def stop_server(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def remove_data_root(data_dir):
    # Windows keeps a stopped process's files locked for a moment.
    for _ in range(3):
        shutil.rmtree(data_dir, ignore_errors=True)
        if not os.path.exists(data_dir):
            return
        time.sleep(1)
    print(f"  Could not remove the test data root: {data_dir}")


@contextlib.contextmanager
def answering_server(status, content_type, body):
    """An HTTP server that gives every POST this answer: (its URL, the paths it was asked for). `body` can be
    a function of the request's body."""
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):       # a model server that has loaded its model answers /health
            self.send_response(200 if self.path == "/health" else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            request = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            asked.append(self.path)
            answer = body(request) if callable(body) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", asked
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def gone_after_one_connection():
    """The URL of a server that is there when the app looks whether one answers, and gone when it is asked."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"

        def look():
            with contextlib.suppress(OSError):
                listener.accept()[0].close()
            listener.close()
        threading.Thread(target=look, daemon=True).start()
        yield url


def require_test_instance(base_url):
    """/api/instance of a test instance; exits with code 2 for any other server."""
    try:
        r = requests.get(f"{base_url}/api/instance", timeout=30)
        r.raise_for_status()
        info = r.json()
    except (requests.RequestException, ValueError) as e:
        print(f"Refusing to run: cannot tell which data root {base_url} works on ({e}).")
        sys.exit(2)
    if not info.get("test_instance"):
        print(f"Refusing to run: {base_url} works on {info.get('data_dir')}, "
              f"which is not a test data root (no {paths.TEST_MARKER}).")
        sys.exit(2)
    return info


# ── Section 1: Server ───────────────────────────────────────

def test_server_reachable():
    r = get("/")
    assert_status(r, 200)
    if "text/html" not in r.headers.get("content-type", ""):
        raise TestFailure(f"Expected HTML, got {r.headers.get('content-type')}")


def test_instance():
    r = get("/api/instance")
    assert_status(r, 200)
    data = r.json()
    for key in ("data_dir", "config_path", "test_instance"):
        assert_key(data, key)
    if data["test_instance"] is not True:
        raise TestFailure(f"Expected a test instance, got {data}")


# ── Section 2: Config ───────────────────────────────────────

def test_get_config():
    r = get("/api/config")
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "llm")
    assert_key(data, "tts")


def test_save_config_roundtrip():
    # Read original
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()
    shared["original_config"] = original

    # Build test config with the other language
    language = "English" if original["language"] == "Russian" else "Russian"
    test_config = {
        "language": language,
        "llm": original["llm"],
        "tts": {**original.get("tts", {}), "clone_engine": "qwen"},
        "prompts": original.get("prompts"),
        "generation": {**(original.get("generation") or {}),
                       "narrator_voice_description": "_test_narrator_description",
                       "persona_voice_takes": 5},
    }
    test_config["tts"].setdefault("mode", "local")
    test_config["tts"].setdefault("url", "http://127.0.0.1:7860")
    test_config["tts"].setdefault("device", "auto")

    # Save modified
    r = post("/api/config", json=test_config)
    assert_status(r, 200)

    # Read back and verify
    r = get("/api/config")
    assert_status(r, 200)
    readback = r.json()
    if readback.get("language") != language:
        raise TestFailure("Config round-trip failed: language not persisted")
    if readback.get("tts", {}).get("clone_engine") != "qwen":
        raise TestFailure("Config round-trip failed: clone_engine not persisted")

    # Verify generation section persists
    if original.get("generation") and not readback.get("generation"):
        raise TestFailure("Config round-trip failed: generation section dropped")
    if readback.get("generation", {}).get("narrator_voice_description") != "_test_narrator_description":
        raise TestFailure("Config round-trip failed: narrator_voice_description not persisted")
    if readback.get("generation", {}).get("persona_voice_takes") != 5:
        raise TestFailure("Config round-trip failed: persona_voice_takes not persisted")

    # Verify review prompts persist through config save
    readback_prompts = readback.get("prompts", {})
    if original.get("prompts", {}).get("review_system_prompt"):
        if not readback_prompts.get("review_system_prompt"):
            raise TestFailure("Config round-trip failed: review_system_prompt dropped")

    # Verify persona prompts persist through config save
    if original.get("prompts", {}).get("persona_system_prompt"):
        if not readback_prompts.get("persona_system_prompt"):
            raise TestFailure("Config round-trip failed: persona_system_prompt dropped")

    # Restore original
    restore = {
        "language": original["language"],
        "llm": original["llm"],
        "tts": original.get("tts", {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}),
        "prompts": original.get("prompts"),
        "generation": original.get("generation"),
    }
    post("/api/config", json=restore)


def test_save_pause_config_roundtrip():
    # Read original
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()

    # Save with custom pause values
    test_config = {
        "llm": original["llm"],
        "tts": {
            **original.get("tts", {}),
            "pause_between_speakers_ms": 1000,
            "pause_same_speaker_ms": 400,
            "pause_scene_break_ms": 2200,
        },
        "prompts": original.get("prompts"),
        "generation": original.get("generation"),
    }
    test_config["tts"].setdefault("mode", "local")
    test_config["tts"].setdefault("url", "http://127.0.0.1:7860")
    test_config["tts"].setdefault("device", "auto")

    r = post("/api/config", json=test_config)
    assert_status(r, 200)

    # Read back and verify
    r = get("/api/config")
    assert_status(r, 200)
    readback = r.json()
    tts = readback.get("tts", {})
    if tts.get("pause_between_speakers_ms") != 1000:
        raise TestFailure(f"pause_between_speakers_ms not persisted: {tts.get('pause_between_speakers_ms')}")
    if tts.get("pause_same_speaker_ms") != 400:
        raise TestFailure(f"pause_same_speaker_ms not persisted: {tts.get('pause_same_speaker_ms')}")
    if tts.get("pause_scene_break_ms") != 2200:
        raise TestFailure(f"pause_scene_break_ms not persisted: {tts.get('pause_scene_break_ms')}")

    # Restore original
    restore = {
        "llm": original["llm"],
        "tts": original.get("tts", {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}),
        "prompts": original.get("prompts"),
        "generation": original.get("generation"),
    }
    post("/api/config", json=restore)


def test_minimal_config_round_trip():
    original = get("/api/config").json()
    check_clips = original["tts"]["check_clips"]
    try:
        assert_status(post("/api/config", json={"tts": {"check_clips": not check_clips}}), 200)
        saved = get("/api/config").json()
        if saved != {**original, "tts": {**original["tts"], "check_clips": not check_clips}}:
            raise TestFailure(f"A save of one setting changed others: {saved}")
        impact = post("/api/config/impact", json={"tts": {"check_clips": check_clips}})
        assert_status(impact, 200)
        if set(impact.json()) != {"rendered_lines", "stale_lines", "route_errors", "loses_route"} or get("/api/config").json() != saved:
            raise TestFailure(f"Unexpected answer of the impact check, or it saved the setting: {impact.json()}")
    finally:
        assert_status(post("/api/config", json={"tts": {"check_clips": check_clips}}), 200)


def test_invalid_config_post_422():
    original = get("/api/config").json()
    for body, name in (({"tts": {"clone_engine": "_bad_"}}, "tts.clone_engine"),
                       ({"tts": {"language": "Russian"}}, "tts.language"), ({"tts": None}, "tts"),
                       ({"generation": {"temperature": None}, "language": "English"}, "generation.temperature")):
        for path in ("/api/config", "/api/config/impact"):
            r = post(path, json=body)
            assert_status(r, 422, f"{path} {body}")
            problems = r.json().get("problems")
            if [p.split(":")[0] for p in problems or []] != [name] or problems[0] not in r.json()["detail"]:
                raise TestFailure(f"{path}: the answer does not name {name}: {r.text}")
    if get("/api/config").json() != original:
        raise TestFailure("A refused save changed the settings")


def test_invalid_config_file_409():
    """CLAUDE CODE: A config.json of another version: the answer has what the Settings page needs to save it again."""
    require_local()
    path, original = shared["config_path"], get("/api/config").json()
    before = read(path) if os.path.exists(path) else None
    old = json.dumps({"tts": {"language": "English", "pause_same_speaker_ms": 7}}).encode()
    try:
        with open(path, "wb") as f:
            f.write(old)
        r = get("/api/config")
        assert_status(r, 409)
        data = r.json()
        if (data["detail"], [p.split(":")[0] for p in data["problems"]], data["config"]["tts"]["pause_same_speaker_ms"],
                data["current_file"]) != ("config.json is invalid: save Settings again.", ["tts.language"], 7,
                                          original["current_file"]):
            raise TestFailure(f"Unexpected answer: {data}")
        status = get("/api/project/status").json()
        if "tts.language" not in (status["error"] or ""):
            raise TestFailure(f"The status does not name the setting: {status}")
        assert_status(post("/api/config", json={"language": 5}), 422)
        if read(path) != old:
            raise TestFailure("A read or a refused save changed the invalid file")
        assert_status(post("/api/config/impact", json=data["config"]), 200)
        assert_status(post("/api/config", json=data["config"]), 200)
        saved = get("/api/config")
        assert_status(saved, 200)
        if {key: saved.json()[key] for key in data["config"]} != data["config"]:
            raise TestFailure(f"The saved settings differ from those the page was given: {saved.json()}")
    finally:
        if before is None:
            os.remove(path)
        else:
            with open(path, "wb") as f:
                f.write(before)


def test_save_config_keeps_unsent_settings():
    """CLAUDE CODE: The Setup page sends only the settings it shows; one it leaves
    out (here tts.drama3_model) keeps its saved value instead of its default."""
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()
    base = {"llm": original["llm"], "prompts": original.get("prompts"), "generation": original.get("generation")}
    tts = {k: v for k, v in original.get("tts", {}).items() if k != "drama3_model"}
    tts.setdefault("mode", "local")
    tts.setdefault("url", "http://127.0.0.1:7860")
    tts.setdefault("device", "auto")
    try:
        assert_status(post("/api/config", json={**base, "tts": {**tts, "drama3_model": "_test_model"}}), 200)
        assert_status(post("/api/config", json={**base, "tts": tts}), 200)
        kept = get("/api/config").json().get("tts", {}).get("drama3_model")
        if kept != "_test_model":
            raise TestFailure(f"drama3_model not kept when left out of the save: {kept!r}")
    finally:
        post("/api/config", json={**base, "tts": {**tts, "drama3_model": original.get("tts", {}).get("drama3_model", "drama-3")}})


def test_save_review_batch_size_roundtrip():
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()
    base = {
        "llm": original["llm"],
        "tts": original.get("tts") or {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"},
        "prompts": original.get("prompts"),
    }
    try:
        r = post("/api/config", json={**base, "generation": {**(original.get("generation") or {}),
                                                             "review_batch_size": 7}})
        assert_status(r, 200)
        saved = get("/api/config").json().get("generation", {}).get("review_batch_size")
        if saved != 7:
            raise TestFailure(f"review_batch_size not persisted: {saved}")
        r = post("/api/config", json={**base, "generation": {**(original.get("generation") or {}),
                                                             "review_batch_size": 0}})
        assert_status(r, 422, "review_batch_size 0 must be rejected")
    finally:
        post("/api/config", json={**base, "generation": original.get("generation")})


def test_save_tts_render_settings_roundtrip():
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()
    tts = original.get("tts") or {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}
    base = {"llm": original["llm"], "prompts": original.get("prompts"), "generation": original.get("generation")}
    try:
        r = post("/api/config", json={**base, "tts": {**tts, "clone_instruct_mode": "reference_only",
                                                      "max_chunk_chars": 350, "max_new_tokens": 1536,
                                                      "check_clips": False, "check_retry_passes": 2,
                                                      "clone_engine": "drama3",
                                                      "drama3_url": "http://127.0.0.1:8099"}})
        assert_status(r, 200)
        saved = get("/api/config").json().get("tts", {})
        got = (saved.get("clone_instruct_mode"), saved.get("max_chunk_chars"), saved.get("max_new_tokens"),
               saved.get("check_clips"), saved.get("check_retry_passes"),
               saved.get("clone_engine"), saved.get("drama3_url"))
        if got != ("reference_only", 350, 1536, False, 2, "drama3", "http://127.0.0.1:8099"):
            raise TestFailure(f"TTS render settings not persisted: {got}")
        r = post("/api/config", json={**base, "tts": {**tts, "clone_engine": "_bad_"}})
        assert_status(r, 422, "an unknown clone_engine must be rejected")
        r = post("/api/config", json={**base, "tts": {**tts, "clone_instruct_mode": "_bad_mode_"}})
        assert_status(r, 422, "an unknown clone_instruct_mode must be rejected")
        r = post("/api/config", json={**base, "tts": {**tts, "check_retry_passes": 4}})
        assert_status(r, 422, "check_retry_passes above 3 must be rejected")
    finally:
        post("/api/config", json={**base, "tts": tts})


def test_pause_config_defaults():
    """Verify pause fields have sensible defaults when not explicitly set."""
    r = get("/api/config")
    assert_status(r, 200)
    tts = r.json().get("tts", {})
    pause_between = tts.get("pause_between_speakers_ms")
    pause_same = tts.get("pause_same_speaker_ms")
    if pause_between is None:
        raise TestFailure("pause_between_speakers_ms missing from config response")
    if pause_same is None:
        raise TestFailure("pause_same_speaker_ms missing from config response")
    if not isinstance(pause_between, int) or pause_between < 0:
        raise TestFailure(f"Invalid pause_between_speakers_ms: {pause_between}")
    if not isinstance(pause_same, int) or pause_same < 0:
        raise TestFailure(f"Invalid pause_same_speaker_ms: {pause_same}")


def test_save_review_prompts_roundtrip():
    # Read current config
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()

    # Save config with custom review prompts
    test_config = {
        "llm": original["llm"],
        "tts": original.get("tts", {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}),
        "prompts": {
            **(original.get("prompts") or {}),
            "review_system_prompt": f"{TEST_PREFIX}review_sys",
            "review_user_prompt": f"{TEST_PREFIX}review_usr",
        },
        "generation": original.get("generation"),
    }
    r = post("/api/config", json=test_config)
    assert_status(r, 200)

    # Read back and verify
    r = get("/api/config")
    assert_status(r, 200)
    readback = r.json()
    prompts = readback.get("prompts", {})
    if prompts.get("review_system_prompt") != f"{TEST_PREFIX}review_sys":
        raise TestFailure(f"review_system_prompt not persisted: {prompts.get('review_system_prompt')}")
    if prompts.get("review_user_prompt") != f"{TEST_PREFIX}review_usr":
        raise TestFailure(f"review_user_prompt not persisted: {prompts.get('review_user_prompt')}")

    # Restore original
    restore = {
        "llm": original["llm"],
        "tts": original.get("tts", {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}),
        "prompts": original.get("prompts"),
        "generation": original.get("generation"),
    }
    post("/api/config", json=restore)


def test_save_persona_prompts_roundtrip():
    # Read current config
    r = get("/api/config")
    assert_status(r, 200)
    original = r.json()

    # Save config with custom persona prompts
    test_config = {
        "llm": original["llm"],
        "tts": original.get("tts", {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}),
        "prompts": {
            **(original.get("prompts") or {}),
            "persona_system_prompt": f"{TEST_PREFIX}persona_sys",
            "persona_user_prompt": f"{TEST_PREFIX}persona_usr",
            "persona_advanced_prompt": f"{TEST_PREFIX}persona_adv",
        },
        "generation": original.get("generation"),
    }
    r = post("/api/config", json=test_config)
    assert_status(r, 200)

    # Read back and verify
    r = get("/api/config")
    assert_status(r, 200)
    readback = r.json()
    prompts = readback.get("prompts", {})
    if prompts.get("persona_system_prompt") != f"{TEST_PREFIX}persona_sys":
        raise TestFailure(f"persona_system_prompt not persisted: {prompts.get('persona_system_prompt')}")
    if prompts.get("persona_user_prompt") != f"{TEST_PREFIX}persona_usr":
        raise TestFailure(f"persona_user_prompt not persisted: {prompts.get('persona_user_prompt')}")
    if prompts.get("persona_advanced_prompt") != f"{TEST_PREFIX}persona_adv":
        raise TestFailure(f"persona_advanced_prompt not persisted: {prompts.get('persona_advanced_prompt')}")

    # Restore original
    restore = {
        "llm": original["llm"],
        "tts": original.get("tts", {"mode": "local", "url": "http://127.0.0.1:7860", "device": "auto"}),
        "prompts": original.get("prompts"),
        "generation": original.get("generation"),
    }
    post("/api/config", json=restore)


def test_config_impact_counts_without_saving():
    """CLAUDE CODE: The settings of a POST /api/config body are only compared with the saved ones."""
    path = shared["local"] and get("/api/instance").json()["config_path"]

    def saved_bytes():
        if not path or not os.path.exists(path):
            return None
        with open(path, "rb") as f:
            return f.read()

    before, original = saved_bytes(), get("/api/config").json()
    body = {key: original.get(key) for key in ("language", "llm", "tts", "prompts", "generation", "models")}
    language = "English" if original["language"] == "Russian" else "Russian"
    r = post("/api/config/impact", json={"language": language})
    assert_status(r, 200)
    data = r.json()
    rendered, stale = data.get("rendered_lines"), data.get("stale_lines")
    if type(rendered) is not int or type(stale) is not int or not 0 <= stale <= rendered:
        raise TestFailure(f"Expected stale_lines <= rendered_lines, got {data}")
    r = post("/api/config/impact", json=body)
    assert_status(r, 200)
    if r.json().get("stale_lines") != 0:
        raise TestFailure(f"Unchanged settings make lines stale: {r.json()}")
    if saved_bytes() != before or get("/api/config").json() != original:
        raise TestFailure("The impact check changed the config")


def test_get_default_prompts():
    config, replies = get("/api/config").json(), {}
    for language in ("English", "Russian"):
        r = get("/api/default_prompts", params={"language": language})
        assert_status(r, 200, language)
        replies[language] = r.json()
        generation = replies[language].pop("generation")
        if set(replies[language]) != set(config["prompts"]) or not all(replies[language].values()):
            raise TestFailure(f"{language}: not every prompt has a text: {replies[language]}")
        if generation["chunk_size"] != 3000 or set(generation) != set(config["generation"]):
            raise TestFailure(f"Expected the default generation settings: {generation}")
    for name in ("system_prompt", "review_system_prompt"):
        if [bool(re.search("[а-я]", replies[language][name])) for language in replies] != [False, True]:
            raise TestFailure(f"{name} has the examples of the wrong language")
    for params in ({}, {"language": "Ukrainian"}, {"language": "russian"}):
        assert_status(get("/api/default_prompts", params=params), 422, str(params))


def test_saved_prompts_follow_the_language():
    """The complete form saved in one language: another Language alone changes the prompts, and a prompt of
    the user stays."""
    original = get("/api/config").json()
    shipped = {}
    for language in ("English", "Russian"):
        shipped[language] = get("/api/default_prompts", params={"language": language}).json()
        del shipped[language]["generation"]
    own = {"user_prompt": f"{TEST_PREFIX}prompt {{chunk}}"}
    try:
        for body, expected in (
                ({"language": "Russian", "prompts": shipped["Russian"]}, shipped["Russian"]),
                ({"language": "English"}, shipped["English"]),
                ({"language": "Russian", "prompts": {**shipped["English"], **own}}, {**shipped["Russian"], **own}),
                ({"language": "English"}, {**shipped["English"], **own}),
                ({"prompts": shipped["Russian"]}, shipped["English"])):
            assert_status(post("/api/config", json=body), 200)
            prompts = get("/api/config").json()["prompts"]
            if prompts != expected:
                raise TestFailure(f"Unexpected prompts after {body.get('language')}: "
                                  f"{[name for name in expected if prompts[name] != expected[name]]}")
    finally:
        assert_status(post("/api/config", json={key: original[key] for key in ("language", "prompts")}), 200)


# ── Section: Capabilities ───────────────────────────────────

def test_capabilities_are_exactly_the_core_set():
    r = get("/api/capabilities")
    assert_status(r, 200)
    reply = r.json()
    limits = reply.pop("limits", {})
    if reply != {"languages": ["English", "Russian"], "clone_engines": ["drama3", "qwen"],
                 "voice_types": ["custom", "clone"], "tts_modes": ["local"],
                 "preset_voices": ["Aiden", "Dylan", "Eric", "Ono_anna", "Ryan", "Serena", "Sohee", "Uncle_fu",
                                   "Vivian"]}:
        raise TestFailure(f"Unexpected capabilities: {r.text}")
    if limits.get("tts.check_retry_passes") != {"min": 0, "max": 3} or limits.get("generation.chunk_size") != {"min": 500}:
        raise TestFailure(f"Unexpected limits: {limits}")


def refused_settings(name, bodies):
    """Each of {value: body} must be refused for the setting `name`, and change nothing."""
    before = get("/api/config").json()
    for value, body in bodies.items():
        for path in ("/api/config", "/api/config/impact"):
            r = post(path, json=body)
            assert_status(r, 422, f"{path} {body}")
            if r.json()["problems"] != [f"{name}: {value} is not available in this release"]:
                raise TestFailure(f"{path}: unexpected reason: {r.text}")
    if get("/api/config").json() != before:
        raise TestFailure("A refused save changed the settings")


def test_auto_ukrainian_and_unknown_languages_are_rejected():
    refused_settings("language", {language: {"language": language, "tts": {"check_retry_passes": 2}}
                                  for language in ("Auto", "Ukrainian", "Chinese", "_test_language")})
    r = post("/api/voice_design/preview", json={"description": "x", "sample_text": "x", "language": "Ukrainian"})
    assert_status(r, 422)
    if "Ukrainian is not available in this release" not in r.text:
        raise TestFailure(f"Unexpected reason: {r.text}")


def test_external_mode_is_rejected():
    refused_settings("tts.mode", {"external": {"tts": {"mode": "external"}}})
    refused_settings("tts.clone_engine", {"espeech": {"tts": {"clone_engine": "espeech"}}})


def test_devices_other_than_a_cuda_gpu_are_rejected():
    refused_settings("tts.device", {device: {"tts": {"device": device}} for device in ("cpu", "mps", "cuda")})


def test_deferred_voice_types_are_rejected():
    """No voice can get such a type; a stored one stays when the other voices are saved."""
    require_local()
    path = os.path.join(shared["data_dir"], "voice_config.json")
    before = read(path) if os.path.exists(path) else None
    stored = {"MARCUS": {"type": "lora", "adapter_id": "x"}, "ELENA": {"type": "custom", "voice": "Serena"}}
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(stored, f)
        for voice_type, reason in (*((name, f"{name} is not available in this release") for name in ("lora", "builtin_lora", "external")),
                                   ("design", "Design a reference and save it as a clone voice.")):
            r = post_voices({"ELENA": RYAN, "MARCUS": {"type": voice_type, "description": "Low."}})
            assert_status(r, 422)
            if "MARCUS" not in r.text or reason not in r.text:
                raise TestFailure(f"The refusal does not name the speaker and the type: {r.text}")
        if json.loads(read(path)) != stored:
            raise TestFailure(f"A refused save changed the voices: {read(path)}")
        assert_status(post_voices({"ELENA": RYAN, "MARCUS": {"alias_of": None}}), 200)
        if json.loads(read(path)) != {**stored, "ELENA": RYAN}:
            raise TestFailure(f"The stored voice was changed: {read(path)}")
    finally:
        if before is None:
            os.remove(path)
        else:
            with open(path, "wb") as f:
                f.write(before)


def test_deferred_endpoints_are_closed():
    archive = {"file": (f"{TEST_PREFIX}set.zip", io.BytesIO(b"not read"), "application/zip")}
    for call, feature in ((lambda: get("/api/lora/datasets"), "LoRA training"),
                          (lambda: post("/api/lora/upload_dataset", files=archive), "LoRA training"),
                          (lambda: post("/api/lora/train", json={"name": "x", "dataset_id": "x"}), "LoRA training"),
                          (lambda: post("/api/lora/train", data=b"{not json"), "LoRA training"),
                          (lambda: get("/api/lora/models"), "The LoRA voice library"),
                          (lambda: post("/api/lora/test", json={"adapter_id": "x", "text": "x"}), "The LoRA voice library"),
                          (lambda: post("/api/lora/preview/x"), "The LoRA voice library"),
                          (lambda: post("/api/dataset_builder/create", json={"name": f"{TEST_PREFIX}x"}), "The dataset builder"),
                          (lambda: post("/api/preparer/batch/start", json={"tasks": []}), "The dataset preparer"),
                          (lambda: get("/api/status/lora_training"), "LoRA training"),
                          (lambda: get("/api/status/dataset_gen"), "LoRA training"),
                          (lambda: get("/api/status/dataset_builder"), "The dataset builder"),
                          (lambda: get("/api/status/preparer"), "The dataset preparer"),
                          (lambda: get("/api/status/batch_preparer"), "The dataset preparer")):
        r = call()
        assert_status(r, 404)
        if r.json() != {"detail": f"{feature} is not available in this release."}:
            raise TestFailure(f"Unexpected refusal: {r.text}")
    assert_status(get("/api/features"), 404)


# ── Section 2b: System Stats ───────────────────────────────

def test_system_stats():
    r = get("/api/system/stats")
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "gpu")
    assert_key(data, "disk")
    disk = data["disk"]
    assert_key(disk, "free_gb")
    assert_key(disk, "low_space")
    if not isinstance(disk["free_gb"], (int, float)):
        raise TestFailure(f"disk.free_gb should be numeric, got {type(disk['free_gb']).__name__}")
    if not isinstance(disk["low_space"], bool):
        raise TestFailure(f"disk.low_space should be bool, got {type(disk['low_space']).__name__}")


MODEL_STATES = {"closed", "opening", "open", "closing", "online", "not_answering"}


def test_models():
    """The models, the card and what each action would change; asking opens and changes nothing."""
    def found():
        r = get("/api/models")
        assert_status(r, 200)
        data = r.json()
        for key in ("can_open", "card", "ram", "disk_free_gb", "models", "plans"):
            assert_key(data, key)
        return data

    first, second = found(), found()
    if not {"text", "voice", "speech"} <= {row["id"] for row in first["models"]}:
        raise TestFailure(f"Not the three models: {first['models']}")
    for row in first["models"]:
        for key in ("id", "name", "uses", "where", "state", "gb", "program", "address", "in_use", "can_close", "problem"):
            assert_key(row, key)
        if row["state"] not in MODEL_STATES:
            raise TestFailure(f"Unknown state of a model: {row}")
    if set(first["plans"]) != {"script", "review", "describe", "create", "record", "line"}:
        raise TestFailure(f"Unexpected actions: {list(first['plans'])}")
    for plan in first["plans"].values():
        for key in ("needs", "closes", "opens", "why"):
            assert_key(plan, key)
    states = [{row["id"]: row["state"] for row in data["models"]} for data in (first, second)]
    if states[0] != states[1]:
        raise TestFailure(f"Asking changed the models: {states}")


def test_close_model_unknown():
    assert_status(post("/api/models/nothing/close"), 404)


def test_jobs_overview():
    r = get("/api/jobs")
    assert_status(r, 200)
    data = r.json()
    if set(data) != {"active", "ended"} or not isinstance(data["active"], list) or not isinstance(data["ended"], dict):
        raise TestFailure(f"Unexpected overview of the jobs: {data}")
    if any("logs" in job for job in [*data["active"], *data["ended"].values()]):
        raise TestFailure("The overview has the logs of jobs")


def test_activity():
    """The entries are numbered, and `since` gives only those after a number."""
    first = get("/api/activity?since=0")
    assert_status(first, 200)
    before = first.json()["last"]
    # A script with one narrator opens no model, so the job is the same in every mode.
    ok = upload_text(f"{TEST_PREFIX}activity.txt", b"One. Two.")
    assert_status(ok, 200)
    generate_with_one_narrator("Olga")
    found = get(f"/api/activity?since={before}").json()
    numbers = [entry["n"] for entry in found["entries"]]
    if not numbers or numbers != list(range(before + 1, found["last"] + 1)):
        raise TestFailure(f"Unexpected numbers after {before}: {numbers[:5]}... {found['last']}")
    if ("You", "Making the script") not in [(entry["who"], entry["text"]) for entry in found["entries"]]:
        raise TestFailure(f"The start of the job is not in the log: {found['entries'][:5]}")
    if get(f"/api/activity?since={found['last']}").json()["entries"]:
        raise TestFailure("Entries that were read already came again")


def test_runtime():
    """The processes and devices of all stages, while no server of the settings answers. A server here is this test."""
    before = get("/api/config").json()["tts"]
    with socket.socket() as closed, answering_server(200, "audio/wav", b"") as (drama3_url, asked):
        closed.bind(("127.0.0.1", 0))       # bound, not listening
        try:
            assert_status(post("/api/config", json={"tts": {
                "drama3_url": drama3_url, "voice_design_engine": "audiocpp",
                "voice_design_url": f"http://127.0.0.1:{closed.getsockname()[1]}"}}), 200)
            started = time.time()
            r = get("/api/runtime")
            took = time.time() - started
        finally:
            assert_status(post("/api/config", json={"tts": {name: before[name] for name in (
                "drama3_url", "voice_design_engine", "voice_design_url")}}), 200)
    assert_status(r, 200)
    stages = r.json()["stages"]
    if list(stages) != ["tts", "tinyasr", "llm", "drama3", "design"]:
        raise TestFailure(f"Unexpected stages: {stages}")
    for name, stage in stages.items():
        if list(stage) != ["process", "device", "precision", "detail"]:
            raise TestFailure(f"Unexpected fields of {name}: {stage}")
        if None in (stage["process"], stage["device"], stage["precision"]) and not stage["detail"]:
            raise TestFailure(f"Nothing says why this is not known: {name}: {stage}")
    if stages["design"]["process"] or "not running" not in stages["design"]["detail"]:
        raise TestFailure(f"A server that does not run has a process: {stages['design']}")
    if (stages["drama3"]["process"] or {}).get("pid") != os.getpid() or asked:
        raise TestFailure(f"Expected this process, asked nothing: {stages['drama3']}, asked for {asked}")
    if (stages["tinyasr"]["device"]["kind"], stages["tinyasr"]["precision"]) != ("cpu", "int4") or stages["tts"]["precision"] is not None:
        raise TestFailure(f"Unexpected device or precision: {stages}")
    if took > 6:
        raise TestFailure(f"The reply took {took:.1f} s")


def test_readiness():
    """Only the features that are asked for, while no server of the settings answers."""
    for query in ("", "?features=", "?features=drama", "?features=export&features=tts"):
        assert_status(get(f"/api/readiness{query}"), 422, query)
    before = get("/api/config").json()["tts"]
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))       # bound, not listening
        try:
            assert_status(post("/api/config", json={"tts": {
                "clone_engine": "drama3", "drama3_url": f"http://127.0.0.1:{closed.getsockname()[1]}"}}), 200)
            all_checks = get("/api/readiness?features=drama3&features=export&features=drama3")
            installed = get("/api/readiness?features=drama3&features=export&installed_only=true")
        finally:
            assert_status(post("/api/config", json={"tts": {name: before[name] for name in ("clone_engine", "drama3_url")}}), 200)
    for r, names in ((all_checks, ["drama3: server", "export: ffmpeg"]), (installed, ["drama3: server", "export: ffmpeg"])):
        assert_status(r, 200)
        reply = r.json()
        if [check["name"] for check in reply["checks"]] != names or any(not check["detail"] for check in reply["checks"]):
            raise TestFailure(f"Unexpected checks: {reply}")
        if reply["ready"] != all(check["ok"] for check in reply["checks"]):
            raise TestFailure(f"ready is not that of the checks: {reply}")
    if "Not asked" not in installed.json()["checks"][0]["detail"]:
        raise TestFailure(f"Nothing says that the server was not asked: {installed.json()}")
    if all_checks.json()["checks"][0]["ok"]:
        raise TestFailure(f"A server that does not run is ready: {all_checks.json()}")


# ── Section: Fresh instance ─────────────────────────────────

def skip_if_instance_has_book():
    """CLAUDE CODE: An instance attached with --url may hold a book; the started server never does."""
    if not shared["own_server"] and get("/api/config").json().get("current_file"):
        raise TestFailure("SKIP: the instance already has a book")


def test_fresh_config_has_no_current_file():
    skip_if_instance_has_book()
    r = get("/api/config")
    assert_status(r, 200)
    data = r.json()
    if "current_file" not in data or data["current_file"] is not None:
        raise TestFailure(f"Expected current_file null, got {data.get('current_file', '<missing>')!r}")


def test_text_check_without_lines_404():
    skip_if_instance_has_book()
    r = get("/api/text_check")
    assert_status(r, 404)
    if r.json()["detail"] != "No lines to check.":
        raise TestFailure(f"Unexpected answer: {r.text}")


def test_check_clips_without_lines_409():
    skip_if_instance_has_book()
    assert_status(post("/api/check_clips", json={}), 409)
    if get("/api/status/audio").json()["running"] is not False:
        raise TestFailure("A refused clip check must not start a task")


# ── Section 3: Upload ───────────────────────────────────────

def test_upload_file():
    content = b"Chapter One\nIt was a dark and stormy night.\nThe end."
    files = {"file": (f"{TEST_PREFIX}upload.txt", io.BytesIO(content), "text/plain")}
    r = post("/api/upload", files=files)
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "filename")
    assert_key(data, "path")
    if data["filename"] != f"{TEST_PREFIX}upload.txt":
        raise TestFailure(f"Unexpected filename: {data['filename']}")
    if shared["local"] and os.path.commonpath([data["path"], shared["data_dir"]]) != shared["data_dir"]:
        raise TestFailure(f"Upload saved outside the data root: {data['path']}")


def test_upload_txt_drops_markup():
    content = "&lt;Дом,&gt;произнёс голос.\n[Картинка: _4.jpg]\nКонец.".encode("utf-8")
    files = {"file": (f"{TEST_PREFIX}markup.txt", io.BytesIO(content), "text/plain")}
    r = post("/api/upload", files=files)
    assert_status(r, 200)
    path = r.json()["path"]
    if not os.path.exists(path):
        return  # server on another machine: the saved file cannot be read here
    with open(path, encoding="utf-8") as f:
        saved = f.read()
    if get("/api/config").json()["uploaded_sha256"] != hashlib.sha256(content).hexdigest():
        raise TestFailure("The config does not name the file as it was uploaded")
    if saved != "<Дом,>произнёс голос.\n\nКонец.":
        raise TestFailure(f"Markup left in the uploaded text: {saved!r}")


def epub_book(chapters, files):
    """An EPUB with the package OEBPS/book.opf. chapters: the hrefs in reading order, files: {path: content}."""
    epub = io.BytesIO()
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("META-INF/container.xml",
                   '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="{href}" media-type="application/xhtml+xml"/>'
                        for i, href in reversed(list(enumerate(chapters))))
        spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
        z.writestr("OEBPS/book.opf", f"<package><manifest>{items}</manifest><spine>{spine}</spine></package>")
        for path, content in files.items():
            z.writestr(path, content)
    return epub.getvalue()


def test_upload_epub():
    book = epub_book(["Text/%D0%93лава%201.xhtml", "../Text/ch2.xhtml#start"],
                     {"Text/ch2.xhtml": "<html><body><p>The <![CDATA[end]]>.</p></body></html>",
                      "OEBPS/Text/Глава 1.xhtml": "<html><body><h1>Chap<b>ter</b> 1</h1><p>The start.</p></body></html>"})
    r = upload_text(f"{TEST_PREFIX}chapters.epub", book)
    assert_status(r, 200)
    data = r.json()
    if data["filename"] != f"{TEST_PREFIX}chapters.txt" or current_source_id() != data["source_id"]:
        raise TestFailure(f"The EPUB's text is not the current book: {data}")
    if not os.path.exists(data["path"]):
        return  # server on another machine: the saved file cannot be read here
    with open(data["path"], encoding="utf-8") as f:
        saved = f.read()
    if saved != "Chapter 1\nThe start.\n\nThe end.":
        raise TestFailure(f"Unexpected text of the EPUB: {saved!r}")


def test_refused_uploads_keep_the_book():
    """An EPUB without one of its chapters, with one that is unreadable, not finished or encrypted, a text in another
    encoding than UTF-8, and names that no file can have."""
    files = {"OEBPS/ch1.xhtml": "<html><body><p>One.</p></body></html>"}
    book = epub_book(["ch1.xhtml", "ch2.xhtml"], files)
    garbled = epub_book(["ch1.xhtml"], {"OEBPS/ch1.xhtml": "<html><body><p>Раз.</p></body></html>".encode("cp1251")})
    unfinished = epub_book(["ch1.xhtml"], {"OEBPS/ch1.xhtml": "<html><body><p>One.</p><!-- <p>Two.</p></body></html>"})
    protected = epub_book(["ch1.xhtml"], {**files, "META-INF/encryption.xml": (
        '<encryption xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:CipherData>'
        '<enc:CipherReference URI="OEBPS/ch1.xhtml"/></enc:CipherData></enc:EncryptedData></encryption>')})
    config, projects = get("/api/config").json(), get("/api/projects").json()
    uploads = [(f"{TEST_PREFIX}incomplete.epub", book, "OEBPS/ch2.xhtml"),
               (f"{TEST_PREFIX}garbled.epub", garbled, "OEBPS/ch1.xhtml (its text is not utf-8)"),
               (f"{TEST_PREFIX}unfinished.epub", unfinished, "OEBPS/ch1.xhtml (a comment in it has no end)"),
               (f"{TEST_PREFIX}protected.epub", protected, "copy-protected"),
               (f"{TEST_PREFIX}cp1251.txt", "Раз, два.".encode("cp1251"), "UTF-8"),
               (f"{TEST_PREFIX}cp1251.md", "Раз, два.".encode("cp1251"), "UTF-8"),
               (f"{TEST_PREFIX}{'x' * 300}.txt", b"New.", "too long")]
    if shared["local"] and os.name == "nt":
        uploads += [("a?.txt", b"New.", "a?.txt"), ("NUL", b"New.", "NUL")]
    for name, content, reason in uploads:
        r = upload_text(name, content)
        assert_status(r, 400, name)
        if reason not in r.json()["detail"]:
            raise TestFailure(f"{name}: the refusal does not say why: {r.json()}")
    if get("/api/config").json() != config or get("/api/projects").json() != projects:
        raise TestFailure("A refused upload changed the project")


def test_upload_epub_drops_markup():
    page = "<html><body><h1>Гла\u00adва 1</h1><p>Ветер\r\nсти\u00adх.</p></body></html>"
    r = upload_text(f"{TEST_PREFIX}markup.epub", epub_book(["a.html"], {"OEBPS/a.html": page}))
    assert_status(r, 200)
    path = r.json()["path"]
    if not os.path.exists(path):
        return  # server on another machine: the saved file cannot be read here
    with open(path, encoding="utf-8") as f:
        saved = f.read()
    if saved != "Глава 1\nВетер\nстих.":
        raise TestFailure(f"Markup or broken lines in the uploaded text: {saved!r}")


def line_url(index, action=""):
    """The address of a request about the line at this position, which names it by its uid."""
    return f"/api/chunks/{get('/api/chunks').json()[index]['uid']}{action}"


def upload_text(name, content):
    return post("/api/upload", files={"file": (name, io.BytesIO(content), "text/plain")})


def current_source_id():
    return get("/api/config").json().get("source_id")


def test_upload_returns_source_id():
    r = upload_text(f"{TEST_PREFIX}source.txt", b"A book with a content id.")
    assert_status(r, 200)
    source = r.json().get("source_id")
    if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{16}", source):
        raise TestFailure(f"source_id should be 16 hex characters, got {source!r}")
    if current_source_id() != source:
        raise TestFailure(f"Config names source {current_source_id()!r}, the upload returned {source!r}")


def test_upload_same_name_new_text_gets_new_source():
    uploads = []
    for content in (b"The first text.", b"The second text."):
        r = upload_text(f"{TEST_PREFIX}same.txt", content)
        assert_status(r, 200)
        uploads.append(r.json())
    first, second = uploads
    if first["source_id"] == second["source_id"] or first["path"] == second["path"]:
        raise TestFailure(f"Different texts share a source: {first} and {second}")
    if shared["local"]:
        with open(first["path"], "rb") as f:
            if f.read() != b"The first text.":
                raise TestFailure("The second upload overwrote the first book")


def test_upload_backs_up_only_for_another_book():
    first = upload_text(f"{TEST_PREFIX}first.txt", b"The current book.")
    assert_status(first, 200)
    again = upload_text(f"{TEST_PREFIX}again.txt", b"The current book.")
    assert_status(again, 200)
    if again.json().get("backup", "<missing>") is not None:
        raise TestFailure(f"The same text needs no backup, got {again.json()}")
    other = upload_text(f"{TEST_PREFIX}other.txt", b"Another book.")
    assert_status(other, 200)
    backup = other.json().get("backup")
    listed = next((p for p in get("/api/projects").json() if p["name"] == backup), None)
    if not listed or listed["source_name"] != f"{TEST_PREFIX}again.txt":
        raise TestFailure(f"Expected a backup with the previous book, got {backup!r}: {listed}")


def test_upload_of_another_book_clears_the_voices():
    require_local()
    path = settings_files()["voice_config.json"]
    owner, alias = f"{TEST_PREFIX}owner", f"{TEST_PREFIX}alias"

    def upload(content):
        return upload_text(f"{TEST_PREFIX}aliases.txt", content)

    def saved():
        return {name: voice for name, voice in json.loads(read(path)).items() if name in (owner, alias)}
    assert_status(upload(b"A book with aliases."), 200)
    voices = {owner: RYAN, alias: {"alias_of": owner}}
    assert_status(post_voices(voices), 200)
    assert_status(upload(b"A book with aliases."), 200)
    if saved() != voices:
        raise TestFailure(f"Uploading the same book changed the voices: {saved()}")
    before, projects = current_source_id(), get("/api/projects").json()
    with damaged_file(path):
        r = upload(b"The next book.")
        assert_status(r, 409, "another book with damaged voices")
        if r.json().get("file") != "voice_config.json" or read(path) != b"{broken":
            raise TestFailure(f"Unexpected refusal: {r.text}")
    if current_source_id() != before or get("/api/projects").json() != projects:
        raise TestFailure("A refused upload changed the project")
    r = upload(b"The next book.")
    assert_status(r, 200)
    if json.loads(read(path)) != {} or r.json()["voice_revision"] != with_voices()["voice_revision"]:
        raise TestFailure(f"The voices of the book before are still there: {saved()}, {r.text}")
    backup = os.path.join(shared["data_dir"], "projects", r.json()["backup"], "files", "voice_config.json")
    if {name: json.loads(read(backup)).get(name) for name in voices} != voices:
        raise TestFailure("The backup lacks the voices")


def test_upload_cyrillic_name():
    r = upload_text(f"{TEST_PREFIX}книга.txt", "Глава первая.".encode("utf-8"))
    assert_status(r, 200)
    if r.json()["filename"] != f"{TEST_PREFIX}книга.txt":
        raise TestFailure(f"Unexpected filename: {r.json()['filename']}")


def test_failed_upload_keeps_current_source():
    before = current_source_id()
    if not before:
        raise TestFailure("Expected a current book")
    assert_status(upload_text(f"{TEST_PREFIX}broken.epub", b"not a zip"), 400)
    assert_status(upload_text(f"{TEST_PREFIX}folder/", b"No file name."), 400)
    if current_source_id() != before:
        raise TestFailure(f"A failed upload changed the current source: {before} -> {current_source_id()}")
    if shared["local"]:
        left = os.listdir(os.path.join(shared["data_dir"], "uploads", ".incoming"))
        if left:
            raise TestFailure(f"A failed upload left files behind: {left}")


# ── Section: Project setup ──────────────────────────────────

def test_upload_book():
    content = b"Chapter One\n\nIt was a dark and stormy night.\n\nThe rain fell.\n\n***\n\nThe end."
    files = {"file": (f"{TEST_PREFIX}book.txt", io.BytesIO(content), "text/plain")}
    assert_status(post("/api/upload", files=files), 200)
    current = get("/api/config").json().get("current_file")
    if current != f"{TEST_PREFIX}book.txt":
        raise TestFailure(f"Expected the uploaded book as current_file, got {current!r}")


def test_generate_script_single_speaker():
    r = post("/api/generate_script", json={
        "source_id": current_source_id(),
        "single_speaker": True,
        "only_failed": False,
        "speaker_name": "Narrator",
        "instruct": "Neutral narration."
    })
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "started":
        raise TestFailure(f"Expected status=started, got {data}")
    job = ended_job(r)
    if job["kind"] != "script" or job["outputs"] != {"script_written": True}:
        raise TestFailure(f"Unexpected job of a script generation: {job}")
    status = get("/api/status/script").json()
    if (status["job_id"], status["state"], status["running"]) != (job["id"], "succeeded", False):
        raise TestFailure(f"The status of the task is not that of its job: {status}")
    ended = post(f"/api/jobs/{job['id']}/cancel", json={})
    assert_status(ended, 200)
    if ended.json() != {"status": "ended", "job_id": job["id"], "state": "succeeded"}:
        raise TestFailure(f"A job that has ended was cancelled: {ended.json()}")
    r = get("/api/chunks")
    assert_status(r, 200)
    if not r.json():
        raise TestFailure("No chunks after script generation")


def test_generate_script_rejects_stale_source():
    before, projects = get("/api/status/script").json()["logs"], get("/api/projects").json()
    r = post("/api/generate_script", json={"source_id": "0" * 16, "single_speaker": True, "only_failed": False})
    assert_status(r, 409)
    if get("/api/status/script").json()["logs"] != before:
        raise TestFailure("A refused generation must not start a task")
    if get("/api/projects").json() != projects:
        raise TestFailure("A refused generation must not save a backup")


def test_generate_script_requires_source_id():
    assert_status(post("/api/generate_script", json={"only_failed": False}), 422)


def test_generate_script_requires_only_failed():
    """A new script replaces every line, so the request must say that it wants one."""
    source = {"source_id": current_source_id()}
    for body in (source, {**source, "single_speaker": True}, {**source, "single_speaker": True, "only_failed": True}):
        r = post("/api/generate_script", json=body)
        assert_status(r, 422, str(body))
        if "only_failed" not in r.text:
            raise TestFailure(f"The reply to {body} does not name only_failed: {r.text}")


ONE_NARRATOR = "This book has one narrator: convert it to a multi-voice book first."
MULTI_VOICE_WORK = (("/api/review_script", {}), ("/api/review_script_contextual", {}), ("/api/generate_personas", {}),
                    ("/api/generate_personas", {"advanced": True, "discovery_only": True}))


def generate_with_one_narrator(name):
    ended_job(post("/api/generate_script", json={"source_id": current_source_id(), "single_speaker": True,
                                                 "only_failed": False, "speaker_name": name}))


def require_one_narrator(name):
    """The project has the narrator `name`, and nothing for many voices starts or changes its files."""
    narration = get("/api/project/status").json()["narration"]
    if narration != {"mode": "single", "narrator": name}:
        raise TestFailure(f"Expected the narrator {name!r}, got {narration}")
    lines, projects = get("/api/chunks").json(), get("/api/projects").json()
    files = project_files(shared["data_dir"]) if shared["local"] else None
    for endpoint, body in MULTI_VOICE_WORK:
        r = post(endpoint, json=body)
        assert_status(r, 409, endpoint)
        if r.json()["detail"] != ONE_NARRATOR:
            raise TestFailure(f"{endpoint}: unexpected reason: {r.json()}")
    if get("/api/chunks").json() != lines or get("/api/projects").json() != projects \
            or (files is not None and project_files(shared["data_dir"]) != files):
        raise TestFailure("Refused work changed the project")
    if {line["speaker"] for line in lines if line.get("text")} != {name}:
        raise TestFailure(f"Not every line is {name}'s: {lines}")
    if (checks := get("/api/speaker_checks").json()) != {"available": True, "flags": []}:
        raise TestFailure(f"The lines of one narrator got speaker checks: {checks}")


def test_single_narrator_book_refuses_review_and_personas():
    require_one_narrator("Narrator")


def test_narrator_name_case():
    generate_with_one_narrator(" narrator ")
    require_one_narrator("narrator")


def test_conversion_needs_a_known_mode():
    for body in ({}, {"mode": "single"}, {"mode": "many"}):
        assert_status(post("/api/project/narration", json=body), 422)


def test_conversion_allows_review():
    assert_status(post_voices({"narrator": RYAN}), 200)
    lines = get("/api/chunks").json()
    r = post("/api/project/narration", json={"mode": "multi"})
    assert_status(r, 200)
    narration = {"mode": "multi", "narrator": "narrator", "unreviewed": True}
    listed = listed_project(r.json()["backup"])
    if r.json()["narration"] != narration or not listed or listed["reason"] != "before every character got a voice":
        raise TestFailure(f"Unexpected answer: {r.json()}, its backup: {listed}")
    if get("/api/project/status").json()["narration"] != narration or get("/api/chunks").json() != lines:
        raise TestFailure("The conversion must change the mode and no line")
    if not get("/api/speaker_checks").json()["flags"]:
        raise TestFailure("The lines of the former narrator got no speaker checks")
    # The review gives narration the label NARRATOR, which has the narrator's voice now.
    assert_status(post(line_url(0), json={"speaker": "NARRATOR"}), 200)
    routes = get("/api/routes").json()
    assert_status(post(line_url(0), json={"speaker": lines[0]["speaker"]}), 200)
    if routes["NARRATOR"] != routes["narrator"] or "engine" not in routes["NARRATOR"]:
        raise TestFailure(f"NARRATOR did not get the narrator's voice: {routes}")

    llm = get("/api/config").json()["llm"]
    with answering_server(400, "application/json", b'{"error": {"message": "no model here"}}') as (url, asked):
        assert_status(post("/api/config", json={"llm": {"base_url": f"{url}/v1"}}), 200)
        try:
            job = ended_job(post("/api/review_script"), "failed")
        finally:
            assert_status(post("/api/config", json={"llm": llm}), 200)
    logs = job["logs"]
    if job["outputs"] != {"script_written": False}:
        raise TestFailure(f"Unexpected outputs of a review without an LLM: {job['outputs']}")
    if "/v1/chat/completions" not in asked or not any("Using the book passages of" in line for line in logs):
        raise TestFailure(f"The review did not come to its first batch: {logs[-10:]}")
    if [line["text"] for line in get("/api/chunks").json()] != [line["text"] for line in lines]:
        raise TestFailure("A review without an LLM changed the text")


# ── Section 4: Annotated Script ─────────────────────────────

def test_get_annotated_script():
    r = get("/api/annotated_script")
    if r.status_code == 404:
        shared["has_script"] = False
        return  # acceptable — no script loaded
    assert_status(r, 200)
    data = r.json()
    if not isinstance(data, list):
        raise TestFailure(f"Expected list, got {type(data).__name__}")
    shared["has_script"] = True


# ── Section 6: Voices ───────────────────────────────────────

def test_get_voices():
    r = get("/api/voices")
    assert_status(r, 200)
    data = r.json()
    if not isinstance(data, list):
        raise TestFailure(f"Expected list, got {type(data).__name__}")
    # CLAUDE CODE: The voice cards are the speakers of the Editor's lines.
    chunks = get("/api/chunks").json()
    if isinstance(chunks, list) and chunks:
        speakers = {(c.get("speaker") or "").strip() for c in chunks} - {""}
        names = {v["name"] for v in data}
        if names != speakers:
            raise TestFailure(f"Voices differ from the Editor's speakers: only voices {sorted(names - speakers)}, "
                              f"only Editor {sorted(speakers - names)}")


def test_save_voice_config():
    r = post_voices({
        f"{TEST_PREFIX}voice": {
            "type": "custom",
            "voice": "Ryan",
            "character_style": "",
            "seed": -1
        }
    })
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "saved":
        raise TestFailure(f"Expected status=saved, got {data}")


RYAN = {"type": "custom", "voice": "Ryan"}


def test_save_with_a_stale_revision_409():
    before = with_voices()["voice_revision"]
    name = f"{TEST_PREFIX}stale"
    r = post_voices({name: RYAN})
    assert_status(r, 200)
    if r.json()["revision"] != with_voices()["voice_revision"] or r.json()["voices"] != {name: RYAN}:
        raise TestFailure(f"The reply does not have the saved voices: {r.text}")
    voices = {name: {**RYAN, "voice": "Aiden"}}
    r = post("/api/save_voice_config", json={"revision": before, "voices": voices})
    assert_status(r, 409)
    if r.json().get("voices_changed") is not True or with_voices()["voice_revision"] == before:
        raise TestFailure(f"Unexpected refusal: {r.text}")
    assert_status(post("/api/save_voice_config", json=voices), 422, "a save that names no revision")
    assert_status(post_voices({name: {"voice": None}}), 200)


def test_opening_voices_writes_nothing():
    require_local()
    path = settings_files()["voice_config.json"]
    before = read(path)
    for _ in range(2):
        assert_status(get("/api/voices"), 200)
    if read(path) != before:
        raise TestFailure("Reading the voices changed them")


def test_render_with_a_stale_voice_revision_is_refused():
    require_chunks()
    save_voices(RYAN)
    stale = with_lines([0])
    speaker = get("/api/chunks").json()[0]["speaker"]
    try:
        assert_status(post_voices({speaker: {**RYAN, "voice": "Aiden"}}), 200)
        for endpoint in (line_url(0, "/generate"), "/api/generate_batch", "/api/generate_batch_fast"):
            r = post(endpoint, json=stale)
            assert_status(r, 409, endpoint)
            if r.json() != {"detail": "The voices changed: wait for the save and try again.", "voices_changed": True}:
                raise TestFailure(f"{endpoint}: unexpected refusal: {r.text}")
            without = {name: value for name, value in stale.items() if name != "voice_revision"}
            assert_status(post(endpoint, json=without), 422, f"{endpoint} without the revision")
        if get("/api/status/audio").json()["running"]:
            raise TestFailure("A refused render started a task")
    finally:
        save_voices(RYAN)


def test_save_voice_config_needs_a_speaker_name():
    r = post_voices({"  ": {"type": "custom"}})
    assert_status(r, 422)
    if "speaker name" not in r.text:
        raise TestFailure(f"The refusal does not say that a name is missing: {r.text}")


def test_alias_cycle_and_unknown_target_422():
    a, b, c = (f"{TEST_PREFIX}alias_{name}" for name in "abc")
    assert_status(post_voices({a: RYAN, b: {"alias_of": a}, c: {"type": "custom"}}), 200)
    try:
        for voices, speaker, reason in (({b: {"alias_of": f"{TEST_PREFIX}nobody"}}, b, f"no speaker {TEST_PREFIX}nobody"),
                                        ({a: {"alias_of": b}}, a, "circle"),
                                        ({b: {"alias_of": c}, a: RYAN}, b, f"{c} has no voice")):
            r = post_voices(voices)
            assert_status(r, 422, f"{voices}")
            if not r.json()["detail"].startswith(f"{speaker}: ") or reason not in r.json()["detail"]:
                raise TestFailure(f"The refusal does not name the speaker and the reason: {r.text}")
        assert_status(post_voices({c: {"alias_of": b}}), 200, "a chain that ends at a voice")
    finally:
        assert_status(post_voices({s: {"alias_of": None} for s in (a, b, c)}), 200)


def test_voices_list_similar_speakers():
    require_chunks()
    before = [chunk["speaker"] for chunk in get("/api/chunks").json()[:2]]
    try:
        for index, speaker in enumerate(("XYLOPHA", "MRS. XYLOPHA")):
            assert_status(post(line_url(index), json={"speaker": speaker}), 200)
        assert_status(post_voices({"XYLOPHA": RYAN, "MRS. XYLOPHA": {"type": "custom"}}), 200)
        voices = {v["name"]: (v["similar"], v["has_voice"]) for v in get("/api/voices").json()}
        if (voices["XYLOPHA"], voices["MRS. XYLOPHA"]) != ((["MRS. XYLOPHA"], True), ([], False)):
            raise TestFailure(f"Unexpected similar speakers or voices: {voices}")
    finally:
        for index, speaker in enumerate(before):
            post(line_url(index), json={"speaker": speaker})


def save_voices(voice):
    """Give every speaker of the Editor's lines this voice."""
    assert_status(post_voices({v["name"]: voice for v in get("/api/voices").json()}), 200)


def test_ref_check_unknown_voice_404():
    r = post(f"/api/voices/{TEST_PREFIX}no_such_voice/ref_check", json={"take": 0, "use": "script", "ref_audio": "a.wav"})
    assert_status(r, 404)


def test_ref_check_without_open_check_400():
    # The voice saved by test_save_voice_config has no text check to fix.
    r = post(f"/api/voices/{TEST_PREFIX}voice/ref_check", json={"take": 0, "use": "script", "ref_audio": "a.wav"})
    assert_status(r, 400)


def test_ref_check_rejects_unknown_text_choice():
    r = post(f"/api/voices/{TEST_PREFIX}voice/ref_check", json={"take": 0, "use": "llm", "ref_audio": "a.wav"})
    assert_status(r, 422)


def test_ref_check_of_another_clip_is_refused():
    """The Fix window was opened with another check than the voice has now; without its clip nothing is applied."""
    require_local()
    path = os.path.join(shared["data_dir"], "voice_config.json")
    before = read(path)
    take = {"audio": "designed_voices/takes/x.wav", "match": 0.5, "heard": "Hm.", "text": "Hello."}
    voice = {"type": "clone", "ref_audio": "designed_voices/x.wav", "ref_text": "Hello.",
             "ref_check": {"ref_audio": "designed_voices/x.wav", "takes": [take]}}
    url = f"/api/voices/{TEST_PREFIX}voice/ref_check"
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({f"{TEST_PREFIX}voice": voice}, f)
        assert_status(post(url, json={"take": 0, "use": "script"}), 422)
        r = post(url, json={"take": 0, "use": "script", "ref_audio": "designed_voices/old.wav"})
        assert_status(r, 409)
        if r.json().get("voices_changed") is not True or json.loads(read(path)) != {f"{TEST_PREFIX}voice": voice}:
            raise TestFailure(f"A refused fix must change nothing: {r.text}, {read(path)}")
    finally:
        with open(path, "wb") as f:
            f.write(before)


def test_generate_personas_rejects_unknown_speakers():
    # CLAUDE CODE: Rejected before the run starts, so no persona generation begins.
    r = post("/api/generate_personas", json={"speakers": [f"{TEST_PREFIX}no_such_speaker"]})
    assert_status(r, 400)
    if "no_such_speaker" not in r.text:
        raise TestFailure(f"Expected the unknown speaker in the error, got {r.text}")


def test_generate_personas_discovery_only_needs_advanced():
    # CLAUDE CODE: Rejected before the run starts, so no persona generation begins.
    r = post("/api/generate_personas", json={"discovery_only": True})
    assert_status(r, 400)
    if "advanced" not in r.text:
        raise TestFailure(f"Expected the reason in the error, got {r.text}")


def test_generate_personas_compile_only_needs_advanced_alone():
    # CLAUDE CODE: Rejected before the run starts, so no persona generation begins.
    for payload, reason in (({"compile_only": True}, "advanced"), ({"design_only": True}, "advanced"),
                            ({"advanced": True, "discovery_only": True, "compile_only": True}, "either"),
                            ({"advanced": True, "design_only": True, "compile_only": True}, "either"),
                            ({"new_only": True, "speakers": ["A"]}, "use either new_only or speakers")):
        r = post("/api/generate_personas", json=payload)
        assert_status(r, 400)
        if reason not in r.text:
            raise TestFailure(f"Expected '{reason}' in the error, got {r.text}")


def test_personas_status():
    r = get("/api/personas/status")
    assert_status(r, 200)
    # CLAUDE CODE: A run needs no LLM when every speaker has a voice.
    voices = get("/api/voices").json()
    voiced = bool(voices) and all(v["has_voice"] and not v["problems"] for v in voices)
    if r.json() != {"stage": "none", "speakers": [], "lines_current": False, "compile_current": voiced}:
        raise TestFailure(f"Expected no persona run, got {r.text}")
    assert_status(get("/api/personas/status?new_only=true"), 200)
    assert_status(get("/api/personas/status?new_only=perhaps"), 422)


# ── Section 7: Chunks ───────────────────────────────────────

def test_get_chunks():
    r = get("/api/chunks")
    assert_status(r, 200)
    data = r.json()
    if not isinstance(data, list):
        raise TestFailure(f"Expected list, got {type(data).__name__}")
    shared["has_chunks"] = len(data) > 0
    if [row for row in data if not isinstance(row.get("check_blocks"), bool)]:
        raise TestFailure("A line does not say whether its check keeps its clip out of a final (check_blocks)")
    if data:
        shared["chunk0_original"] = {
            "text": data[0].get("text", ""),
            "instruct": data[0].get("instruct", ""),
            "speaker": data[0].get("speaker", ""),
        }
        shared["chunk0_speaker_ok"] = bool(data[0].get("speaker_ok"))
        shared["chunk0_status"] = data[0].get("status")


def test_update_chunk():
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")

    r = post(line_url(0), json={
        "text": f"{TEST_PREFIX}updated_text",
        "instruct": f"{TEST_PREFIX}instruct"
    })
    assert_status(r, 200)
    data = r.json()
    if data.get("text") != f"{TEST_PREFIX}updated_text":
        raise TestFailure(f"Chunk text not updated: {data.get('text')}")

    # Restore original
    orig = shared.get("chunk0_original", {})
    restored = post(line_url(0), json=orig).json()
    # CLAUDE CODE: Changing the text cleared the line's "speaker is fine" mark.
    if shared.get("chunk0_speaker_ok"):
        post(line_url(0, "/speaker_ok"), json={"ok": True})
    # Undoing the edit gives the line its clip back.
    if shared.get("chunk0_status") == "done" and restored.get("status") != "done":
        raise TestFailure(f"Line 0 is {restored.get('status')!r} after its edit was undone, was 'done'")


def test_get_chunks_not_modified():
    """CLAUDE CODE: A poll that sends the list's ETag gets 304 until the list changes."""
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")
    r = get("/api/chunks")
    assert_status(r, 200)
    etag = r.headers.get("ETag")
    if not etag:
        raise TestFailure("GET /api/chunks sent no ETag")
    original_pause = r.json()[0].get("pause_after")
    assert_status(get("/api/chunks", headers={"If-None-Match": etag}), 304)

    assert_status(post(line_url(0), json={"pause_after": 1234}), 200)
    try:
        r = get("/api/chunks", headers={"If-None-Match": etag})
        assert_status(r, 200)
        if r.json()[0].get("pause_after") != 1234 or r.headers.get("ETag") == etag:
            raise TestFailure("A changed line did not give a new list and ETag")
    finally:
        post(line_url(0), json={"pause_after": original_pause})


def test_get_chunks_changes_since():
    """CLAUDE CODE: since=<X-Chunks-Version> gets only the rows that changed; an unknown
    version gets the whole list."""
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")
    r = get("/api/chunks")
    assert_status(r, 200)
    version = r.headers.get("X-Chunks-Version")
    if not version:
        raise TestFailure("GET /api/chunks sent no X-Chunks-Version")
    first = r.json()[0]
    if not isinstance(get("/api/chunks", params={"since": "unknown"}).json(), list):
        raise TestFailure("An unknown since= did not get the whole list")

    assert_status(post(line_url(0), json={"pause_after": 4321}), 200)
    try:
        changes = get("/api/chunks", params={"since": version}).json()
        if not isinstance(changes, dict) or changes.get("since") != version or changes.get("order") is not None:
            raise TestFailure(f"since= did not get the changes of an unchanged order: {str(changes)[:200]}")
        row = next((c for c in changes["rows"] if c.get("uid") == first.get("uid")), None)
        if not row or row.get("pause_after") != 4321:
            raise TestFailure("The changed line is not among the rows sent")
    finally:
        post(line_url(0), json={"pause_after": first.get("pause_after")})


def test_unreadable_chunks_gives_409():
    """CLAUDE CODE: A damaged chunks.json is reported, not rebuilt from the script."""
    if not shared["local"]:
        raise TestFailure("SKIP: the server's files are not on this machine")
    path = os.path.join(shared["data_dir"], "chunks.json")
    if not os.path.exists(path):
        raise TestFailure("SKIP: no chunks available")
    with open(path, "rb") as f:
        original = f.read()
    try:
        with open(path, "wb") as f:
            f.write(b"{broken")
        r = get("/api/chunks")
        assert_status(r, 409)
        if r.json().get("file") != "chunks.json":
            raise TestFailure(f"The error does not name chunks.json: {r.text}")
    finally:
        with open(path, "wb") as f:
            f.write(original)


@contextlib.contextmanager
def damaged_file(path):
    """`path` with content that does not parse; its bytes come back at the end."""
    with open(path, "rb") as f:
        original = f.read()
    try:
        with open(path, "wb") as f:
            f.write(b"{broken")
        yield
    finally:
        with open(path, "wb") as f:
            f.write(original)


def settings_files():
    """{name: path} of config.json and voice_config.json."""
    return {"config.json": shared["config_path"],
            "voice_config.json": os.path.join(shared["data_dir"], "voice_config.json")}


def read(path):
    with open(path, "rb") as f:
        return f.read()


def write_wav(path):
    import numpy as np
    import soundfile as sf
    sf.write(path, np.full(2400, 1000, dtype=np.int16), 24000)


def render_without_tts(data_dir, indices=None, checked=True):
    """CLAUDE CODE: Leaves lines of the data root (all without `indices`) as a render leaves them: their clips have
    passed their check, or with checked=False nobody heard them (the checks were off)."""
    import config_store
    import project
    chunks_path = os.path.join(data_dir, "chunks.json")
    chunks, voices = (json.loads(read(os.path.join(data_dir, name))) for name in ("chunks.json", "voice_config.json"))
    config = config_store.effective(os.path.join(data_dir, "config.json"))
    os.makedirs(os.path.join(data_dir, "voicelines"), exist_ok=True)
    for chunk in chunks if indices is None else [chunks[i] for i in indices]:
        path = f"voicelines/{TEST_PREFIX}{chunk['uid']}.wav"
        write_wav(os.path.join(data_dir, path))
        with mock.patch.dict(os.environ, {paths.DATA_DIR_ENV: data_dir}):   # where the reference clips are
            signature = project._LineRoutes(voices, config).signature(chunk)
        take = uuid.uuid4().hex[:12]
        check = project.new_check("passed", take) if checked else project.new_check("unverified", take, project.CHECKS_OFF)
        chunk.update(status="done", audio_path=path, check=check, clip_version=take, render_sig=signature,
                     clip_bytes=os.path.getsize(os.path.join(data_dir, path)))
    with open(chunks_path, "w", encoding="utf-8") as f:
        json.dump(chunks, f, ensure_ascii=False)
    return chunks


def test_damaged_settings_keep_rendered_lines():
    """CLAUDE CODE: A damaged settings file must not make rendered lines pending, or be saved over."""
    require_chunks()
    require_local()
    chunks_path = os.path.join(shared["data_dir"], "chunks.json")
    original, config = read(chunks_path), get("/api/config").json()
    body = {key: config.get(key) for key in ("llm", "tts", "prompts", "generation", "models")}
    voice = {f"{TEST_PREFIX}voice": {"type": "custom"}}
    save_voices(RYAN)
    try:
        chunks = render_without_tts(shared["data_dir"])
        rendered = read(chunks_path)

        def require_all_done(when):
            statuses = {c["status"] for c in get("/api/chunks").json()}
            if statuses != {"done"} or read(chunks_path) != rendered:
                raise TestFailure(f"The rendered lines changed {when}: {statuses}")

        require_all_done("before any damage")
        for name, path in settings_files().items():
            with damaged_file(path):
                requests_ = {"/api/chunks": lambda: get("/api/chunks"),
                             "/api/config": lambda: post("/api/config", json=body),
                             "/api/config/impact": lambda: post("/api/config/impact", json=body)}
                if name == "voice_config.json":
                    requests_ = {"/api/chunks": requests_["/api/chunks"], "/api/voices": lambda: get("/api/voices"),
                                 "/api/save_voice_config": lambda: post_voices(voice)}
                for endpoint, request in requests_.items():
                    r = request()
                    assert_status(r, 409, f"{endpoint} with a damaged {name}")
                    if r.json().get("file") != name or "delete" in r.json()["detail"]:
                        raise TestFailure(f"{endpoint}: unexpected error for {name}: {r.text}")
                status = get("/api/project/status").json()
                if name not in (status["error"] or "") or status["lines"] != len(chunks):
                    raise TestFailure(f"The status does not name the damaged {name}: {status}")
                if read(path) != b"{broken" or read(chunks_path) != rendered:
                    raise TestFailure(f"A refused request with a damaged {name} wrote a file")
            require_all_done(f"after {name} was repaired")
    finally:
        with open(chunks_path, "wb") as f:
            f.write(original)


def test_work_needs_readable_settings():
    require_chunks()
    require_local()
    projects = get("/api/projects").json()
    work = [("/api/generate_script", {"json": {"source_id": current_source_id(), "single_speaker": True,
                                               "only_failed": False}}),
            ("/api/review_script", {}),
            ("/api/review_script_contextual", {"json": {}}),
            ("/api/generate_personas", {"json": {}}),
            (line_url(0, "/generate"), {"json": with_voices()}),
            ("/api/generate_batch", {"json": with_lines([])}),
            ("/api/generate_batch_fast", {"json": with_lines([])}),
            ("/api/check_clips", {"json": {"uids": []}})]
    for name, path in settings_files().items():
        with damaged_file(path):
            for endpoint, body in work:
                r = post(endpoint, **body)
                assert_status(r, 409, f"{endpoint} with a damaged {name}")
                if r.json().get("file") != name:
                    raise TestFailure(f"{endpoint}: the error does not name {name}: {r.text}")
    if get("/api/projects").json() != projects:
        raise TestFailure("Refused work must not save a backup")


def test_update_chunk_pause_after():
    """Setting pause_after on a chunk persists and does not reset status."""
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")

    # Read current chunk 0 status
    r = get("/api/chunks")
    assert_status(r, 200)
    original_status = r.json()[0].get("status")

    # Set pause_after
    r = post(line_url(0), json={"pause_after": 3000})
    assert_status(r, 200)
    data = r.json()
    if data.get("pause_after") != 3000:
        raise TestFailure(f"pause_after not set: {data.get('pause_after')}")

    # Verify status was NOT reset (pause_after is merge-time only)
    if data.get("status") != original_status:
        raise TestFailure(
            f"Status changed from '{original_status}' to '{data.get('status')}' "
            f"— pause_after should not reset status"
        )

    # Read back via GET to confirm persistence
    r = get("/api/chunks")
    assert_status(r, 200)
    chunk0 = r.json()[0]
    if chunk0.get("pause_after") != 3000:
        raise TestFailure(f"pause_after not persisted on read-back: {chunk0.get('pause_after')}")

    # Clear pause_after by sending null
    r = post(line_url(0), json={"pause_after": None})
    assert_status(r, 200)
    data = r.json()
    if data.get("pause_after") is not None:
        raise TestFailure(f"pause_after not cleared: {data.get('pause_after')}")

    # Verify key is removed from JSON (not just set to null)
    r = get("/api/chunks")
    assert_status(r, 200)
    chunk0 = r.json()[0]
    if "pause_after" in chunk0:
        raise TestFailure(f"pause_after key should be removed after clearing, got: {chunk0.get('pause_after')}")


def test_update_chunk_pause_after_zero():
    """pause_after=0 is a valid override (no silence)."""
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")

    r = post(line_url(0), json={"pause_after": 0})
    assert_status(r, 200)
    data = r.json()
    if data.get("pause_after") != 0:
        raise TestFailure(f"pause_after=0 not set correctly: {data.get('pause_after')}")

    # Clean up
    post(line_url(0), json={"pause_after": None})


def test_update_chunk_pause_after_negative():
    """Negative pause_after should be clamped to 0."""
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")

    r = post(line_url(0), json={"pause_after": -500})
    assert_status(r, 200)
    data = r.json()
    if data.get("pause_after") != 0:
        raise TestFailure(f"Negative pause_after should clamp to 0, got: {data.get('pause_after')}")

    # Clean up
    post(line_url(0), json={"pause_after": None})


def test_requests_about_a_line_that_is_gone():
    """All of them answer 409 with the same reason and change nothing."""
    require_chunks()
    assert_status(post(line_url(0, "/insert")), 200)
    gone = line_url(1)
    uid = delete(gone).json()["deleted"]["uid"]
    before = get("/api/chunks").json()
    replies = {"edit": post(gone, json={"text": "nope"}), "delete": delete(gone), "insert": post(f"{gone}/insert"),
               "render": post(f"{gone}/generate", json=with_voices()), "review": get(f"{gone}/check_review"),
               "accept": post("/api/chunks/accept", json={"takes": {uid: {"take": "x", "state": "unverified"}}, "note": "x"}),
               "speaker ok": post(f"{gone}/speaker_ok", json={"ok": True}),
               "restore": post("/api/chunks/restore", json={"chunk": {"text": "nope"}, "after_uid": uid}),
               "restore the first line": post("/api/chunks/restore", json={"chunk": {"text": "nope"}, "after_uid": None,
                                                                           "before_uid": uid}),
               "relabel": post("/api/speakers/relabel", json={"old": get("/api/chunks").json()[0]["speaker"], "new": "nope",
                                                              "uids": [get("/api/chunks").json()[0]["uid"], uid]})}
    for name, r in replies.items():
        assert_status(r, 409, name)
        if r.json() != replies["edit"].json() or r.json()["line_gone"] is not True \
                or "no longer in the script" not in r.json()["detail"]:
            raise TestFailure(f"{name}: unexpected refusal: {r.text}")
    if get("/api/chunks").json() != before:
        raise TestFailure("A refused request changed the lines")


def test_speaker_checks():
    r = get("/api/speaker_checks")
    assert_status(r, 200)
    data = r.json()
    if not isinstance(data.get("available"), bool) or not isinstance(data.get("flags"), list):
        raise TestFailure(f"Expected available (bool) and flags (list), got {data}")
    for flag in data["flags"][:20]:
        for key in ("uid", "id", "kind", "reason", "speaker", "parts", "paragraph_speakers"):
            assert_key(flag, key)


def test_review_changes():
    r = get("/api/script/review_changes")
    assert_status(r, 200)
    speakers = r.json().get("speakers")
    if not isinstance(speakers, dict) or not all(isinstance(label, str) for label in speakers.values()):
        raise TestFailure(f"Expected speakers as {{uid: label}}, got {r.json()}")


def test_speaker_checks_read_the_guide_of_the_book():
    require_chunks()
    require_local()
    path = os.path.join(shared["data_dir"], "character_guide.json")
    speaker = get("/api/chunks").json()[0]["speaker"]

    def hints(source_id):
        """The labels suggested for the first line, while the guide of the book `source_id` has a close one."""
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"source_id": source_id, "guide": [{"label": "XYLOPHA"}]}, f)
        r = get("/api/speaker_checks")
        assert_status(r, 200)
        return [flag["speaker"] for flag in r.json()["flags"] if flag["id"] == 0 and flag["kind"] == "unknown_label"]
    try:
        assert_status(post(line_url(0), json={"speaker": "XYLOPHAN"}), 200)
        for source_id, found in ((current_source_id(), ["XYLOPHA"]), ("0" * 16, [None])):
            if (hinted := hints(source_id)) != found:
                raise TestFailure(f"With the guide of book {source_id}: {hinted}, expected {found}")
        with damaged_file(path):
            r = get("/api/speaker_checks")
            assert_status(r, 409)
            error = get("/api/project/status").json()["error"] or ""
            if r.json().get("file") != "character_guide.json" or "character_guide.json" not in error:
                raise TestFailure(f"The damaged guide is not named: {r.text}, {error}")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"source_id": current_source_id()}, f)
        error = get("/api/project/status").json()["error"] or ""
        assert_status(get("/api/speaker_checks"), 409)
        if "character_guide.json" not in error:
            raise TestFailure(f"A guide without characters is not named: {error}")
    finally:
        if os.path.exists(path):
            os.remove(path)
        post(line_url(0), json={"speaker": speaker})


def test_speaker_ok_round_trip():
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")
    try:
        r = post(line_url(0, "/speaker_ok"), json={"ok": True})
        assert_status(r, 200)
        if r.json().get("speaker_ok") is not True:
            raise TestFailure(f"speaker_ok not set: {r.json()}")
        r = post(line_url(0, "/speaker_ok"), json={"ok": False})
        assert_status(r, 200)
        if "speaker_ok" in r.json():
            raise TestFailure(f"speaker_ok not cleared: {r.json()}")
    finally:
        post(line_url(0, "/speaker_ok"), json={"ok": bool(shared.get("chunk0_speaker_ok"))})


def test_relabel_speaker():
    # A label no line has: nothing changes.
    uids = [line["uid"] for line in get("/api/chunks").json()]
    r = post("/api/speakers/relabel", json={"old": f"{TEST_PREFIX}nobody", "new": f"{TEST_PREFIX}other", "uids": uids})
    assert_status(r, 200)
    if r.json().get("changed") != 0:
        raise TestFailure(f"Expected changed=0, got {r.json()}")
    r = post("/api/speakers/relabel", json={"old": f"{TEST_PREFIX}nobody", "new": " ", "uids": uids})
    assert_status(r, 400, "an empty new label must be rejected")
    r = post("/api/speakers/relabel", json={"old": "A", "new": "B"})
    assert_status(r, 422, "a relabel must name its lines")


def test_labels_have_no_outer_spaces():
    require_chunks()
    speaker, label = get("/api/chunks").json()[0]["speaker"], f"{TEST_PREFIX}label"
    try:
        r = post(line_url(0), json={"speaker": f" {label} "})
        assert_status(r, 200)
        if r.json()["speaker"] != label or label not in get("/api/routes").json():
            raise TestFailure(f"The label was stored as {r.json()['speaker']!r}")
        uids = [line["uid"] for line in get("/api/chunks").json() if line["speaker"] == label]
        r = post("/api/speakers/relabel", json={"old": f"{label} ", "new": f" {speaker} ", "uids": uids})
        assert_status(r, 200)
        if r.json()["changed"] != 1 or get("/api/chunks").json()[0]["speaker"] != speaker:
            raise TestFailure(f"The relabel did not find the line: {r.json()}")
    finally:
        assert_status(post(line_url(0), json={"speaker": speaker}), 200)


def test_line_without_a_checked_clip():
    require_chunks()
    assert_status(get(line_url(0, "/check_review")), 400, "reviewing a clip that was never checked must fail")
    uid = get("/api/chunks").json()[0]["uid"]
    r = post("/api/chunks/accept", json={"takes": {uid: {"take": "x", "state": "unverified"}}, "note": "x"})
    assert_status(r, 409, "accepting a line without a clip must fail")
    if r.json().get("refused") != {uid: "it has no clip"}:
        raise TestFailure(f"The refusal does not name the line: {r.text}")


def seen_takes(chunks):
    """CLAUDE CODE: The `takes` of an accept request for these lines as they are: the take and the check state shown."""
    def state(c):
        check = c.get("check")
        return check["state"] if check and check.get("take") == c.get("clip_version") else "unverified"
    return {c["uid"]: {"take": c.get("clip_version") or "none", "state": state(c)} for c in chunks}


def test_accept_clips():
    """CLAUDE CODE: Clips that nobody checked are accepted many at once, with a note, for the takes that were seen only."""
    require_chunks()
    require_local()
    chunks_path = os.path.join(shared["data_dir"], "chunks.json")
    original = read(chunks_path)
    try:
        save_voices(RYAN)
        chunks = render_without_tts(shared["data_dir"], [0, 1], checked=False)
        uids = [c["uid"] for c in chunks[:2]]
        takes = seen_takes(get("/api/chunks").json()[:2])
        for body in ({"takes": takes}, {"takes": takes, "note": " "}, {"takes": {}, "note": "x"},
                     {"uids": uids, "note": "x"}, {"takes": {uids[0]: {"take": "t"}}, "note": "x"},
                     {"takes": {uids[0]: {"take": "t", "state": "fine"}}, "note": "x"}):
            assert_status(post("/api/chunks/accept", json=body), 422, f"accept with {body}")
        before = read(chunks_path)
        r = post("/api/chunks/accept", json={"takes": {**takes, "gone": {"take": "t", "state": "unverified"}}, "note": "x"})
        assert_status(r, 409, "accepting a line that is gone")
        if r.json().get("line_gone") is not True or read(chunks_path) != before:
            raise TestFailure(f"A refused accept changed the lines: {r.text}")
        r = post("/api/chunks/accept", json={"takes": {**takes, uids[1]: {"take": "an older take", "state": "unverified"}},
                                             "note": "x"})
        assert_status(r, 409, "accepting a take that the line does not have")
        if r.json().get("refused") != {uids[1]: "it has another clip now"} or read(chunks_path) != before:
            raise TestFailure(f"A take that nobody saw was accepted, or the lines changed: {r.text}")
        r = post("/api/chunks/accept", json={"takes": takes, "note": f"{TEST_PREFIX}listened"})
        assert_status(r, 200)
        if r.json() != {"accepted": uids, "already": []}:
            raise TestFailure(f"Unexpected reply: {r.json()}")
        shown = get("/api/chunks").json()[:2]
        if [(c["check"]["accepted"]["take"], c["check"]["accepted"]["note"], c["check"]["accepted"]["state"])
                for c in shown] != [(c["clip_version"], f"{TEST_PREFIX}listened", "unverified") for c in shown]:
            raise TestFailure(f"The acceptance is not that of the takes: {[c['check'] for c in shown]}")
        if post("/api/chunks/accept", json={"takes": takes, "note": "x"}).json() != {"accepted": [], "already": uids}:
            raise TestFailure("Accepting again changed something")
        url, take = f"/api/chunks/{uids[0]}/accept", takes[uids[0]]["take"]
        assert_status(delete(url, json={}), 422, "taking back without a take")
        r = delete(url, json={"take": "an older take"})
        assert_status(r, 409, "taking back the acceptance of another take")
        if r.json().get("detail") != "The line has another recording now.":
            raise TestFailure(f"Unexpected refusal: {r.text}")
        r = delete(url, json={"take": take})
        assert_status(r, 200)
        if r.json() != {"state": "unverified"}:
            raise TestFailure(f"Unexpected reply: {r.json()}")
        r = delete(url, json={"take": take})
        assert_status(r, 409, "taking back an acceptance that is not there")
        if r.json().get("detail") != "This recording was not accepted.":
            raise TestFailure(f"Unexpected refusal: {r.text}")
    finally:
        with open(chunks_path, "wb") as f:
            f.write(original)


def test_confirm_hearing_endpoint():
    """CLAUDE CODE: A hearing of an identifier that a check was uncertain about is confirmed for the book: every line
    of the identifier heard that way passes, from its stored transcript. Only such a line can confirm one, and only a
    line that passed by it takes it back."""
    require_chunks()
    require_local()
    chunks_path = os.path.join(shared["data_dir"], "chunks.json")
    variants = os.path.join(shared["data_dir"], "recognition_variants.json")
    original = read(chunks_path)
    code, heard = "AL-141-0-CVI-55-(0023)", "Al stosh turok one oh CVI fifty five oh oh twenty three"
    try:
        save_voices(RYAN)
        chunks = json.loads(original)
        for n, text in enumerate((f"Then {code} stopped.", f"And {code} left.")):
            chunks[n]["text"] = text
        with open(chunks_path, "w", encoding="utf-8") as f:
            json.dump(chunks, f, ensure_ascii=False)
        chunks = render_without_tts(shared["data_dir"], [0, 1])
        for chunk in chunks[:2]:
            words = chunk["text"].split()
            chunk["check"].update(state="uncertain", reason="identifier", at=1, language="English",
                                  policy="whole_line", heard=" ".join([words[0], heard, words[2]]), hearings=2)
        with open(chunks_path, "w", encoding="utf-8") as f:
            json.dump(chunks, f, ensure_ascii=False)
        uids = sorted(c["uid"] for c in chunks[:2])
        review = get(f"/api/chunks/{uids[0]}/check_review").json()
        if (review.get("confirmable") or {}).get("identifier") != code:
            raise TestFailure(f"The review offers no hearing to confirm: {review}")
        take = {uid: next(c["clip_version"] for c in chunks if c["uid"] == uid) for uid in uids}
        seen = {"take": take[uids[0]], **review["confirmable"]}
        for other in ({"take": "another"}, {"identifier": "KR-7"}, {"heard": "care seven"}):
            assert_status(post(f"/api/chunks/{uids[0]}/confirm_hearing", json={**seen, **other}), 409, f"confirming {other}")
        assert_status(post(f"/api/chunks/{uids[0]}/confirm_hearing", json={"take": seen["take"]}), 422)
        if os.path.exists(variants):
            raise TestFailure("A refused hearing was confirmed")
        r = post(f"/api/chunks/{uids[0]}/confirm_hearing", json=seen)
        assert_status(r, 200)
        if sorted(r.json()["passed"]) != uids:
            raise TestFailure(f"Unexpected reply: {r.json()}")
        if [c["check"]["state"] for c in get("/api/chunks").json()[:2]] != ["passed", "passed"]:
            raise TestFailure("The lines heard the same way do not pass")
        assert_status(post(f"/api/chunks/{uids[0]}/confirm_hearing", json=seen), 409, "confirming the hearing of a passed line")
        assert_status(post(line_url(2, "/confirm_hearing"), json=seen), 409, "confirming the hearing of a line without a clip")
        assert_status(delete(f"/api/chunks/{uids[1]}/confirm_hearing", json=seen), 409, "taking back by another take")
        seen["take"] = take[uids[1]]
        r = delete(f"/api/chunks/{uids[1]}/confirm_hearing", json=seen)
        assert_status(r, 200)
        if sorted(r.json()["uncertain"]) != uids or json.loads(read(variants)) != {}:
            raise TestFailure(f"The confirmation was not taken back: {r.json()}")
        assert_status(delete(f"/api/chunks/{uids[1]}/confirm_hearing", json=seen), 409, "taking back a hearing a second time")
    finally:
        with open(chunks_path, "wb") as f:
            f.write(original)
        if os.path.exists(variants):
            os.remove(variants)


def test_batches_name_their_lines_by_uid():
    require_chunks()
    body = with_lines([0])
    uid = body["uids"][0]
    before = get("/api/chunks").json()
    for endpoint, lines in (("/api/generate_batch", body), ("/api/generate_batch_fast", body), ("/api/check_clips", {"uids": [uid]})):
        for what, change, status, named in (
                ("positions", {"indices": [0]}, 422, None), ("a line twice", {"uids": [uid, uid]}, 422, None),
                ("a line that is gone", {"uids": [uid, "gone"]}, 409, "line_gone"),
                *([("an old list", {"chunks_version": "old"}, 409, "lines_changed")] if "chunks_version" in lines else [])):
            r = post(endpoint, json={**lines, **change})
            assert_status(r, status, f"{endpoint} with {what}")
            if named and r.json().get(named) is not True:
                raise TestFailure(f"{endpoint} with {what}: the refusal has no {named}: {r.text}")
    if get("/api/chunks").json() != before or get("/api/status/audio").json()["running"]:
        raise TestFailure("A refused request changed the lines or started a task")


def test_batches_name_the_lines_without_text():
    require_chunks()
    count = len(get("/api/chunks").json())
    assert_status(post(line_url(count - 1, "/insert")), 200)
    try:
        # An empty line, then lines without a word (English and Russian punctuation).
        for text in ("", "* * *", "«…» —"):
            if text:
                r = post(line_url(count), json={"text": text})
                assert_status(r, 200)
                if r.json().get("has_word") is not False:
                    raise TestFailure(f"The reply to the edit does not say that the line has no word: {r.json()}")
            line = get("/api/chunks").json()[count]
            if (line["text"], line["has_word"], line["status"]) != (text, False, "pending"):
                raise TestFailure(f"A line without a word: {line}")
            for endpoint in ("/api/generate_batch", "/api/generate_batch_fast"):
                body = with_lines([count])
                r = post(endpoint, json=body)
                job, reply = ended_job(r), r.json()
                uid = body["uids"][0]
                outputs = {"requested": 1, "done": 0, "failed": 0, "uncertain": 0, "cancelled": 0, "skipped": 1,
                           "invalidated": 0, "unverified": 0, "second_hearings": 0, "attempts": 0,
                           "reasons": {uid: "it has no words"}}
                if (reply["total_chunks"], reply["skipped_empty"], job["outputs"]) != (0, [uid], outputs):
                    raise TestFailure(f"{endpoint} with a line without words ({text!r}): {reply}, {job}")
    finally:
        assert_status(delete(line_url(count)), 200)


def test_check_clips_with_no_lines():
    # An empty selection checks nothing, so the test never loads speech recognition.
    r = post("/api/check_clips", json={"uids": []})
    if r.status_code == 400:
        raise TestFailure("SKIP: audio generation is running")
    job = ended_job(r)
    if job["outputs"] != {"checked": 0, "failed": 0, "uncertain": 0, "unchecked": 0, "invalidated": 0, "waiting": 0,
                          "reasons": {}}:
        raise TestFailure(f"Unexpected outputs of a clip check of no lines: {job['outputs']}")


def test_insert_chunk():
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")

    # Get initial count
    r = get("/api/chunks")
    assert_status(r, 200)
    initial_chunks = r.json()
    initial_count = len(initial_chunks)

    # Insert after index 0
    r = post(line_url(0, "/insert"))
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "ok":
        raise TestFailure(f"Expected status=ok, got {data}")
    if data.get("total") != initial_count + 1:
        raise TestFailure(f"Expected total={initial_count + 1}, got {data.get('total')}")

    # Verify the new chunk exists at index 1 with empty text
    r = get("/api/chunks")
    assert_status(r, 200)
    chunks = r.json()
    if len(chunks) != initial_count + 1:
        raise TestFailure(f"Chunk count mismatch: expected {initial_count + 1}, got {len(chunks)}")
    if chunks[1].get("text") != "":
        raise TestFailure(f"Inserted chunk should have empty text, got: {chunks[1].get('text')}")

    # Every chunk keeps a unique uid (audio files are named by it), also after an insert
    uids = [c.get("uid") for c in chunks]
    if not all(uids) or len(set(uids)) != len(uids):
        raise TestFailure(f"Chunk uids missing or not unique after insert: {uids[:5]}...")
    if {c.get("uid") for c in initial_chunks} != set(uids) - {chunks[1].get("uid")}:
        raise TestFailure("Insert changed the uid of existing chunks")

    # For the delete test
    shared["inserted_chunk"] = chunks[1]["uid"]


def test_delete_chunk():
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")

    uid = shared.get("inserted_chunk")
    if uid is None:
        raise TestFailure("SKIP: no inserted chunk to delete")

    # Get count before delete
    r = get("/api/chunks")
    assert_status(r, 200)
    before_count = len(r.json())
    first = r.json()[0]["uid"]

    r = delete(f"/api/chunks/{uid}")
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "deleted")
    assert_key(data, "total")
    if data["total"] != before_count - 1:
        raise TestFailure(f"Expected total={before_count - 1}, got {data['total']}")
    if (data["deleted"]["uid"], data["after_uid"]) != (uid, first):
        raise TestFailure(f"The reply does not say which line was deleted from where: {data}")

    # Save deleted chunk for restore test
    shared["deleted_chunk"] = {"chunk": data["deleted"], "after_uid": data["after_uid"], "before_uid": data["before_uid"]}


def test_restore_chunk():
    if not shared.get("deleted_chunk"):
        raise TestFailure("SKIP: no deleted chunk to restore")

    r = get("/api/chunks")
    assert_status(r, 200)
    before_count = len(r.json())
    deleted = shared["deleted_chunk"]
    assert_status(post("/api/chunks/restore", json={"chunk": deleted["chunk"]}), 422, "a restore without a place")

    lines = get("/api/chunks").json()
    r = post("/api/chunks/restore", json={**deleted, "chunk": {**deleted["chunk"], "text": 5}})
    assert_status(r, 422, "a line that no delete returns")
    if "is not a text" not in r.json()["detail"] or get("/api/chunks").json() != lines:
        raise TestFailure(f"Unexpected answer or changed lines: {r.text}")

    r = post("/api/chunks/restore", json=deleted)
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "ok":
        raise TestFailure(f"Expected status=ok, got {data}")
    if data.get("total") != before_count + 1:
        raise TestFailure(f"Expected total={before_count + 1}, got {data.get('total')}")

    uids = [c["uid"] for c in get("/api/chunks").json()]
    if uids[:2] != [deleted["after_uid"], deleted["chunk"]["uid"]]:
        raise TestFailure(f"The line is not back at its place: {uids[:3]}")

    # Before the first line, too; then delete it, so we leave chunks as we found them
    restored = f"/api/chunks/{deleted['chunk']['uid']}"
    assert_status(delete(restored), 200)
    first = {**deleted, "after_uid": None}
    r = post("/api/chunks/restore", json={**first, "before_uid": f"{TEST_PREFIX}gone"})
    assert_status(r, 409, "a first line of other lines")
    if r.json().get("line_gone") is not True:
        raise TestFailure(f"Unexpected answer: {r.text}")
    assert_status(post("/api/chunks/restore", json={**first, "before_uid": get("/api/chunks").json()[0]["uid"]}), 200)
    if get("/api/chunks").json()[0]["uid"] != deleted["chunk"]["uid"]:
        raise TestFailure("The line is not back before the first one")
    assert_status(delete(restored), 200)


def test_heading_numeral_is_shown_as_spoken():
    """A heading that is only a Roman numeral says in "spoken" how it is read; the text stays."""
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")
    speaker = f"{TEST_PREFIX}heading"
    assert_status(post_voices({speaker: RYAN}), 200)
    first = get("/api/chunks").json()[0]["uid"]
    line = {"uid": "test_heading", "speaker": speaker, "text": "III", "instruct": "", "heading": True,
            "chapter_numeral": True, "status": "pending", "audio_path": None}
    assert_status(post("/api/chunks/restore", json={"chunk": line, "after_uid": first}), 200)
    try:
        spoken = {"Russian": "Глава третья", "English": "Chapter Three"}[get("/api/config").json()["language"]]
        found = next(row for row in get("/api/chunks").json() if row["uid"] == line["uid"])
        if (found["text"], found.get("spoken")) != ("III", spoken):
            raise TestFailure(f"Expected the text III, spoken as {spoken}: {found}")
        r = post(f"/api/chunks/{line['uid']}", json={"text": "Part III"})
        assert_status(r, 200)
        if "spoken" in r.json():
            raise TestFailure(f"A heading with a word is spoken as written: {r.json()}")
    finally:
        assert_status(delete(f"/api/chunks/{line['uid']}"), 200)


# ── Section: Text check ─────────────────────────────────────

def text_check(**params):
    r = get("/api/text_check", params=params)
    assert_status(r, 200)
    return r.json()


def test_damaged_text_check():
    """It stops renders and exports, and a project is saved without it."""
    require_chunks()
    require_local()
    text_check()    # stores text_check.json
    name = f"{TEST_PREFIX}damaged_check"
    calls = [("/api/text_check/approve", {"json": {"ids": ["x"], "note": "x"}}),
             (line_url(0, "/generate"), {"json": with_voices()}),
             ("/api/generate_batch", {"json": with_lines([])}),
             ("/api/generate_batch_fast", {"json": with_lines([])}),
             *((endpoint, {"json": {"allow_partial": True}})
               for endpoint in ("/api/merge", "/api/export_audacity", "/api/merge_m4b"))]
    path = os.path.join(shared["data_dir"], "text_check.json")
    try:
        with damaged_file(path):
            for r in [get("/api/text_check"), *(post(endpoint, **body) for endpoint, body in calls)]:
                assert_status(r, 409, f"{r.url} with a damaged text check")
                if r.json().get("file") != "text_check.json" or "loses only the approvals" not in r.json()["detail"]:
                    raise TestFailure(f"{r.url}: unexpected error: {r.text}")
            if "text_check.json is unreadable" not in (get("/api/project/status").json()["error"] or ""):
                raise TestFailure("The status does not name the damaged text check")
            assert_status(post("/api/projects/save", json={"name": name}), 200)
            assert_status(post(f"/api/projects/{name}/open"), 200)
            if os.path.exists(path):
                raise TestFailure("The saved project has the damaged text check")
            text_check()
    finally:
        delete(f"/api/projects/{name}")


def test_text_check_of_the_seeded_book():
    require_chunks()
    result = text_check()
    if result["unresolved"] != 0 or result["discrepancies"] or result["fallback_rows"] or result["fallback_lines"]:
        raise TestFailure(f"The seeded lines should have every word of the book: {result}")
    if result["source_id"] != current_source_id():
        raise TestFailure(f"The check is of another book: {result}")
    if text_check() != result:
        raise TestFailure("Unchanged lines were compared again")
    first = get("/api/chunks").json()[0]
    try:
        assert_status(post(line_url(0), json={"text": first["text"].rsplit(None, 1)[0]}), 200)
        cut = text_check()
        if cut["unresolved"] != 1 or [d["kind"] for d in cut["discrepancies"]] != ["missing"]:
            raise TestFailure(f"Expected one missing word, got {cut}")
        found = cut["discrepancies"][0]
        if found["book_text"] != first["text"].split()[-1] or first["uid"] not in found["uids"] or found["approved"]:
            raise TestFailure(f"The missing word is not named: {found}")
        start, end = found["context_range"]
        if found["context"][start:end] != found["book_text"]:
            raise TestFailure(f"The missing word is not marked in the book: {found}")
        assert_status(post(line_url(0), json={"text": f"{first['text']} Surplus."}), 200)
        extra = text_check()["discrepancies"]
        if [(d["kind"], d["line_text"]) for d in extra] != [("extra", "Surplus.")]:
            raise TestFailure(f"Expected one extra word, got {extra}")
        start, end = extra[0]["context_range"]
        if start != end or not extra[0]["context"][:start].rstrip().endswith(first["text"]):
            raise TestFailure(f"The place of the extra word is not known: {extra}")
    finally:
        post(line_url(0), json={"text": first["text"]})
    restored = text_check(force="true")
    if restored["unresolved"] != 0 or restored["checked_at"] == cut["checked_at"]:
        raise TestFailure(f"The restored line still differs: {restored}")


@contextlib.contextmanager
def cut_first_line():
    """The first line without its last word; yields the discrepancy, and the line gets its text back."""
    require_chunks()
    text = get("/api/chunks").json()[0]["text"]
    try:
        assert_status(post(line_url(0), json={"text": text.rsplit(None, 1)[0]}), 200)
        yield text_check()["discrepancies"][0]
    finally:
        post(line_url(0), json={"text": text})


def test_render_and_export_are_blocked_by_open_discrepancies():
    audio = get("/api/status/audio").json()
    work = [(line_url(0, "/generate"), {"json": with_voices()}),
            ("/api/generate_batch", {"json": with_lines([0])}),
            ("/api/generate_batch_fast", {"json": with_lines([0])}),
            ("/api/merge", {}),
            ("/api/merge", {"json": {"allow_partial": True}}),
            ("/api/merge_m4b", {"json": {}}),
            ("/api/merge_m4b", {"json": {"allow_partial": True}}),
            ("/api/export_audacity", {})]
    with cut_first_line() as cut:
        for endpoint, body in work:
            r = post(endpoint, **body)
            assert_status(r, 409, endpoint)
            reply = r.json()
            if reply["discrepancies"] != [cut] or not reply["detail"].startswith("1 text discrepancies are unresolved"):
                raise TestFailure(f"{endpoint}: unexpected refusal {reply}")
        if get("/api/status/audio").json() != audio or audio["running"]:
            raise TestFailure("A refused render or export must not start a task")
        for task in ("audacity_export", "m4b_export"):
            if get(f"/api/status/{task}").json()["running"]:
                raise TestFailure(f"A refused export started {task}")


def test_approved_discrepancy_unblocks():
    with cut_first_line() as cut:
        for note in ("", "   "):
            assert_status(post("/api/text_check/approve", json={"ids": [cut["id"]], "note": note}), 422)
        assert_status(post("/api/text_check/approve", json={"ids": [cut["id"]]}), 422)
        if text_check()["unresolved"] != 1:
            raise TestFailure("An approval without a note was stored")
        r = post("/api/text_check/approve", json={"ids": [cut["id"]], "note": f"{TEST_PREFIX}note"})
        assert_status(r, 200)
        check = text_check()
        if check != r.json() or check["unresolved"] != 0:
            raise TestFailure(f"The approval did not resolve the discrepancy: {check}")
        if [(d["approved"], d["note"]) for d in check["discrepancies"]] != [(True, f"{TEST_PREFIX}note")]:
            raise TestFailure(f"The approval is not shown: {check}")
    if text_check()["discrepancies"]:
        raise TestFailure("The restored line still differs")


def test_approve_unknown_id_404():
    require_chunks()
    r = post("/api/text_check/approve", json={"ids": ["0" * 16], "note": "x"})
    assert_status(r, 404)
    if "text discrepancy" not in r.json()["detail"]:
        raise TestFailure(f"The refusal does not say what was not found: {r.text}")


def test_lines_of_another_book_are_not_reviewed():
    require_chunks()
    name = f"{TEST_PREFIX}before_another_book"
    assert_status(save_project(name), 200)
    try:
        for word in ("harbour", "mountain"):    # long enough to tell that a text is of another book
            if word == "mountain":
                generate_with_one_narrator("Narrator")
            text = "\n\n".join(" ".join(f"{word}{n}." for n in range(start, start + 100))
                               for start in range(0, 6000, 100))
            assert_status(upload_text(f"{TEST_PREFIX}{word}.txt", text.encode()), 200)
        projects, logs = get("/api/projects").json(), get("/api/status/review").json()["logs"]
        for endpoint in ("/api/review_script", "/api/review_script_contextual"):
            r = post(endpoint, json={})
            assert_status(r, 409, endpoint)
            if not r.json()["detail"].startswith("The lines were made from another book: generate the script again"):
                raise TestFailure(f"{endpoint}: unexpected reason: {r.text}")
        if get("/api/projects").json() != projects or get("/api/status/review").json()["logs"] != logs:
            raise TestFailure("A refused review must save no backup and start no task")
        if [d.get("other_book") for d in text_check()["discrepancies"]] != [True]:
            raise TestFailure("The text check does not say that the lines are another book's")
    finally:
        assert_status(post(f"/api/projects/{name}/open"), 200)


# ── Section: Voice routes ───────────────────────────────────

def test_routes_endpoint():
    require_chunks()
    save_voices(RYAN)
    routes = get("/api/routes")
    assert_status(routes, 200)
    language = get("/api/config").json()["language"]
    expected = {"engine": "qwen_custom", "provider": "local", "language": language, "max_input_chars": None,
                "check": "ending", "model_id": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", "max_ref_seconds": None,
                "sends_direction": True, "sends_traits": True, "default_direction": "neutral", "one_seed_per_call": True}
    speakers = [v["name"] for v in get("/api/voices").json()]
    if routes.json() != {speaker: expected for speaker in speakers}:
        raise TestFailure(f"Unexpected routes of {speakers}: {routes.json()}")


def test_lines_without_a_route_are_refused():
    require_chunks()
    before = get("/api/chunks").json()
    require_local()
    speakers = [v["name"] for v in get("/api/voices").json()]
    with open(os.path.join(shared["data_dir"], "voice_config.json"), "w", encoding="utf-8") as f:
        json.dump({speaker: {"type": "lora", "adapter_path": "x"} for speaker in speakers}, f)
    try:
        routes = get("/api/routes").json()
        speaker = before[0]["speaker"]
        if list(routes[speaker]) != ["error"] or "lora is not available in this release" not in routes[speaker]["error"]:
            raise TestFailure(f"Unexpected route of a LoRA voice: {routes}")
        for endpoint, body in ((line_url(0, "/generate"), {"json": with_voices()}), ("/api/generate_batch", {"json": with_lines([0])}),
                               ("/api/generate_batch_fast", {"json": with_lines([0])})):
            r = post(endpoint, **body)
            assert_status(r, 409, endpoint)
            reply = r.json()
            if reply["route_errors"] != {speaker: routes[speaker]["error"]} or speaker not in reply["detail"]:
                raise TestFailure(f"{endpoint}: unexpected refusal: {reply}")
        impact = post("/api/config/impact", json={})
        assert_status(impact, 200)
        if impact.json()["route_errors"] != {s: route["error"] for s, route in routes.items()}:
            raise TestFailure(f"The impact check does not name the voices without a route: {impact.json()}")
        after = get("/api/chunks").json()
        if [c["status"] for c in after] != [c["status"] for c in before]:
            raise TestFailure("A refused render changed the lines")
    finally:
        save_voices(RYAN)


def test_a_direction_that_is_too_long_is_refused():
    require_chunks()
    require_local()
    line = get("/api/chunks").json()[0]
    speakers = [v["name"] for v in get("/api/voices").json()]
    wav = os.path.join(shared["data_dir"], f"{TEST_PREFIX}direction.wav")
    write_wav(wav)
    engine = get("/api/config").json()["tts"]["clone_engine"]
    try:
        assert_status(post("/api/config", json={"tts": {"clone_engine": "drama3"}}), 200)
        with open(os.path.join(shared["data_dir"], "voice_config.json"), "w", encoding="utf-8") as f:
            json.dump({speaker: {"type": "clone", "ref_audio": wav, "ref_text": "Lorem."} for speaker in speakers}, f)
        assert_status(post(line_url(0), json={"instruct": "x" * 305}), 200)
        before = get("/api/chunks").json()
        for endpoint, body in ((line_url(0, "/generate"), with_voices()), ("/api/generate_batch", with_lines([0])),
                               ("/api/generate_batch_fast", with_lines([0]))):
            r = post(endpoint, json=body)
            assert_status(r, 409, endpoint)
            if list(r.json().get("direction_errors", {})) != [line["uid"]] or "#1 (" not in r.json()["detail"]:
                raise TestFailure(f"{endpoint}: unexpected refusal: {r.json()}")
        if get("/api/chunks").json() != before:
            raise TestFailure("A refused render changed the lines")
    finally:
        assert_status(post(line_url(0), json={"instruct": line.get("instruct", "")}), 200)
        assert_status(post("/api/config", json={"tts": {"clone_engine": engine}}), 200)
        save_voices(RYAN)
        os.remove(wav)


def test_one_narrator_renders_without_llm_and_designer():
    """CLAUDE CODE: On a server of its own, where nothing answers at the addresses of the LLM and of the
    voice design server and no TTS model can be loaded: a preset voice comes as far as the model, a clone
    voice gets its clip from the Drama 3 server."""
    global BASE_URL
    shared_url = BASE_URL
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as llm, socket.socket() as designer:
        for closed in (llm, designer):
            closed.bind(("127.0.0.1", 0))     # bound, not listening: a connection is refused
        wav = os.path.join(tmp, "voice.wav")
        write_wav(wav)
        with mock.patch.dict(os.environ, {"HF_HOME": tmp, "HF_HUB_OFFLINE": "1"}):
            process, BASE_URL, root = start_test_server(None)

        def ok(r):
            assert_status(r, 200, r.request.url)
            return r.json()

        def rendered_line():
            """The line and the state of the job that rendered it."""
            job = wait_for_job(ok(post(line_url(0, "/generate"), json=with_voices()))["job_id"], 120)
            return ok(get("/api/chunks"))[0], job["state"]

        try:
            with answering_server(200, "audio/wav", read(wav)) as (drama3_url, asked):
                ok(post("/api/config", json={
                    "models": {"speech": "self"},
                    "llm": {"base_url": f"http://127.0.0.1:{llm.getsockname()[1]}/v1"},
                    "tts": {"device": "auto", "clone_engine": "drama3", "drama3_url": drama3_url, "check_clips": False,
                            "voice_design_url": f"http://127.0.0.1:{designer.getsockname()[1]}"}}))
                ok(upload_text(f"{TEST_PREFIX}offline.txt", "Chapter 1\n\nThe rain fell.".encode()))
                generate_with_one_narrator("Olga")

                ok(post_voices({"Olga": RYAN}))
                if (route := ok(get("/api/routes")))["Olga"]["engine"] != "qwen_custom":
                    raise TestFailure(f"Unexpected route of a preset voice: {route}")
                while "ask again" in ((local := ok(get("/api/runtime"))["stages"]["tts"])["detail"] or ""):
                    time.sleep(1)       # PyTorch is still being imported
                if local["device"]:
                    line, state = rendered_line()
                    if (line["status"], state) != ("error", "failed") or b"Loading Qwen3-TTS CustomVoice" not in read(os.path.join(root, "server.log")):
                        raise TestFailure(f"The preset voice did not come to its model: {line}")
                else:       # no GPU here: refused before a job
                    assert_status(post(line_url(0, "/generate"), json=with_voices()), 409)

                with open(wav, "rb") as f:
                    reference = ok(post("/api/clone_voices/upload", files={"file": ("voice.wav", f, "audio/wav")}))
                ok(post_voices({"Olga": {
                    "type": "clone", "ref_audio": f"clone_voices/{reference['filename']}", "ref_text": "Lorem."}}))
                line, state = rendered_line()
                # The line, after a test request with the clip.
                if (line["status"], state) != ("done", "succeeded") or asked != ["/v1/audio/speech"] * 2:
                    raise TestFailure(f"The clone voice has no clip: {line}, asked for {asked}")
        finally:
            BASE_URL = shared_url
            stop_server(process)
            remove_data_root(root)


def test_a_designed_narrator_is_rendered_from_one_saved_clip():
    """On a server of its own: the voice is designed once and saved as a clone voice, the voice design server
    stops, and every line of the book is rendered from that clip."""
    global BASE_URL
    shared_url, said, spoken = BASE_URL, "The rain fell on the old mill.", []

    def ok(r):
        assert_status(r, 200, r.request.url)
        return r.json()

    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "voice.wav")
        write_wav(wav)

        def speak(request):
            spoken.append(json.loads(request))
            return read(wav)

        with mock.patch.dict(os.environ, {"HF_HOME": tmp, "HF_HUB_OFFLINE": "1"}):
            process, BASE_URL, root = start_test_server(None)
        try:
            with answering_server(200, "audio/wav", speak) as (drama3_url, _):
                with answering_server(200, "audio/wav", read(wav)) as (design_url, designs):
                    ok(post("/api/config", json={"language": "English", "tts": {
                        "clone_engine": "drama3", "drama3_url": drama3_url, "check_clips": False,
                        "voice_design_engine": "audiocpp", "voice_design_url": design_url}}))
                    ok(upload_text(f"{TEST_PREFIX}designed.txt", "\n\n".join(
                        f"Chapter {n}\n\n" + "The rain fell all day, and nobody came. " * 12 for n in (1, 2, 3)).encode()))
                    generate_with_one_narrator("Olga")
                    preview = ok(post("/api/voice_design/preview", json={"description": "Low, calm.", "sample_text": said}))
                    voice_id = ok(post("/api/voice_design/save", json={
                        "name": f"{TEST_PREFIX}narrator", "description": "Low, calm.", "sample_text": said,
                        "preview_file": preview["audio_url"].rsplit("/", 1)[-1]}))["voice_id"]
                clip = "designed_voices/" + next(v["filename"] for v in ok(get("/api/voice_design/list")) if v["id"] == voice_id)
                ok(post_voices({"Olga": {"type": "clone", "ref_audio": clip, "ref_text": said}}))
                lines = ok(get("/api/chunks"))
                job = ended_job(post("/api/generate_batch", json=with_lines(range(len(lines)))))
                if (job["outputs"]["requested"], job["outputs"]["done"]) != (len(lines), len(lines)):
                    raise TestFailure(f"The render counts other lines: {job['outputs']}")
                lines = ok(get("/api/chunks"))
            if len(lines) < 6 or [line["status"] for line in lines] != ["done"] * len(lines) or len(designs) != 1:
                raise TestFailure(f"Expected one design and a clip for every line: {len(designs)} designs, {lines}")
            clips = {(os.path.normcase(os.path.realpath(r["voice_ref"])), r["reference_text"]) for r in spoken}
            if clips != {(os.path.normcase(os.path.realpath(os.path.join(root, clip))), said)} or len(spoken) <= len(lines):
                raise TestFailure(f"Lines were rendered from other clips: {clips}, {len(spoken)} requests")
            # The render_sig of every line names this clip's content: with another one in its place all are out of date.
            with open(os.path.join(root, clip), "ab") as f:
                f.write(b"more")
            if {line["status"] for line in ok(get("/api/chunks"))} != {"pending"}:
                raise TestFailure("A line does not depend on the narrator's clip")
        finally:
            BASE_URL = shared_url
            stop_server(process)
            remove_data_root(root)


def test_waiting_renders_leave_the_server_free():
    """On a server of its own, with a Drama 3 server that does not answer yet: 60 renders of a line wait for it."""
    global BASE_URL
    shared_url, spoken, go = BASE_URL, [], threading.Event()

    def ok(r):
        assert_status(r, 200, r.request.url)
        return r.json()

    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "voice.wav")
        write_wav(wav)

        def speak(request):
            if "Chapter" in json.loads(request)["input"]:       # a line, not the test of the reference clip
                spoken.append(request)
                go.wait(60)
            return read(wav)

        with mock.patch.dict(os.environ, {"HF_HOME": tmp, "HF_HUB_OFFLINE": "1"}):
            process, BASE_URL, root = start_test_server(None)
        try:
            with answering_server(200, "audio/wav", speak) as (drama3_url, _):
                ok(post("/api/config", json={"language": "English", "tts": {
                    "clone_engine": "drama3", "drama3_url": drama3_url, "check_clips": False}}))
                ok(upload_text(f"{TEST_PREFIX}waiting.txt", "\n\n".join(f"Chapter {n}" for n in range(1, 62)).encode()))
                generate_with_one_narrator("Olga")
                with open(wav, "rb") as f:
                    reference = ok(post("/api/clone_voices/upload", files={"file": ("voice.wav", f, "audio/wav")}))
                ok(post_voices({"Olga": {
                    "type": "clone", "ref_audio": f"clone_voices/{reference['filename']}", "ref_text": "Lorem."}}))
                if len(ok(get("/api/chunks"))) != 61:
                    raise TestFailure("Expected 61 lines")
                render_without_tts(root, [0], checked=False)
                lines = ok(get("/api/chunks"))
                voices = with_voices()
                started = [ok(post(f"/api/chunks/{line['uid']}/generate", json=voices))["job_id"] for line in lines[1:]]
                deadline = time.time() + 30
                while not spoken and time.time() < deadline:
                    time.sleep(0.05)
                time.sleep(1)       # the others have come to where they wait
                try:
                    for path in (f"/{lines[0]['audio_path']}", "/"):
                        begun = time.time()
                        assert_status(requests.get(f"{BASE_URL}{path}", timeout=5), 200, path)
                        if time.time() - begun > 2:
                            raise TestFailure(f"{path} took {time.time() - begun:.1f} s")
                except requests.Timeout as e:
                    raise TestFailure(f"A request waits for the renders: {e}")
                waiting = [ok(get(f"/api/jobs/{job_id}")) for job_id in started]
                if len(spoken) != 1 or any(job["state"] not in ("queued", "running") for job in waiting):
                    raise TestFailure(f"{len(spoken)} requests to Drama 3, {[job['state'] for job in waiting]}")
                ok(post(f"/api/jobs/{started[-1]}/cancel"))
                go.set()
                states = [wait_for_job(job_id, 120)["state"] for job_id in started]
                if states != ["succeeded"] * 59 + ["cancelled"]:
                    raise TestFailure(f"Unexpected ends: {states}")
                if [line["status"] for line in ok(get("/api/chunks"))] != ["done"] * 60 + ["pending"]:
                    raise TestFailure("Not every line that was asked for has its clip")
        finally:
            go.set()
            BASE_URL = shared_url
            stop_server(process)
            remove_data_root(root)


def test_generate_script_again_asks_only_for_the_failed_lines():
    """On a server of its own, with an LLM that cannot script one paragraph at first."""
    global BASE_URL
    shared_url, failing, asked = BASE_URL, ["mill"], []

    def reply(request):
        source = json.loads(request)["messages"][1]["content"].split("SOURCE TEXT:", 1)[1].strip()
        asked.append(source)
        entries = [{"speaker": "OLGA", "text": "Wrong." if any(word in source for word in failing) else paragraph,
                    "instruct": "Calm."} for paragraph in source.split("\n\n")]
        return json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": json.dumps(entries)}}]}).encode()

    def ok(r):
        assert_status(r, 200, r.request.url)
        return r.json()

    def generate(only_failed):
        asked.clear()
        started = ok(post("/api/generate_script", json={"source_id": current_source_id(), "only_failed": only_failed}))
        return started, wait_for_job(started["job_id"], 120), ok(get("/api/chunks"))

    process, BASE_URL, root = start_test_server(None)
    try:
        with answering_server(200, "application/json", reply) as (llm, _):
            ok(post("/api/config", json={"language": "English", "llm": {"base_url": f"{llm}/v1", "model_name": "m"},
                                         "tts": {"check_clips": False}, "generation": {"character_guide_section_chars": 0}}))
            ok(upload_text(f"{TEST_PREFIX}retry.txt", b"The rain fell all day.\n\nThe old mill stood still.\n\n"
                                                      b"Nobody came to the door."))
            started, job, before = generate(False)
            lost = [c for c in before if c.get("fallback")]
            if (started["retry_lines"], job["state"], job["outputs"], [c["text"] for c in lost]) != (
                    0, "failed", {"script_written": True}, ["The old mill stood still."]):
                raise TestFailure(f"Unexpected first script: {started}, {job}, {before}")
            ok(post(line_url(0), json={"instruct": "Edited."}))
            before = ok(get("/api/chunks"))
            status = ok(get("/api/project/status"))
            if (status["retry_lines"], status["retry_skips"], status["waiting_answers"]) != (1, 0, None):
                raise TestFailure(f"Expected one line to retry: {status}")
            for model, counts in (("another", (0, 0, 1)), ("m", (1, 0, 0))):
                ok(post("/api/config", json={"llm": {"model_name": model}}))
                status = ok(get("/api/project/status"))
                if (status["retry_lines"], status["retry_skips"], status["retry_excluded"]) != counts:
                    raise TestFailure(f"Unexpected failed lines with the model {model}: {status}")
            rows_path = os.path.join(root, "chunks.json")
            rows = read(rows_path)
            for content in (b"{broken", rows):
                with open(rows_path, "wb") as f:
                    f.write(content)
                status = ok(get("/api/project/status"))
                if (status["retry_lines"], status["retry_skips"]) != ((1, 0) if content == rows else (None, None)):
                    raise TestFailure(f"Unexpected failed lines while chunks.json is {content[:7]}: {status}")

            failing.clear()
            started, job, after = generate(True)
            if started["retry_lines"] != 1 or not listed_project(started["backup"]) or job["state"] != "succeeded":
                raise TestFailure(f"Unexpected retry: {started}, {job}")
            if asked != ["The old mill stood still."]:
                raise TestFailure(f"The LLM was asked for {asked}")
            kept = [c for c in before if not c.get("fallback")]
            if [c for c in after if c["uid"] in {k["uid"] for k in kept}] != kept:
                raise TestFailure(f"The retry changed other lines: {before} -> {after}")
            if [(c["speaker"], c["text"]) for c in after if c not in kept] != [("OLGA", "The old mill stood still.")]:
                raise TestFailure(f"Unexpected lines after the retry: {after}")
            check = ok(get("/api/text_check"))
            if check["discrepancies"] or check["fallback_rows"] or ok(get("/api/project/status"))["retry_lines"]:
                raise TestFailure(f"The retry left something: {check}")

            projects = ok(get("/api/projects"))
            r = post("/api/generate_script", json={"source_id": current_source_id(), "only_failed": True})
            assert_status(r, 409)
            if ok(get("/api/status/script"))["job_id"] != job["id"] or ok(get("/api/projects")) != projects:
                raise TestFailure("A retry of nothing must start no task and save no backup")
            started, job, lines = generate(False)
            if started["retry_lines"] != 0 or len(asked) != 1 or len(lines) != 1 or job["state"] != "succeeded":
                raise TestFailure(f"Unexpected new script: {started}, {job}, asked for {asked}, {lines}")
            os.remove(rows_path)
            r = post("/api/chunks/restore", json={"chunk": kept[0], "after_uid": None})
            assert_status(r, 409, "a restore without lines")
            if r.json().get("line_gone") is not True or os.path.exists(rows_path):
                raise TestFailure(f"A restore without lines must change nothing: {r.text}")
    finally:
        BASE_URL = shared_url
        stop_server(process)
        remove_data_root(root)


def test_unreachable_drama3_fails_the_line():
    """The line fails with what to do; no other engine renders it."""
    require_chunks()
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))     # bound, not listening: a connection is refused
        write_wav(os.path.join(tmp, "voice.wav"))
        with open(os.path.join(tmp, "voice.wav"), "rb") as f:
            reference = post("/api/clone_voices/upload", files={"file": ("voice.wav", f, "audio/wav")})
        assert_status(reference, 200)
        config = get("/api/config").json()
        old = {"tts": {key: config["tts"][key] for key in ("clone_engine", "drama3_url")}, "models": config["models"]}
        url = f"http://127.0.0.1:{closed.getsockname()[1]}"
        try:
            assert_status(post("/api/config", json={"tts": {"clone_engine": "drama3", "drama3_url": url}}), 200)
            save_voices({"type": "clone", "ref_audio": f"clone_voices/{reference.json()['filename']}", "ref_text": "Lorem."})
            route = get("/api/routes").json()[get("/api/chunks").json()[0]["speaker"]]
            if (route["engine"], route["provider"], route["check"]) != ("drama3", f"audiocpp:{url}", "whole_line"):
                raise TestFailure(f"Unexpected route of a clone voice: {route}")
            if shared["own_server"] and config["models"]["speech"] == "knyholos":      # it would open Drama 3 there
                before = get("/api/chunks").json()[0]
                r = post(line_url(0, "/generate"), json=with_voices())
                assert_status(r, 409)
                if "not downloaded" not in r.json()["detail"] or get("/api/chunks").json()[0] != before:
                    raise TestFailure(f"Without its model a line is not refused as it should be: {r.json()}")
            # A server of the user's own that stops between the look at it and the request.
            with gone_after_one_connection() as url:
                assert_status(post("/api/config", json={"models": {"speech": "self"}, "tts": {"drama3_url": url}}), 200)
                job = ended_job(post(line_url(0, "/generate"), json=with_voices()), "failed")
            line = get("/api/chunks").json()[0]
            if line["status"] != "error" or "start it" not in line["error"] or job["outputs"]["failed"] != 1:
                raise TestFailure(f"The line does not say why it failed: {line}")
        finally:
            assert_status(post("/api/config", json=old), 200)
            save_voices(RYAN)
            delete(f"/api/clone_voices/{reference.json()['voice_id']}")


def test_reference_in_another_language_has_no_route():
    """Uploaded and designed clips have the language of the book; after another Language nothing renders
    their voices, and the impact check names the speakers before the save."""
    require_chunks()
    require_local()
    language = get("/api/config").json()["language"]
    other = "English" if language == "Russian" else "Russian"
    speaker = get("/api/chunks").json()[0]["speaker"]
    previews = os.path.join(shared["data_dir"], "designed_voices", "previews")
    os.makedirs(previews, exist_ok=True)
    preview = os.path.join(previews, f"{TEST_PREFIX}preview.wav")
    write_wav(preview)
    clips = {}      # {path: recorded language}
    with open(preview, "rb") as f:
        upload = post("/api/clone_voices/upload", files={"file": ("voice.wav", f, "audio/wav")})
    assert_status(upload, 200)
    uploaded = next(v for v in get("/api/clone_voices/list").json() if v["id"] == upload.json()["voice_id"])
    clips[f"clone_voices/{uploaded['filename']}"] = uploaded["language"]
    designed = []
    try:
        for sent in ({}, {"language": other}):      # the preview's language, else the book's
            name = f"{TEST_PREFIX}{'other' if sent else 'book'}"
            r = post("/api/voice_design/save", json={"name": name, "description": "x", "sample_text": "x",
                                                     "preview_file": os.path.basename(preview), **sent})
            assert_status(r, 200)
            designed.append(r.json()["voice_id"])
            voice = next(v for v in get("/api/voice_design/list").json() if v["id"] == designed[-1])
            clips[f"designed_voices/{voice['filename']}"] = voice["language"]
        if list(clips.values()) != [language, language, other]:
            raise TestFailure(f"The library does not have the languages of its clips: {clips}")
        r = post("/api/voice_design/save", json={"name": "x", "description": "x", "sample_text": "x",
                                                 "preview_file": os.path.basename(preview), "language": "Ukrainian"})
        assert_status(r, 422)

        unknown = "clone_voices/of_the_user.wav"
        shutil.copyfile(preview, os.path.join(shared["data_dir"], unknown))
        for path, recorded in {**clips, unknown: None}.items():
            save_voices({"type": "clone", "ref_audio": path, "ref_text": "Lorem."})
            saved = next(v for v in get("/api/voices").json() if v["name"] == speaker)["config"]
            if saved.get("ref_language") != recorded:
                raise TestFailure(f"{path} is {recorded}, and its voice has {saved.get('ref_language')}")
            impact = post("/api/config/impact", json={"language": other}).json()
            route = get("/api/routes").json()[speaker]
            if recorded == other:
                refused, silenced = [route.get("error", "")], []
            elif recorded == language:
                refused, silenced = [impact["route_errors"].get(speaker, "")], [speaker]
            else:
                refused, silenced = [], []
            if [s for s in impact["loses_route"] if s == speaker] != silenced or ("error" in route) != (recorded == other):
                raise TestFailure(f"{path} ({recorded}): unexpected routes: {route}, after the change: {impact}")
            for reason in refused:
                if language not in reason or other not in reason:
                    raise TestFailure(f"The refusal does not name both languages: {reason!r}")
            r = post(line_url(0, "/generate"), json=with_voices()) if recorded == other else None
            if r is not None and (r.status_code != 409 or speaker not in r.json()["route_errors"]):
                raise TestFailure(f"A line without a route was not refused: {r.text}")
    finally:
        save_voices(RYAN)
        for voice_id in designed:
            delete(f"/api/voice_design/{voice_id}")
        delete(f"/api/clone_voices/{upload.json()['voice_id']}")


# ── Section: Projects ───────────────────────────────────────

PROJECT = f"{TEST_PREFIX}project"


def require_chunks():
    if not shared.get("has_chunks"):
        raise TestFailure("SKIP: no chunks available")


def require_local():
    if not shared["local"]:
        raise TestFailure("SKIP: the server's files are not on this machine")


def save_project(name, **fields):
    return post("/api/projects/save", json={"name": name, **fields})


def listed_project(name):
    return next((p for p in get("/api/projects").json() if p["name"] == name), None)


def set_pause_setting(ms):
    config = get("/api/config").json()
    body = {key: config.get(key) for key in ("llm", "tts", "prompts", "generation", "models")}
    assert_status(post("/api/config", json={**body, "tts": {**config["tts"], "pause_between_speakers_ms": ms}}), 200)


def test_projects_list():
    r = get("/api/projects")
    assert_status(r, 200)
    if not isinstance(r.json(), list):
        raise TestFailure(f"Expected list, got {type(r.json()).__name__}")


def test_project_save_and_open_round_trip():
    require_chunks()
    first = get("/api/chunks").json()[0]
    pause = get("/api/config").json()["tts"].get("pause_between_speakers_ms", 500)
    try:
        assert_status(post(line_url(0), json={"text": f"{TEST_PREFIX}saved", "pause_after": 0}), 200)
        set_pause_setting(111)
        r = save_project(PROJECT)
        assert_status(r, 200)
        lines = len(get("/api/chunks").json())
        if r.json() != {"status": "saved", "name": PROJECT, "lines": lines, "clips": r.json().get("clips"), "left_out": []}:
            raise TestFailure(f"Unexpected answer to a save: {r.json()}")

        assert_status(post(line_url(0), json={"text": f"{TEST_PREFIX}later", "pause_after": 500}), 200)
        set_pause_setting(222)
        r = post(f"/api/projects/{PROJECT}/open")
        assert_status(r, 200)
        data = r.json()
        backup = listed_project(data.get("backup"))
        if (set(data) != {"status", "name", "backup", "skipped_outputs", "left_files", "config_damaged",
                          "changed_clips", "voice_revision"}
                or data["changed_clips"] != 0
                or data["name"] != PROJECT or data["config_damaged"] is not False):
            raise TestFailure(f"Unexpected answer to an open: {data}")
        if not data["backup"].startswith("auto-") or not backup or backup["kind"] != "auto":
            raise TestFailure(f"The replaced project is not listed as a backup: {data['backup']!r}, {backup}")
        chunk = get("/api/chunks").json()[0]
        if chunk["text"] != f"{TEST_PREFIX}saved" or chunk.get("pause_after") != 0:
            raise TestFailure(f"The saved line did not come back: {chunk}")
        restored = get("/api/config").json()["tts"].get("pause_between_speakers_ms")
        if restored != 111:
            raise TestFailure(f"The saved settings did not come back: {restored}")
    finally:
        post(line_url(0), json={"text": first["text"], "pause_after": first.get("pause_after")})
        set_pause_setting(pause)


def test_project_save_existing_name_409():
    require_chunks()
    r = save_project(PROJECT)
    assert_status(r, 409)
    if r.json().get("name_taken") is not True or not isinstance(r.json().get("detail"), str):
        raise TestFailure(f"Expected name_taken and the reason, got {r.json()}")
    assert_status(save_project(PROJECT, overwrite=True), 200)


def test_project_save_unusable_name_422():
    for name in ("", "?!", "auto-mine"):
        r = save_project(name)
        assert_status(r, 422, f"name {name!r}")
        if not isinstance(r.json().get("detail"), str):
            raise TestFailure(f"Expected the reason, got {r.json()}")


def test_project_open_unknown_404():
    before = get("/api/projects").json()
    assert_status(post(f"/api/projects/{TEST_PREFIX}no_such_project/open"), 404)
    if get("/api/projects").json() != before:
        raise TestFailure("A refused open must not save a backup")


def test_project_open_damaged_422():
    require_chunks()
    require_local()
    chunks, projects = get("/api/chunks").json(), get("/api/projects").json()
    with open(os.path.join(shared["data_dir"], "projects", PROJECT, "files", "chunks.json"), "wb") as f:
        f.write(b"[")
    r = post(f"/api/projects/{PROJECT}/open")
    assert_status(r, 422)
    if not any("chunks.json" in problem for problem in r.json().get("problems", [])):
        raise TestFailure(f"The problems do not name chunks.json: {r.json()}")
    if get("/api/chunks").json() != chunks or get("/api/projects").json() != projects:
        raise TestFailure("A refused open changed the project or saved a backup")


def test_project_open_resets_editor_versions():
    require_chunks()
    r = get("/api/chunks")
    version, first = r.headers["X-Chunks-Version"], r.json()[0]
    assert_status(save_project(f"{TEST_PREFIX}v"), 200)
    assert_status(post(line_url(0), json={"text": f"{TEST_PREFIX}edited"}), 200)
    assert_status(post(f"/api/projects/{TEST_PREFIX}v/open"), 200)
    chunks = get("/api/chunks", params={"since": version}).json()
    if not isinstance(chunks, list):
        raise TestFailure("A version sent before the open still gets changes instead of the whole list")
    if chunks[0]["text"] != first["text"]:
        raise TestFailure(f"The saved line did not come back: {chunks[0]}")


def put_export(data_dir, role, size):
    """Put an MP3 of so many zero bytes into the data root as its only export; returns the path it is listed with."""
    path = f"exports/mp3/{uuid.uuid4().hex}-{uuid.uuid4().hex[:8]}.mp3"
    os.makedirs(os.path.join(data_dir, "exports", "mp3"), exist_ok=True)
    with open(os.path.join(data_dir, path), "wb") as f:
        f.truncate(size)
    entry = {"path": path, "timeline": "x", "complete": False, "created_at": "2026-01-01T00:00:00", "duration_s": 1.0,
             "format": "mp3", "size": size}
    with open(os.path.join(data_dir, "exports", "exports.json"), "w", encoding="utf-8") as f:
        json.dump({role: {"mp3": entry}}, f)
    return path


def test_open_after_a_stopped_player():
    require_chunks()
    require_local()
    name = f"{TEST_PREFIX}no_mp3"
    assert_status(save_project(name), 200)
    # CLAUDE CODE: Too long for the connection's buffers, so the server is still sending it when the player stops.
    path = put_export(shared["data_dir"], "preview", 256 * 1024 * 1024)
    with requests.get(f"{BASE_URL}/{path}", stream=True, timeout=30) as player:
        assert_status(player, 200)
        next(player.iter_content(1))
    r = post(f"/api/projects/{name}/open")
    assert_status(r, 200)
    if r.json()["left_files"]:
        raise TestFailure(f"Files of a stopped player are still in use: {r.json()['left_files']}")
    assert_status(get(f"/{path}"), 404)


def test_generate_script_saves_a_backup():
    source = current_source_id()
    if not source:
        raise TestFailure("SKIP: no uploaded file")
    r = post("/api/generate_script", json={"source_id": source, "single_speaker": True, "only_failed": False})
    ended_job(r)
    backup = r.json().get("backup")
    listed = listed_project(backup)
    if not str(backup).startswith("auto-") or not listed or listed["reason"] != "before the script was made again":
        raise TestFailure(f"Expected a listed backup, got {backup!r}: {listed}")


def test_generate_personas_saves_a_backup():
    require_chunks()
    assert_status(post("/api/project/narration", json={"mode": "multi"}), 200)
    config = get("/api/config").json()
    body = {key: config.get(key) for key in ("llm", "tts", "prompts", "generation", "models")}
    # CLAUDE CODE: Without a voice design server the run ends before any LLM request. Both servers are the user's
    # own, so the app only looks whether they answer.
    with answering_server(200, "application/json", b"{}") as (llm_url, asked), gone_after_one_connection() as design_url:
        offline = {**body, "models": {**config["models"], "text": "self", "voice": "self"},
                   "llm": {**config["llm"], "base_url": f"{llm_url}/v1"},
                   "tts": {**config["tts"], "voice_design_engine": "audiocpp", "voice_design_url": design_url}}
        assert_status(post("/api/config", json=offline), 200)
        try:
            r = post("/api/generate_personas", json={"new_only": True})
            assert_status(r, 200)
            if r.json().get("new_only") is not True:
                raise TestFailure(f"Expected new_only in the reply, got {r.json()}")
            second = post("/api/generate_personas", json={})
            job = ended_job(r, "failed")
            if not job["outputs"].get("without_voice") or asked:
                raise TestFailure(f"A run without a voice design server names no speaker without a voice: {job}")
        finally:
            assert_status(post("/api/config", json=body), 200)
    assert_status(second, 409)
    if second.json()["detail"] != "persona generation is running: wait until it has finished.":
        raise TestFailure(f"Unexpected reason: {second.json()}")
    backup = r.json().get("backup")
    listed = listed_project(backup)
    if not str(backup).startswith("auto-") or not listed or listed["reason"] != "before the voices were made":
        raise TestFailure(f"Expected a listed backup, got {backup!r}: {listed}")


def test_interrupted_open_blocks_work():
    require_chunks()
    require_local()
    path = os.path.join(shared["data_dir"], ".project_open.json")
    journal = {"revision": "r", "backup": "b", "started_at": "x"}
    source = current_source_id()
    work = [("/api/generate_script", {"json": {"source_id": source, "single_speaker": True, "only_failed": False}}),
            ("/api/review_script", {}),
            ("/api/review_script_contextual", {"json": {}}),
            ("/api/generate_personas", {"json": {}}),
            ("/api/save_voice_config", {"json": {"revision": "", "voices": {f"{TEST_PREFIX}voice": {"type": "custom"}}}}),
            (f"/api/voices/{TEST_PREFIX}voice/ref_check", {"json": {"use": "script", "ref_audio": "a.wav"}}),
            (line_url(0), {"json": {"text": f"{TEST_PREFIX}edited"}}),
            (line_url(0, "/insert"), {}),
            ("/api/chunks/restore", {"json": {"chunk": {"text": f"{TEST_PREFIX}restored"}, "after_uid": None}}),
            ("/api/chunks/accept", {"json": {"takes": seen_takes(get("/api/chunks").json()[:1]), "note": "x"}}),
            (line_url(0, "/confirm_hearing"), {"json": {"take": "t", "identifier": "KR-7", "heard": "care seven"}}),
            (line_url(0, "/speaker_ok"), {"json": {"ok": True}}),
            ("/api/speakers/relabel", {"json": {"old": "A", "new": "B", "uids": []}}),
            ("/api/text_check/approve", {"json": {"ids": ["x"], "note": "x"}}),
            (line_url(0, "/generate"), {"json": with_voices()}),
            ("/api/generate_batch", {"json": with_lines([])}),
            ("/api/generate_batch_fast", {"json": with_lines([])}),
            ("/api/merge", {}),
            ("/api/merge_m4b", {"json": {}}),
            ("/api/export_audacity", {}),
            ("/api/check_clips", {"json": {"uids": []}}),
            ("/api/project/narration", {"json": {"mode": "multi"}}),
            ("/api/projects/save", {"json": {"name": f"{TEST_PREFIX}mixed"}}),
            ("/api/upload", {"files": {"file": (f"{TEST_PREFIX}new.txt", io.BytesIO(b"New."), "text/plain")}})]
    chunks = get("/api/chunks").json()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(journal, f)
    try:
        r = get("/api/project/status")
        assert_status(r, 200)
        if r.json().get("interrupted_open") != {**journal, "upload": None}:
            raise TestFailure(f"The status does not show the interrupted open: {r.json()}")
        expected = "Opening project r was interrupted: open it again, or open the backup b."
        for endpoint, body in work:
            r = post(endpoint, **body)
            assert_status(r, 409, endpoint)
            if r.json()["detail"] != expected:
                raise TestFailure(f"{endpoint}: {r.json()['detail']!r}")
        for name in ("r", "b"):
            assert_status(delete(f"/api/projects/{name}"), 409, "a project the open needs")
        assert_status(delete(line_url(0)), 409, "deleting a line")
        for r in (put("/api/voice_design/x", json={"name": "x", "description": "x", "text": "x"}),
                  delete("/api/voice_design/x"), delete("/api/clone_voices/x")):
            assert_status(r, 409, "a change of a library voice")
            if r.json()["detail"] != expected:
                raise TestFailure(f"{r.request.method} {r.url}: {r.json()['detail']!r}")
        if get("/api/chunks").json() != chunks:
            raise TestFailure("A refused request changed the lines")
    finally:
        os.remove(path)
    if current_source_id() != source:
        raise TestFailure("A refused upload changed the current book")


def test_interrupted_upload_blocks_work():
    require_chunks()
    require_local()
    path = os.path.join(shared["data_dir"], ".project_open.json")
    name = f"{TEST_PREFIX}before_upload"
    assert_status(save_project(name), 200)
    journal = {"revision": name, "backup": name, "upload": "new.txt", "started_at": "x"}
    interrupted = f"Replacing the book by new.txt was interrupted: open the backup {name} and then upload again."
    chunks = get("/api/chunks").json()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(journal, f)
    try:
        r = get("/api/project/status")
        assert_status(r, 200)
        if r.json().get("interrupted_open") != journal or r.json()["stages"] is not None:
            raise TestFailure(f"The status does not show the interrupted upload: {r.json()}")
        for r in (post("/api/upload", files={"file": (f"{TEST_PREFIX}new.txt", io.BytesIO(b"New."), "text/plain")}),
                  post("/api/generate_batch", json=with_lines([])), post("/api/merge"),
                  post(line_url(0), json={"text": f"{TEST_PREFIX}edited"}), save_project(f"{TEST_PREFIX}mixed")):
            assert_status(r, 409)
            if r.json()["detail"] != interrupted:
                raise TestFailure(f"{r.request.url}: {r.json()['detail']!r}")
        r = delete(f"/api/projects/{name}")
        assert_status(r, 409, "the backup of the interrupted upload")
        if r.json()["detail"] != (f"Replacing the book by new.txt was interrupted and may need {name}: "
                                  f"open the backup {name} first."):
            raise TestFailure(f"Unexpected refusal: {r.json()['detail']!r}")
        assert_status(post(f"/api/projects/{name}/open"), 200)
        if os.path.exists(path) or get("/api/project/status").json()["interrupted_open"] is not None:
            raise TestFailure("Opening the backup did not remove the journal")
    finally:
        if os.path.exists(path):
            os.remove(path)
    if get("/api/chunks").json() != chunks:
        raise TestFailure("The backup gave other lines back")


def test_open_recovers_from_unreadable_chunks():
    require_chunks()
    require_local()
    name = f"{TEST_PREFIX}good"
    assert_status(save_project(name), 200)
    with open(os.path.join(shared["data_dir"], "chunks.json"), "wb") as f:
        f.write(b"{broken")
    r = get("/api/project/status")
    assert_status(r, 200)
    status = r.json()
    if status["lines"] is not None or status["stages"] is not None or "chunks.json" not in (status["error"] or ""):
        raise TestFailure(f"The status does not name the unreadable file: {status}")
    r = post(f"/api/projects/{name}/open")
    assert_status(r, 200)
    if not listed_project(r.json()["backup"]):
        raise TestFailure(f"The backup of the damaged project is not listed: {r.json()}")
    assert_status(get("/api/chunks"), 200)
    status = get("/api/project/status").json()
    stages = status.pop("stages")
    uids = {c["uid"] for c in get("/api/chunks").json()}
    if stages.keys() != {"script_language", "review", "edited", "other_book", "to_render", "clips", "unheard"} \
            or not set(stages["to_render"]) <= uids or stages["review"] not in ("none", "partial", "done"):
        raise TestFailure(f"Unexpected stages: {stages}")
    if status != {"interrupted_open": None, "lines": len(get("/api/chunks").json()), "retry_lines": 0,
                  "retry_skips": 0, "retry_excluded": 0, "waiting_answers": None,
                  "narration": {"mode": "multi", "narrator": "narrator", "unreviewed": True}, "earlier_run": None,
                  "error": None}:
        raise TestFailure(f"Unexpected status after the recovery: {status}")


def test_open_recovers_from_damaged_settings():
    require_chunks()
    require_local()
    name = f"{TEST_PREFIX}settings"
    assert_status(save_project(name), 200)
    for file, path in settings_files().items():
        with open(path, "wb") as f:
            f.write(b"{broken")
        r = save_project(f"{TEST_PREFIX}damaged")
        assert_status(r, 422, f"saving a damaged {file}")
        r = post(f"/api/projects/{name}/open")
        assert_status(r, 200)
        backup = r.json()["backup"]
        assert_status(get("/api/chunks"), 200, f"after the open replaced {file}")
        if get("/api/project/status").json()["error"]:
            raise TestFailure(f"The open left {file} damaged")
        # CLAUDE CODE: The lines of a backup are good work even when its settings are not.
        r = post(f"/api/projects/{backup}/open")
        if file == "voice_config.json":
            assert_status(r, 422, "a backup with damaged voices")
            continue
        assert_status(r, 200, "a backup with damaged settings")
        if r.json()["config_damaged"] is not True:
            raise TestFailure(f"The answer does not say that the settings stayed: {r.json()}")
        assert_status(get("/api/config"), 200)


def project_files(data_dir):
    """{path: bytes} of the working project: everything in the data root except the saved
    projects and what the server itself writes."""
    files = {}
    for folder, folders, names in os.walk(data_dir):
        if folder == data_dir:
            folders[:] = [f for f in folders if f not in ("projects", "logs")]
            names = [n for n in names if n not in ("server.log", paths.TEST_MARKER)]
        for name in names:
            path = os.path.join(folder, name)
            files[os.path.relpath(path, data_dir).replace("\\", "/")] = read(path)
    return files


def test_project_survives_another_project_and_a_restart():
    """CLAUDE CODE: On a server of its own, which it restarts."""
    global BASE_URL
    shared_url = BASE_URL
    process, BASE_URL, root = start_test_server(None)

    def ok(r):
        assert_status(r, 200, r.request.url)
        return r.json()

    def new_book(name, speaker, pause_ms):
        text = "\n\n".join(f"{speaker} {i}. " + "Lorem ipsum dolor sit amet. " * 15 for i in range(4))
        source = ok(upload_text(f"{name}.txt", text.encode("utf-8")))["source_id"]
        ended_job(post("/api/generate_script", json={"source_id": source, "single_speaker": True, "only_failed": False,
                                                     "speaker_name": speaker}))
        if len(ok(get("/api/chunks"))) < 3:
            raise TestFailure(f"The script of {name} was not generated")
        config = ok(get("/api/config"))
        config["tts"]["pause_between_speakers_ms"] = pause_ms
        ok(post("/api/config", json={key: config[key] for key in ("llm", "tts", "prompts", "generation", "models")}))

    def answers():
        return {path: ok(get(path)) for path in ("/api/chunks", "/api/voices", "/api/config", "/api/project/status")}

    def require_a(when):
        files, shown = project_files(root), answers()
        changed = sorted(name for name in {*files, *files_a} if files.get(name) != files_a.get(name))
        if changed or shown != shown_a:
            raise TestFailure(f"Project A differs {when}: files {changed}, "
                              f"answers {[path for path in shown if shown[path] != shown_a[path]]}")

    try:
        new_book("b", "Bob", 111)
        ok(save_project("b"))

        new_book("a", "Alice", 222)
        write_wav(os.path.join(root, "voice.wav"))
        with open(os.path.join(root, "voice.wav"), "rb") as f:
            reference = ok(post("/api/clone_voices/upload", files={"file": ("voice.wav", f, "audio/wav")}))
        os.remove(os.path.join(root, "voice.wav"))
        ok(post_voices({"Alice": {
            "type": "clone", "ref_audio": f"clone_voices/{reference['filename']}", "ref_text": "Lorem."}}))
        ok(post(line_url(0), json={"text": "An edited line.", "instruct": "Whispers."}))
        ok(post(line_url(1), json={"pause_after": 0}))
        render_without_tts(root, [0])
        put_export(root, "preview", 100)
        shown_a, files_a = answers(), project_files(root)
        lines = shown_a["/api/chunks"]
        if (lines[0]["text"], lines[0]["status"], lines[1]["pause_after"]) != ("An edited line.", "done", 0):
            raise TestFailure(f"Project A is not set up: {lines[:2]}")

        backup = ok(post("/api/projects/b/open"))["backup"]
        files_b, shown_b = project_files(root), answers()
        left = [name for name in files_b if name.startswith(("voice", "exports"))]
        if left or shown_b["/api/config"]["tts"]["pause_between_speakers_ms"] != 111 \
                or {line["speaker"] for line in shown_b["/api/chunks"]} != {"Bob"}:
            raise TestFailure(f"Project B is not the working project; left from A: {left}")
        ok(post(line_url(0), json={"text": "A line of B."}))

        ok(post(f"/api/projects/{backup}/open"))
        require_a("after it was opened again")
        stop_server(process)
        process, BASE_URL = launch_server(root)
        require_a("after a restart")
    finally:
        BASE_URL = shared_url
        stop_server(process)
        remove_data_root(root)


def test_zero_pause_round_trip():
    """On a server of its own: a pause of 0 is not the default pause, after a restart and in the merged timeline."""
    global BASE_URL
    shared_url = BASE_URL
    process, BASE_URL, root = start_test_server(None)

    def ok(r):
        assert_status(r, 200, r.request.url)
        return r.json()

    try:
        ok(post("/api/config", json={"language": "English", "tts": {"pause_same_speaker_ms": 300}}))
        ok(upload_text(f"{TEST_PREFIX}pause.txt",
                       "\n\n".join(f"Line {i}. " + "Lorem ipsum dolor sit amet. " * 15 for i in range(4)).encode()))
        generate_with_one_narrator("Olga")
        save_voices(RYAN)
        for i, pause in enumerate((0, None, 500)):
            if ok(post(line_url(i), json={"pause_after": pause})).get("pause_after") != pause:
                raise TestFailure(f"The pause {pause} was not saved")
        render_without_tts(root)
        stop_server(process)
        process, BASE_URL = launch_server(root)
        lines = ok(get("/api/chunks"))
        if [line.get("pause_after") for line in lines] != [0, None, 500, None]:
            raise TestFailure(f"Unexpected pauses after a restart: {lines}")
        ended_job(post("/api/export_audacity", json={}))
        export = get("/api/export_audacity")
        assert_status(export, 200)
        with zipfile.ZipFile(io.BytesIO(export.content)) as z:
            times = [[round(float(t) * 1000) for t in label.split("\t")[:2]]
                     for label in z.read("labels.txt").decode().splitlines()]
        gaps = [start - end for (_, end), (start, _) in zip(times, times[1:])]
        if gaps != [0, 300, 500]:
            raise TestFailure(f"Expected the pauses 0, 300 and 500 ms, got {gaps}: {times}")
        ok(post(line_url(0), json={"pause_after": 10}))
        changed = get("/api/export_audacity")
        if changed.status_code != 409 or "export again" not in changed.json()["detail"]:
            raise TestFailure(f"The export of the old pauses is still served: {changed.status_code} {changed.text[:200]}")
    finally:
        BASE_URL = shared_url
        stop_server(process)
        remove_data_root(root)


def test_exports_lists_current_and_outdated():
    """On a server of its own: what the Results view shows and offers after an export, an edit, a preview and an open."""
    global BASE_URL
    shared_url = BASE_URL
    process, BASE_URL, root = start_test_server(None)

    def ok(r):
        assert_status(r, 200, r.request.url)
        return r.json()

    def require(when, final, preview, download):
        listed = ok(get("/api/exports"))
        found = {role: {kind: entry["current"] for kind, entry in listed[role].items()} for role in ("final", "preview")}
        if found != {"final": final, "preview": preview}:
            raise TestFailure(f"Unexpected exports {when}: {listed}")
        assert_status(get("/api/export_audacity"), download, f"the download {when}")

    try:
        ok(post("/api/config", json={"language": "English"}))
        ok(upload_text(f"{TEST_PREFIX}exports.txt", ("Lorem ipsum dolor sit amet. " * 40).encode()))
        generate_with_one_narrator("Olga")
        save_voices(RYAN)
        ok(get("/api/chunks"))      # makes the Editor's lines
        render_without_tts(root)
        require("before the first", {}, {}, 404)
        ended_job(post("/api/export_audacity", json={}))
        require("after a final", {"audacity": True}, {}, 200)
        ok(save_project("exports"))
        ok(post(line_url(0), json={"pause_after": 10}))
        require("after an edit", {"audacity": False}, {}, 409)
        ended_job(post("/api/export_audacity", json={"allow_partial": True}))
        require("after a preview", {"audacity": False}, {"audacity": True}, 409)
        assert_status(get("/" + ok(get("/api/exports"))["preview"]["audacity"]["path"]), 200)
        ok(post("/api/projects/exports/open"))
        require("after the project of the final was opened", {"audacity": True}, {}, 200)
        ok(upload_text(f"{TEST_PREFIX}other.txt", b"Another book."))
        require("after another book was uploaded", {}, {}, 404)
    finally:
        BASE_URL = shared_url
        stop_server(process)
        remove_data_root(root)


def test_script_export():
    require_chunks()
    r = get("/api/script/export")
    assert_status(r, 200)
    disposition = r.headers.get("Content-Disposition", "")
    if "attachment" not in disposition or f"{TEST_PREFIX}book_script.json" not in disposition:
        raise TestFailure(f"Unexpected Content-Disposition: {disposition!r}")
    lines = r.json()
    if not isinstance(lines, list) or [line["text"] for line in lines] != [
            c["text"] for c in get("/api/chunks").json()]:
        raise TestFailure(f"The export does not hold the Editor's lines: {str(lines)[:300]}")
    if not all(set(line) - {"structure"} == {"speaker", "text", "instruct"} for line in lines):
        raise TestFailure(f"Unexpected fields: {str(lines)[:300]}")


def test_project_delete():
    require_chunks()
    assert_status(delete(f"/api/projects/{PROJECT}"), 200)
    if listed_project(PROJECT):
        raise TestFailure("The deleted project is still listed")
    assert_status(delete(f"/api/projects/{PROJECT}"), 404)


# ── Section 8: Status Polling ────────────────────────────────

def test_merge_request_schema():
    # Only the request schema is checked: a valid request would overwrite the merged audiobook.
    r = post("/api/merge", json={"allow_partial": [1]})
    assert_status(r, 422, "allow_partial must be a boolean")
    r = post("/api/merge_m4b", json={"allow_partial": [1]})
    assert_status(r, 422, "allow_partial must be a boolean")


def test_status_known_tasks():
    task_names = [
        "script", "audio", "audacity_export", "m4b_export",
        "review", "persona"
    ]
    for name in task_names:
        r = get(f"/api/status/{name}")
        assert_status(r, 200, msg=f"task={name}")
        data = r.json()
        if "running" not in data:
            raise TestFailure(f"Missing 'running' key for task '{name}'")
        if "logs" not in data:
            raise TestFailure(f"Missing 'logs' key for task '{name}'")


def test_status_unknown_task():
    r = get(f"/api/status/{TEST_PREFIX}fake_task")
    assert_status(r, 404)


# ── Section 9: Voice Design ─────────────────────────────────

def test_voice_design_list():
    r = get("/api/voice_design/list")
    assert_status(r, 200)
    data = r.json()
    if not isinstance(data, list):
        raise TestFailure(f"Expected list, got {type(data).__name__}")


def test_voice_design_delete_404():
    r = delete(f"/api/voice_design/{TEST_PREFIX}fake_id")
    assert_status(r, 404)


DESIGNED_TEXT = "This is a test of voice design."


def test_voice_design_preview():
    r = post("/api/voice_design/preview", json={
        "description": "A clear young male voice with a steady tone",
        "sample_text": DESIGNED_TEXT,
    })
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "audio_url")
    assert_key(data, "duration")
    if data.get("language") != get("/api/config").json()["language"]:
        raise TestFailure(f"The reply does not name the language of the preview: {data}")
    if not data["duration"] > 0:
        raise TestFailure(f"Expected a positive preview duration, got {data['duration']}")
    shared["preview_file"] = data["audio_url"].split("/")[-1]


def test_voice_design_save_takes_only_a_preview():
    for name, status in (("../manifest.json", 400), ("previews/x.wav", 400), (f"{TEST_PREFIX}missing.wav", 404)):
        r = post("/api/voice_design/save", json={"name": "x", "description": "x", "sample_text": "x", "preview_file": name})
        assert_status(r, status, name)


def test_voice_design_update():
    """An edit without new audio changes the entry only; new audio reaches the voices that have the clip, whose
    lines are pending then; Save As makes another entry."""
    require_chunks()
    require_local()
    root, designed = shared["data_dir"], []
    previews = os.path.join(root, "designed_voices", "previews")
    os.makedirs(previews, exist_ok=True)
    for name in ("one", "two"):
        write_wav(os.path.join(previews, f"{TEST_PREFIX}{name}.wav"))
    with open(os.path.join(previews, f"{TEST_PREFIX}two.wav"), "ab") as f:
        f.write(b"other bytes")

    def entry(voice_id):
        found = [v for v in get("/api/voice_design/list").json() if v["id"] == voice_id]
        if len(found) != 1:
            raise TestFailure(f"The library has {len(found)} entries of {voice_id}")
        return found[0]

    def update(preview_file, **fields):
        r = put(f"/api/voice_design/{designed[0]}", json={"name": f"{TEST_PREFIX}may", "description": "Calm.",
                                                          "text": "Lorem ipsum.", "preview_file": preview_file, **fields})
        assert_status(r, 200)
        return r.json()

    try:
        r = post("/api/voice_design/save", json={"name": f"{TEST_PREFIX}may", "description": "Calm.",
                                                 "sample_text": "Lorem.", "preview_file": f"{TEST_PREFIX}one.wav"})
        assert_status(r, 200)
        designed.append(r.json()["voice_id"])
        old = entry(designed[0])
        save_voices({"type": "clone", "ref_audio": f"designed_voices/{old['filename']}", "ref_text": "Lorem."})
        speaker = get("/api/chunks").json()[0]["speaker"]
        render_without_tts(root, [0])

        reply = update(None, name=f"{TEST_PREFIX}may two")
        if reply["moved"] or reply["backup"] or get("/api/chunks").json()[0]["status"] != "done" \
                or entry(designed[0]) != {**old, "name": f"{TEST_PREFIX}may two", "sample_text": "Lorem ipsum."}:
            raise TestFailure(f"An edit without audio changed more than the entry: {reply}, {entry(designed[0])}")

        reply = update(f"{TEST_PREFIX}two.wav")
        new = entry(designed[0])
        if speaker not in reply["moved"] or not listed_project(reply["backup"]):
            raise TestFailure(f"The reply does not name the voice and its backup: {reply}")
        voice = next(v for v in get("/api/voices").json() if v["name"] == speaker)["config"]
        if (voice["ref_audio"], voice["ref_text"]) != (f"designed_voices/{new['filename']}", "Lorem ipsum."):
            raise TestFailure(f"The voice does not have the new clip: {voice}")
        with open(os.path.join(previews, f"{TEST_PREFIX}two.wav"), "rb") as f:
            if get(f"/designed_voices/{new['filename']}").content != f.read():
                raise TestFailure("The new clip is not the preview")
        assert_status(get(f"/designed_voices/{old['filename']}"), 404, "the old clip")
        if get("/api/chunks").json()[0]["status"] != "pending":
            raise TestFailure("The line rendered with the old clip is not pending")

        r = post("/api/voice_design/save", json={"name": f"{TEST_PREFIX}june", "description": "Calm.",
                                                 "sample_text": "Lorem ipsum.", "copy_of": designed[0]})
        assert_status(r, 200)
        designed.append(r.json()["voice_id"])
        if entry(designed[1])["filename"] == entry(designed[0])["filename"] or entry(designed[0]) != new:
            raise TestFailure("Save As did not make a voice of its own")
        assert_status(put(f"/api/voice_design/{TEST_PREFIX}fake_id", json={
            "name": "x", "description": "x", "text": "x", "preview_file": None}), 404)
    finally:
        save_voices(RYAN)
        for voice_id in designed:
            delete(f"/api/voice_design/{voice_id}")


def test_voice_design_save_and_delete():
    preview_file = shared.get("preview_file")
    if not preview_file:
        raise TestFailure("SKIP: no preview file from previous test")

    r = post("/api/voice_design/save", json={
        "name": f"{TEST_PREFIX}voice_design",
        "description": "Test voice",
        "sample_text": "Test text",
        "preview_file": preview_file
    })
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "voice_id")
    voice_id = data["voice_id"]

    # Delete it
    r = delete(f"/api/voice_design/{voice_id}")
    assert_status(r, 200)


# ── Section 9b: Clone Voices ────────────────────────────────

def test_clips_that_no_engine_can_use_are_refused():
    require_chunks()
    import numpy as np
    import soundfile as sf
    silent = io.BytesIO()
    sf.write(silent, np.zeros(24000, dtype=np.int16), 24000, format="WAV")
    speaker = get("/api/voices").json()[0]["name"]
    before = get("/api/voices").json()
    with tempfile.TemporaryDirectory() as tmp:
        clip = os.path.join(tmp, "voice.wav")
        write_wav(clip)
        for request, reason in (
                (lambda: post("/api/clone_voices/upload", files={"file": ("a.wav", silent.getvalue(), "audio/wav")}), "silent"),
                (lambda: post("/api/clone_voices/upload", files={"file": ("a.wav", b"no audio", "audio/wav")}), "cannot be read"),
                (lambda: save_clip(speaker, clip, ""), "no transcript"),
                (lambda: save_clip(speaker, clip + ".gone", "Lorem."), "missing")):
            r = request()
            assert_status(r, 422)
            if reason not in r.json()["detail"]:
                raise TestFailure(f"The refusal does not say why: {r.text}")
    if get("/api/voices").json() != before or before[0]["problems"]:
        raise TestFailure("A refused clip changed the voices")


def save_clip(speaker, path, text):
    return post_voices({speaker: {"type": "clone", "ref_audio": path, "ref_text": text}})


def test_clone_voices_list():
    r = get("/api/clone_voices/list")
    assert_status(r, 200)
    data = r.json()
    if not isinstance(data, list):
        raise TestFailure(f"Expected list, got {type(data).__name__}")


def test_clone_voices_upload_bad_format():
    files = {"file": ("test.txt", b"not audio", "text/plain")}
    r = requests.post(f"{BASE_URL}/api/clone_voices/upload", files=files)
    assert_status(r, 400)


def test_clone_voices_delete_404():
    r = delete(f"/api/clone_voices/{TEST_PREFIX}fake_id")
    assert_status(r, 404)


def test_a_recording_gets_a_name_and_its_words():
    with tempfile.TemporaryDirectory() as tmp:
        write_wav(os.path.join(tmp, "voice.wav"))
        with open(os.path.join(tmp, "voice.wav"), "rb") as f:
            r = post("/api/clone_voices/upload", files={"file": (f"{TEST_PREFIX}words.wav", f, "audio/wav")})
    assert_status(r, 200)
    voice_id = r.json()["voice_id"]
    try:
        r = put(f"/api/clone_voices/{voice_id}", json={"name": "Aunt May", "sample_text": "Good day."})
        assert_status(r, 200)
        entry = next(v for v in get("/api/clone_voices/list").json() if v["id"] == voice_id)
        if (entry["name"], entry["sample_text"]) != ("Aunt May", "Good day.") or not entry["seconds"] > 0:
            raise TestFailure(f"The recording did not get its name and words: {entry}")
        assert_status(put(f"/api/clone_voices/{voice_id}", json={"name": "?!", "sample_text": None}), 400)
        assert_status(put(f"/api/clone_voices/{TEST_PREFIX}fake_id", json={"name": "x", "sample_text": None}), 404)
    finally:
        delete(f"/api/clone_voices/{voice_id}")


def test_clone_voices_upload_and_delete():
    with tempfile.TemporaryDirectory() as tmp:
        write_wav(os.path.join(tmp, "voice.wav"))
        with open(os.path.join(tmp, "voice.wav"), "rb") as f:
            wav_bytes = f.read()

    files = {"file": (f"{TEST_PREFIX}clone_test.wav", wav_bytes, "audio/wav")}
    r = requests.post(f"{BASE_URL}/api/clone_voices/upload", files=files)
    assert_status(r, 200)
    data = r.json()
    assert_key(data, "voice_id")
    assert_key(data, "filename")
    voice_id = data["voice_id"]

    # Verify it appears in list
    r = get("/api/clone_voices/list")
    assert_status(r, 200)
    found = any(v["id"] == voice_id for v in r.json())
    if not found:
        raise TestFailure(f"Uploaded voice {voice_id} not found in list")

    # Delete it
    r = delete(f"/api/clone_voices/{voice_id}")
    assert_status(r, 200)

    # Verify it's gone
    r = get("/api/clone_voices/list")
    found = any(v["id"] == voice_id for v in r.json())
    if found:
        raise TestFailure(f"Deleted voice {voice_id} still in list")


def test_same_name_uploads_keep_their_bytes():
    uploads = {}
    import numpy as np
    import soundfile as sf
    for level in (1000, 2000):
        buffer = io.BytesIO()
        sf.write(buffer, np.full(2400, level, dtype=np.int16), 24000, format="WAV")
        content = buffer.getvalue()
        r = post("/api/clone_voices/upload", files={"file": ("same.wav", io.BytesIO(content), "audio/wav")})
        assert_status(r, 200)
        uploads[r.json()["voice_id"]] = content
    for voice in get("/api/clone_voices/list").json():
        if voice["id"] in uploads and get(f"/clone_voices/{voice['filename']}").content != uploads.pop(voice["id"]):
            raise TestFailure(f"{voice} plays another upload")
        if voice["name"] == "same":
            assert_status(delete(f"/api/clone_voices/{voice['id']}"), 200)
    if uploads:
        raise TestFailure(f"Uploads without an entry of their own: {uploads}")


def test_damaged_voice_libraries_are_refused():
    require_local()
    calls = {"designed_voices": [lambda: get("/api/voice_design/list"),
                                 lambda: delete("/api/voice_design/x")],
             "clone_voices": [lambda: get("/api/clone_voices/list"), lambda: delete("/api/clone_voices/x"),
                              lambda: post("/api/clone_voices/upload",
                                           files={"file": ("a.wav", io.BytesIO(b"x"), "audio/wav")})]}
    for folder, requests_ in calls.items():
        path = os.path.join(shared["data_dir"], folder, "manifest.json")
        saved = None
        if os.path.exists(path):
            with open(path, "rb") as f:
                saved = f.read()
        try:
            with open(path, "wb") as f:
                f.write(b'[{"id": ')
            for request in requests_:
                r = request()
                assert_status(r, 409)
                if f"{folder}/manifest.json is unreadable" not in r.json()["detail"]:
                    raise TestFailure(f"The refusal does not name the file: {r.text}")
            with open(path, "rb") as f:
                if f.read() != b'[{"id": ':
                    raise TestFailure(f"{path} was written over")
        finally:
            os.remove(path)
            if saved is not None:
                with open(path, "wb") as f:
                    f.write(saved)


def test_deleted_upload_keeps_playing_for_its_voice():
    require_chunks()
    with tempfile.TemporaryDirectory() as tmp:
        write_wav(os.path.join(tmp, "voice.wav"))
        with open(os.path.join(tmp, "voice.wav"), "rb") as f:
            sound = f.read()
    uploads = []
    for name in ("used.wav", "free.wav"):
        r = post("/api/clone_voices/upload", files={"file": (name, io.BytesIO(sound), "audio/wav")})
        assert_status(r, 200)
        uploads.append(r.json())
    used, free = uploads
    try:
        save_voices({"type": "clone", "ref_audio": f"clone_voices/{used['filename']}", "ref_text": "Lorem."})
        for upload in uploads:
            assert_status(delete(f"/api/clone_voices/{upload['voice_id']}"), 200)
        r = get(f"/clone_voices/{used['filename']}")
        if r.status_code != 200 or r.content != sound:
            raise TestFailure(f"The clip of a voice went with its library entry: {r.status_code}")
        assert_status(get(f"/clone_voices/{free['filename']}"), 404, "the clip that no voice uses")
        route = get("/api/routes").json()[get("/api/chunks").json()[0]["speaker"]]
        if "error" in route:
            raise TestFailure(f"The voice has no route any more: {route}")
    finally:
        save_voices(RYAN)


# ── Section 13: Persona Generation ──────────────────────────

def test_unknown_job_404():
    assert_status(get("/api/jobs/no_such_job"), 404)
    assert_status(post("/api/jobs/no_such_job/cancel", json={}), 404)


# ── Section 14: Merge / Export ──────────────────────────────

def test_get_audiobook():
    r = get("/api/audiobook")
    if r.status_code == 404:
        return  # acceptable — no audiobook generated yet
    assert_status(r, 200)


def test_get_audiobook_m4b():
    r = get("/api/audiobook_m4b")
    if r.status_code == 404:
        return  # acceptable — no M4B generated yet
    assert_status(r, 200)


def test_listen_to_an_export_that_is_not_there():
    for path in (f"/exports/mp3/{'0' * 32}-{'0' * 8}.mp3", "/exports/other/x.mp3"):
        assert_status(get(path), 404, path)


def test_get_audacity_export():
    r = get("/api/export_audacity")
    if r.status_code == 404:
        return  # acceptable — no export generated yet
    assert_status(r, 200)


# ── Section 14: Full Tests — Generation ─────────────────────

def test_generate_script():
    source = current_source_id()
    if not source:
        raise TestFailure("SKIP: no uploaded file")
    r = post("/api/generate_script", json={"source_id": source, "only_failed": False})
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "started":
        raise TestFailure(f"Expected status=started, got {data}")
    ended_job(r, timeout=FULL_JOB_SECONDS)


def test_review_script():
    if not shared.get("has_script"):
        raise TestFailure("SKIP: no annotated script loaded")
    r = post("/api/review_script")
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "started":
        raise TestFailure(f"Expected status=started, got {data}")
    ended_job(r, timeout=FULL_JOB_SECONDS)


def lines_with_a_voice():
    """The Editor's lines, their speakers with the voice that test_voice_design_preview made."""
    require_chunks()
    if not shared.get("preview_file"):
        raise TestFailure("SKIP: no designed voice to render the lines with")
    save_voices({"type": "clone", "ref_audio": f"designed_voices/previews/{shared['preview_file']}",
                 "ref_text": DESIGNED_TEXT})
    return get("/api/chunks").json()


def require_new_clips(before, indices):
    """The lines `indices` must have another clip than in the list `before`. One that failed the clip
    check is a clip too: a model does not say every word every time."""
    after = get("/api/chunks").json()
    lost = [(i, after[i]["status"]) for i in indices
            if not after[i].get("audio_path") or after[i].get("clip_version") == before[i].get("clip_version")]
    if lost:
        raise TestFailure(f"Lines without a new clip (row, status): {lost}")


def require_rendered(job_id, before, indices):
    """The render job ends with a new clip for each of these lines (require_new_clips)."""
    job = wait_for_job(job_id, FULL_JOB_SECONDS)
    outputs = job["outputs"]
    # `failed` and `uncertain` also count the lines whose clip fails its check or whose check cannot tell, which have a
    # new clip.
    if (outputs.get("requested"), sum(outputs.get(key, 0) for key in ("done", "failed", "uncertain"))) \
            != (len(indices), len(indices)):
        raise TestFailure(f"The render ended as {job['state']} ({job['error']}): {outputs}")
    require_new_clips(before, indices)


def test_generate_chunk():
    lines = lines_with_a_voice()
    r = post(line_url(0, "/generate"), json=with_voices())
    assert_status(r, 200)
    require_rendered(r.json()["job_id"], lines, [0])


def render_batch(endpoint, lines, indices):
    r = post(endpoint, json=with_lines(indices))
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "started":
        raise TestFailure(f"Expected status=started, got {data}")
    require_rendered(data["job_id"], lines, indices)


def test_generate_batch():
    render_batch("/api/generate_batch", lines_with_a_voice(), [0])


def test_generate_batch_fast():
    lines = lines_with_a_voice()
    render_batch("/api/generate_batch_fast", lines, list(range(len(lines))))     # what test_export_audacity exports


def test_cancel_batch():
    lines = lines_with_a_voice()
    r = post("/api/generate_batch", json=with_lines(range(len(lines))))
    assert_status(r, 200)
    job_id = r.json()["job_id"]
    assert_status(post(f"/api/jobs/{job_id}/cancel", json={}), 200)
    job = wait_for_job(job_id, FULL_JOB_SECONDS)
    outputs = job["outputs"]
    counted = sum(outputs.get(key, 0) for key in ("done", "failed", "uncertain", "cancelled", "skipped", "invalidated"))
    if job["state"] != "cancelled" or outputs.get("requested") != len(lines) or counted != len(lines):
        raise TestFailure(f"Expected a cancelled render, got {job['state']}: {outputs}, {job['logs'][-5:]}")
    left = [line["status"] for line in get("/api/chunks").json() if line["status"] == "generating"]
    if left:
        raise TestFailure(f"{len(left)} line(s) are left generating")


def test_m4b_cover():
    picture = b"\xff\xd8\xff\xe0 a cover"
    assert_status(delete("/api/m4b_cover"), 200)
    assert_status(get("/api/m4b_cover"), 404)
    assert_status(post("/api/m4b_cover", files={"file": ("cover.jpg", io.BytesIO(picture), "image/jpeg")}), 200)
    r = get("/api/m4b_cover")
    assert_status(r, 200)
    if (r.content, r.headers.get("content-type")) != (picture, "image/jpeg"):
        raise TestFailure(f"The cover came back as {r.headers.get('content-type')}: {r.content[:20]!r}")
    assert_status(delete("/api/m4b_cover"), 200)
    assert_status(get("/api/m4b_cover"), 404)


def test_export_audacity():
    # A line whose clip failed its check stops all exports but a preview.
    r = post("/api/export_audacity", json={"allow_partial": True})
    assert_status(r, 200)
    data = r.json()
    if data.get("status") != "started":
        raise TestFailure(f"Expected status=started, got {data}")
    ended_job(r, timeout=FULL_JOB_SECONDS)


# ── Run all tests ────────────────────────────────────────────

def run_all_tests():
    section("Server")
    run_test("server_reachable", test_server_reachable)
    run_test("instance", test_instance)

    section("Config")
    run_test("get_config", test_get_config)
    run_test("save_config_roundtrip", test_save_config_roundtrip)
    run_test("save_pause_config_roundtrip", test_save_pause_config_roundtrip)
    run_test("minimal_config_round_trip", test_minimal_config_round_trip)
    run_test("invalid_config_post_422", test_invalid_config_post_422)
    run_test("invalid_config_file_409", test_invalid_config_file_409)
    run_test("save_config_keeps_unsent_settings", test_save_config_keeps_unsent_settings)
    run_test("save_review_batch_size_roundtrip", test_save_review_batch_size_roundtrip)
    run_test("save_tts_render_settings_roundtrip", test_save_tts_render_settings_roundtrip)
    run_test("pause_config_defaults", test_pause_config_defaults)
    run_test("save_review_prompts_roundtrip", test_save_review_prompts_roundtrip)
    run_test("save_persona_prompts_roundtrip", test_save_persona_prompts_roundtrip)
    run_test("config_impact_counts_without_saving", test_config_impact_counts_without_saving)
    run_test("get_default_prompts", test_get_default_prompts)
    run_test("saved_prompts_follow_the_language", test_saved_prompts_follow_the_language)

    section("Capabilities")
    run_test("capabilities_are_exactly_the_core_set", test_capabilities_are_exactly_the_core_set)
    run_test("auto_ukrainian_and_unknown_languages_are_rejected", test_auto_ukrainian_and_unknown_languages_are_rejected)
    run_test("external_mode_is_rejected", test_external_mode_is_rejected)
    run_test("devices_other_than_a_cuda_gpu_are_rejected", test_devices_other_than_a_cuda_gpu_are_rejected)
    run_test("deferred_voice_types_are_rejected", test_deferred_voice_types_are_rejected)
    run_test("deferred_endpoints_are_closed", test_deferred_endpoints_are_closed)

    section("System Stats")
    run_test("system_stats", test_system_stats)
    run_test("runtime", test_runtime)
    run_test("readiness", test_readiness)

    section("Fresh instance")
    run_test("fresh_config_has_no_current_file", test_fresh_config_has_no_current_file)
    run_test("check_clips_without_lines_409", test_check_clips_without_lines_409)
    run_test("text_check_without_lines_404", test_text_check_without_lines_404)

    section("Upload")
    run_test("upload_epub", test_upload_epub)
    run_test("upload_file", test_upload_file)
    run_test("upload_txt_drops_markup", test_upload_txt_drops_markup)
    run_test("upload_epub_drops_markup", test_upload_epub_drops_markup)
    run_test("upload_returns_source_id", test_upload_returns_source_id)
    run_test("upload_same_name_new_text_gets_new_source", test_upload_same_name_new_text_gets_new_source)
    run_test("upload_backs_up_only_for_another_book", test_upload_backs_up_only_for_another_book)
    run_test("upload_of_another_book_clears_the_voices", test_upload_of_another_book_clears_the_voices)
    run_test("upload_cyrillic_name", test_upload_cyrillic_name)
    run_test("failed_upload_keeps_current_source", test_failed_upload_keeps_current_source)
    run_test("refused_uploads_keep_the_book", test_refused_uploads_keep_the_book)

    section("Project setup")
    run_test("upload_book", test_upload_book)
    run_test("generate_script_single_speaker", test_generate_script_single_speaker)
    run_test("generate_script_rejects_stale_source", test_generate_script_rejects_stale_source)
    run_test("generate_script_requires_source_id", test_generate_script_requires_source_id)
    run_test("generate_script_requires_only_failed", test_generate_script_requires_only_failed)
    run_test("single_narrator_book_refuses_review_and_personas", test_single_narrator_book_refuses_review_and_personas)
    run_test("narrator_name_case", test_narrator_name_case)
    run_test("conversion_needs_a_known_mode", test_conversion_needs_a_known_mode)
    run_test("conversion_allows_review", test_conversion_allows_review)

    section("Annotated Script")
    run_test("get_annotated_script", test_get_annotated_script)

    section("Voices")
    run_test("get_voices", test_get_voices)
    run_test("save_voice_config", test_save_voice_config)
    run_test("save_with_a_stale_revision_409", test_save_with_a_stale_revision_409)
    run_test("opening_voices_writes_nothing", test_opening_voices_writes_nothing)
    run_test("save_voice_config_needs_a_speaker_name", test_save_voice_config_needs_a_speaker_name)
    run_test("alias_cycle_and_unknown_target_422", test_alias_cycle_and_unknown_target_422)
    run_test("ref_check_unknown_voice_404", test_ref_check_unknown_voice_404)
    run_test("ref_check_without_open_check_400", test_ref_check_without_open_check_400)
    run_test("ref_check_rejects_unknown_text_choice", test_ref_check_rejects_unknown_text_choice)
    run_test("ref_check_of_another_clip_is_refused", test_ref_check_of_another_clip_is_refused)
    run_test("generate_personas_rejects_unknown_speakers", test_generate_personas_rejects_unknown_speakers)
    run_test("generate_personas_discovery_only_needs_advanced", test_generate_personas_discovery_only_needs_advanced)
    run_test("generate_personas_compile_only_needs_advanced_alone",
             test_generate_personas_compile_only_needs_advanced_alone)
    run_test("personas_status", test_personas_status)

    section("Chunks")
    run_test("get_chunks", test_get_chunks)
    run_test("update_chunk", test_update_chunk)
    run_test("get_chunks_not_modified", test_get_chunks_not_modified)
    run_test("get_chunks_changes_since", test_get_chunks_changes_since)
    run_test("unreadable_chunks_gives_409", test_unreadable_chunks_gives_409)
    run_test("damaged_settings_keep_rendered_lines", test_damaged_settings_keep_rendered_lines)
    run_test("work_needs_readable_settings", test_work_needs_readable_settings)
    run_test("update_chunk_pause_after", test_update_chunk_pause_after)
    run_test("update_chunk_pause_after_zero", test_update_chunk_pause_after_zero)
    run_test("update_chunk_pause_after_negative", test_update_chunk_pause_after_negative)
    run_test("requests_about_a_line_that_is_gone", test_requests_about_a_line_that_is_gone)
    run_test("line_without_a_checked_clip", test_line_without_a_checked_clip)
    run_test("accept_clips", test_accept_clips)
    run_test("confirm_hearing_endpoint", test_confirm_hearing_endpoint)
    run_test("speaker_checks", test_speaker_checks)
    run_test("review_changes", test_review_changes)
    run_test("speaker_checks_read_the_guide_of_the_book", test_speaker_checks_read_the_guide_of_the_book)
    run_test("voices_list_similar_speakers", test_voices_list_similar_speakers)
    run_test("speaker_ok_round_trip", test_speaker_ok_round_trip)
    run_test("relabel_speaker", test_relabel_speaker)
    run_test("labels_have_no_outer_spaces", test_labels_have_no_outer_spaces)
    run_test("batches_name_their_lines_by_uid", test_batches_name_their_lines_by_uid)
    run_test("batches_name_the_lines_without_text", test_batches_name_the_lines_without_text)
    run_test("check_clips_with_no_lines", test_check_clips_with_no_lines)
    run_test("insert_chunk", test_insert_chunk)
    run_test("delete_chunk", test_delete_chunk)
    run_test("restore_chunk", test_restore_chunk)
    run_test("heading_numeral_is_shown_as_spoken", test_heading_numeral_is_shown_as_spoken)

    section("Text check")
    run_test("text_check_of_the_seeded_book", test_text_check_of_the_seeded_book)
    run_test("damaged_text_check", test_damaged_text_check)
    run_test("render_and_export_are_blocked_by_open_discrepancies",
             test_render_and_export_are_blocked_by_open_discrepancies)
    run_test("approved_discrepancy_unblocks", test_approved_discrepancy_unblocks)
    run_test("approve_unknown_id_404", test_approve_unknown_id_404)
    run_test("lines_of_another_book_are_not_reviewed", test_lines_of_another_book_are_not_reviewed)

    section("Voice routes")
    run_test("routes_endpoint", test_routes_endpoint)
    run_test("lines_without_a_route_are_refused", test_lines_without_a_route_are_refused)
    run_test("a_direction_that_is_too_long_is_refused", test_a_direction_that_is_too_long_is_refused)
    run_test("render_with_a_stale_voice_revision_is_refused", test_render_with_a_stale_voice_revision_is_refused)
    run_test("one_narrator_renders_without_llm_and_designer", test_one_narrator_renders_without_llm_and_designer)
    run_test("waiting_renders_leave_the_server_free", test_waiting_renders_leave_the_server_free)
    run_test("a_designed_narrator_is_rendered_from_one_saved_clip", test_a_designed_narrator_is_rendered_from_one_saved_clip)
    run_test("generate_script_again_asks_only_for_the_failed_lines",
             test_generate_script_again_asks_only_for_the_failed_lines)
    run_test("unreachable_drama3_fails_the_line", test_unreachable_drama3_fails_the_line)
    run_test("reference_in_another_language_has_no_route", test_reference_in_another_language_has_no_route)

    section("Projects")
    run_test("projects_list", test_projects_list)
    run_test("project_save_and_open_round_trip", test_project_save_and_open_round_trip)
    run_test("project_save_existing_name_409", test_project_save_existing_name_409)
    run_test("project_save_unusable_name_422", test_project_save_unusable_name_422)
    run_test("project_open_unknown_404", test_project_open_unknown_404)
    run_test("project_open_damaged_422", test_project_open_damaged_422)
    run_test("project_open_resets_editor_versions", test_project_open_resets_editor_versions)
    run_test("open_after_a_stopped_player", test_open_after_a_stopped_player)
    run_test("interrupted_open_blocks_work", test_interrupted_open_blocks_work)
    run_test("interrupted_upload_blocks_work", test_interrupted_upload_blocks_work)
    run_test("open_recovers_from_unreadable_chunks", test_open_recovers_from_unreadable_chunks)
    run_test("open_recovers_from_damaged_settings", test_open_recovers_from_damaged_settings)
    run_test("project_survives_another_project_and_a_restart", test_project_survives_another_project_and_a_restart)
    run_test("zero_pause_round_trip", test_zero_pause_round_trip)
    run_test("exports_lists_current_and_outdated", test_exports_lists_current_and_outdated)
    run_test("script_export", test_script_export)
    run_test("generate_script_saves_a_backup", test_generate_script_saves_a_backup)
    run_test("generate_personas_saves_a_backup", test_generate_personas_saves_a_backup)
    run_test("project_delete", test_project_delete)

    section("Status Polling")
    run_test("merge_request_schema", test_merge_request_schema)
    run_test("status_known_tasks", test_status_known_tasks)
    run_test("status_unknown_task", test_status_unknown_task)

    section("Voice Design")
    run_test("voice_design_list", test_voice_design_list)
    run_test("voice_design_delete_404", test_voice_design_delete_404)
    run_test("voice_design_save_takes_only_a_preview", test_voice_design_save_takes_only_a_preview)
    run_test("voice_design_update", test_voice_design_update)
    run_test("voice_design_preview", test_voice_design_preview, requires_full=True)
    run_test("voice_design_save_and_delete", test_voice_design_save_and_delete, requires_full=True)

    section("Clone Voices")
    run_test("clone_voices_list", test_clone_voices_list)
    run_test("clone_voices_upload_bad_format", test_clone_voices_upload_bad_format)
    run_test("clips_that_no_engine_can_use_are_refused", test_clips_that_no_engine_can_use_are_refused)
    run_test("clone_voices_delete_404", test_clone_voices_delete_404)
    run_test("a_recording_gets_a_name_and_its_words", test_a_recording_gets_a_name_and_its_words)
    run_test("clone_voices_upload_and_delete", test_clone_voices_upload_and_delete)
    run_test("same_name_uploads_keep_their_bytes", test_same_name_uploads_keep_their_bytes)
    run_test("damaged_voice_libraries_are_refused", test_damaged_voice_libraries_are_refused)
    run_test("deleted_upload_keeps_playing_for_its_voice", test_deleted_upload_keeps_playing_for_its_voice)

    section("Persona Generation")
    run_test("unknown_job_404", test_unknown_job_404)

    section("Merge / Export")
    run_test("m4b_cover", test_m4b_cover)
    run_test("get_audiobook", test_get_audiobook)
    run_test("get_audiobook_m4b", test_get_audiobook_m4b)
    run_test("get_audacity_export", test_get_audacity_export)
    run_test("listen_to_an_export_that_is_not_there", test_listen_to_an_export_that_is_not_there)

    section("The new page")
    run_new_page_tests()

    section("Generation (TTS/LLM)")
    run_test("generate_script", test_generate_script, requires_full=True)
    run_test("review_script", test_review_script, requires_full=True)
    run_test("generate_chunk", test_generate_chunk, requires_full=True)
    run_test("generate_batch", test_generate_batch, requires_full=True)
    run_test("generate_batch_fast", test_generate_batch_fast, requires_full=True)
    run_test("cancel_batch", test_cancel_batch)
    run_test("export_audacity", test_export_audacity, requires_full=True)
    run_test("a_voice_is_made_and_replaced_with_the_models", test_a_voice_is_made_and_replaced_with_the_models,
             requires_full=True)

    section("Models")
    run_test("models", test_models)
    run_test("close_model_unknown", test_close_model_unknown)
    run_test("jobs_overview", test_jobs_overview)
    run_test("activity", test_activity)     # uploads a book of its own, so it comes last


# ── The endpoints of the new page ───────────────────────────
# CLAUDE CODE: On a server of their own with a book of one narrator, in this order.

def ok(r):
    assert_status(r, 200, r.request.url)
    return r.json()


def require_reply(r, keys):
    """The reply `r`, which must be a 200 with these keys."""
    data = ok(r)
    if set(data) != set(keys):
        raise TestFailure(f"Expected the keys {sorted(keys)} of {r.request.url}, got {json.dumps(data)[:300]}")
    return data


def require_refusal(r, status, reason=""):
    assert_status(r, status, r.request.url)
    if reason not in str(r.json()["detail"]):
        raise TestFailure(f"{r.request.url}: expected the reason {reason!r}, got {r.json()}")


def page_book(root):
    require_refusal(get("/api/book"), 404, "No book is loaded.")
    assert_status(upload_text(f"{TEST_PREFIX}page.txt", b"One two three. Four five."), 200)
    book = require_reply(get("/api/book"), {"name", "source_id", "characters", "text"})
    if book["text"] != "One two three. Four five." or book["characters"] != len(book["text"]):
        raise TestFailure(f"Not the book: {book}")


def page_live_script(root):
    live = require_reply(get("/api/script/live"), {"stage", "book", "guide", "parts", "lines"})
    if live["stage"] is not None or live["lines"]["rows"]:
        raise TestFailure(f"Without a script: {live}")
    generate_with_one_narrator("Olga")
    if ok(get("/api/script/live", params={"run": live["lines"]["run"], "since": 0}))["stage"] is not None:
        raise TestFailure("A script that is made already is not being made")


def page_details(root):
    details = require_reply(get("/api/project/details"),
                            {"title", "author", "narrator", "year", "description", "chapter_per_line"})
    if details["title"] != f"{TEST_PREFIX}page" or details["chapter_per_line"]:
        raise TestFailure(f"Unexpected defaults: {details}")
    changed = ok(put("/api/project/details", json={"author": "Anna"}))
    if changed != {**details, "author": "Anna"}:
        raise TestFailure(f"A partial change: {changed}")
    assert_status(put("/api/project/details", json={"publisher": "x"}), 422)


def page_descriptions(root):
    require_refusal(post("/api/voices/create", json={"speakers": ["Olga"]}), 409, "has no description yet")
    require_refusal(put("/api/voices/nobody/description", json={"description": "Deep.", "ref_text": "Hello."}), 404)
    ok(post("/api/config", json={"language": "English", "generation": {"narrator_voice_description": "Deep."}}))
    require_refusal(post("/api/voices/describe", json={"speakers": ["nobody"]}), 400, "nobody")
    reply = post("/api/voices/describe", json={})
    require_reply(reply, {"status", "job_id", "speakers", "backup"})
    ended_job(reply)
    described = require_reply(put("/api/voices/Olga/description",
                                  json={"description": "Bright.", "ref_text": "Hello there."}), {"description"})
    [card] = ok(get("/api/voices"))
    if card["description"] != described["description"] or card["description"]["description"] != "Bright." \
            or not card["description"]["edited"]:
        raise TestFailure(f"The description is not read back: {card}")


def page_versions(root):
    require_refusal(post("/api/voices/Olga/version", json={"id": "x"}), 409)
    require_refusal(delete("/api/voices/Olga/version", params={"id": "x"}), 409)
    require_refusal(post("/api/voices/Olga/keep", json={"name": "Olga"}), 409, "has no voice of its own")
    assert_status(post("/api/voice_design/sample", json={}), 422)
    write_wav(os.path.join(root, "voice.wav"))
    with open(os.path.join(root, "voice.wav"), "rb") as f:
        reference = ok(post("/api/clone_voices/upload", files={"file": ("voice.wav", f, "audio/wav")}))
    ok(post_voices({"Olga": {"type": "clone", "ref_audio": f"clone_voices/{reference['filename']}",
                             "ref_text": "Hello."}}))
    require_reply(post("/api/voices/Olga/keep", json={"name": "Olga"}), {"status", "voice_id"})


def page_relabel(root):
    uids = [line["uid"] for line in ok(get("/api/chunks"))]
    require_refusal(post("/api/speakers/relabel", json={"old": "Olga", "new": "Vera", "uids": ["gone"]}), 409)
    reply = require_reply(post("/api/speakers/relabel", json={"old": "Olga", "new": "Vera", "uids": uids}),
                          {"status", "changed", "voice_moved", "voice_revision"})
    names = [card["name"] for card in ok(get("/api/voices"))]
    if not reply["voice_moved"] or names != ["Vera"] or reply["voice_revision"] != with_voices()["voice_revision"]:
        raise TestFailure(f"The voice did not go with the name: {reply}, {names}")


def page_put_back(root):
    ok(post(line_url(0), json={"text": "One three. Four five."}))
    [found] = ok(get("/api/text_check"))["discrepancies"]
    if not found["can_put_back"]:
        raise TestFailure(f"A lost word can be put back: {found}")
    reply = require_reply(post("/api/text_check/put_back", json={"id": found["id"]}), {"uids", "text_check"})
    if reply["text_check"]["discrepancies"]:
        raise TestFailure(f"The word is still missing: {reply}")
    require_refusal(post("/api/text_check/put_back", json={"id": "gone"}), 404)


def page_check_again(root):
    job = ended_job(post("/api/check_clips", json={"again": True}))
    if job["outputs"]["checked"] != 0:
        raise TestFailure(f"There is no clip to check: {job['outputs']}")
    assert_status(post("/api/check_clips", json={"again": "perhaps"}), 422)


def page_exports(root):
    listed = require_reply(get("/api/exports"), {"final", "preview", "folder", "can_open_folder"})
    folder = os.path.join(root, "audiobooks")
    if os.path.realpath(listed["folder"]) != os.path.realpath(folder) or not isinstance(listed["can_open_folder"], bool):
        raise TestFailure(f"Unexpected folder: {listed}")
    require_refusal(get("/api/exports/final/audacity/download"), 404, "make it again")
    ok(post_voices({"Vera": RYAN}))
    render_without_tts(root)
    ended_job(post("/api/export_audacity", json={}))
    entry = ok(get("/api/exports"))["final"]["audacity"]
    if entry["folder_problem"] or entry["saved_as"] != os.path.join(listed["folder"], entry["file_name"]) \
            or not os.path.isfile(entry["saved_as"]):
        raise TestFailure(f"No copy in the folder: {entry}")
    download = get("/api/exports/final/audacity/download")
    assert_status(download, 200)
    if "attachment" not in download.headers["content-disposition"]:
        raise TestFailure(f"Not a download: {download.headers}")


NEW_PAGE_TESTS = (page_book, page_live_script, page_details, page_descriptions, page_versions, page_relabel,
                  page_put_back, page_check_again, page_exports)


def run_new_page_tests():
    global BASE_URL
    shared_url = BASE_URL
    process, BASE_URL, root = start_test_server(None)
    try:
        for test in NEW_PAGE_TESTS:
            run_test(test.__name__, functools.partial(test, root))
    finally:
        BASE_URL = shared_url
        stop_server(process)
        remove_data_root(root)


def test_a_voice_is_made_and_replaced_with_the_models():
    """Describe (LLM), create, a second version and its use (voice design), each as a job."""
    assert_status(upload_text(f"{TEST_PREFIX}made.txt", b"The old house stood alone. Nobody came there."), 200)
    generate_with_one_narrator("Olga")
    ok(post("/api/project/narration", json={"mode": "multi"}))
    ended_job(post("/api/voices/describe", json={"speakers": ["Olga"]}), timeout=FULL_JOB_SECONDS)

    def card():
        return next(card for card in ok(get("/api/voices")) if card["name"] == "Olga")

    ended_job(post("/api/voices/create", json={"speakers": ["Olga"]}), timeout=FULL_JOB_SECONDS)
    first = card()["config"]["ref_audio"]
    ended_job(post("/api/voices/create", json={"speakers": ["Olga"]}), timeout=FULL_JOB_SECONDS)
    version = card()["version"]
    if not version or card()["config"]["ref_audio"] != first:
        raise TestFailure(f"Expected a version beside the voice: {card()}")
    ok(post("/api/voices/Olga/version", json={"id": version["id"]}))
    if card()["version"] or card()["config"]["ref_audio"] == first:
        raise TestFailure(f"The version did not become the voice: {card()}")
    sample = ended_job(post("/api/voice_design/sample", json={"description": "A calm voice.",
                                                              "sample_text": "Good evening."}),
                       timeout=FULL_JOB_SECONDS)
    if not sample["outputs"].get("audio_url"):
        raise TestFailure(f"No sample: {sample['outputs']}")


# ── Cleanup ──────────────────────────────────────────────────

def cleanup():
    print(f"\n--- Cleanup ---")
    items = []

    try:
        for project in get("/api/projects").json():
            if project["name"].startswith(TEST_PREFIX):
                delete(f"/api/projects/{project['name']}")
                items.append(f"project {project['name']}")
    except Exception:
        pass

    try:
        r = get("/api/voice_design/list")
        if r.status_code == 200:
            for v in r.json():
                if v.get("id", "").startswith(TEST_PREFIX):
                    delete(f"/api/voice_design/{v['id']}")
                    items.append(f"voice {v['id']}")
    except Exception:
        pass

    if items:
        print(f"  Cleaned: {', '.join(items)}")
    else:
        print(f"  Nothing to clean")


# ── Main ─────────────────────────────────────────────────────

def main():
    global BASE_URL, FULL_MODE

    parser = argparse.ArgumentParser(description="Knyholos API test suite")
    parser.add_argument("--url",
                        help="Run against this test instance instead of starting a server")
    parser.add_argument("--config",
                        help="config.json to copy into the started server's data root")
    parser.add_argument("--full", action="store_true",
                        help="Include TTS/LLM-dependent tests")
    args = parser.parse_args()
    if args.url and args.config:
        parser.error("--config applies only to the server this script starts, not with --url")

    FULL_MODE = args.full
    print(f"Knyholos API Tests")
    print(f"Mode:   {'FULL (includes TTS/LLM tests)' if FULL_MODE else 'QUICK (no TTS/LLM)'}")

    process = data_dir = None
    if args.url:
        BASE_URL = args.url.rstrip("/")
    else:
        process, BASE_URL, data_dir = start_test_server(args.config, real_models=args.full)
    try:
        instance = require_test_instance(BASE_URL)
        shared["own_server"] = process is not None
        shared["data_dir"] = instance["data_dir"]
        shared["config_path"] = instance["config_path"]
        shared["local"] = os.path.isdir(instance["data_dir"])
        print(f"Server: {BASE_URL}")
        print(f"Data:   {shared['data_dir']}")
        try:
            run_all_tests()
        finally:
            cleanup()
    finally:
        if process is not None:
            stop_server(process)
            remove_data_root(data_dir)

    # Summary
    total = results["passed"] + results["failed"] + results["skipped"]
    print(f"\n{'=' * 60}")
    print(f"  RESULTS: {results['passed']} passed, {results['failed']} failed, "
          f"{results['skipped']} skipped  (total: {total})")
    print(f"{'=' * 60}")

    if failures:
        print(f"\nFailed tests:")
        for name, err in failures:
            # Truncate long error messages
            short = err.split("\n")[0][:200]
            print(f"  - {name}: {short}")

    sys.exit(1 if results["failed"] > 0 else 0)


if __name__ == "__main__":
    main()
