"""A scratch app with fake model servers for the tests of the page. Prints {"url", "control"} as one line of JSON, and
ends, removing its data root, when its standard input closes. Run with the app's Python.

POST to `control`:
  /project {"book": true, "stage": null, "lines": 0}    a new project, the app on the same port: with the Russian book of
                                                        the qualification and what the stage has: its "script", the
                                                        "voices" too, or the lines "recorded" too; or with a book of
                                                        `lines` lines, the lines of it and a voice for each speaker.
                                                        {"script": true} is the stage "script"
  /settings {"tts": {"check_clips": true}}              a save of the settings
  /delay {"llm": 0.3}, /hold {"server": "llm"}, /release, /status {"llm": 500}, /wrong {"text": "heard"}
  /seconds {"design": 8}                                how long a clip of the voice design server is (0: as the fakes)
  /stop, /start                                         the app, on the same port and data root
  /interrupt {"revision": "a", "backup": "b"}           the app starts anew and finds an open of "a" that did not finish
GET from `control`:
  /asked/design, /asked/drama3                          what this server was asked for since the project began, as
                                                        [{"text", "description", "voice"}]"""
import http.server
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

QUALIFICATION = Path(__file__).resolve().parents[2] / "qualification"
sys.path.insert(0, str(QUALIFICATION))
from harness import App, Fakes, PROBE, RU_BOOK

# The app and its stages, as in the qualification: no graphics card, no download, and the fake hearing.
os.environ.update(CUDA_VISIBLE_DEVICES="-1", HF_HUB_OFFLINE="1", PYTHONPATH=str(QUALIFICATION / "fake_hearing"),
                  PYTHONDONTWRITEBYTECODE="1")

import numpy as np
import project_store
import soundfile as sf


class LongerFakes(Fakes):
    """The fakes of the qualification, whose voice design server can make clips of `seconds` seconds."""
    seconds = 0

    def _answer(self, server, body):
        status, kind, data = super()._answer(server, body)
        if server != "design" or status != 200 or not self.seconds:
            return status, kind, data
        with self._lock:        # each clip has a length of its own, which the fake hearing knows it by
            frames = int(24000 * self.seconds) + len(self.asked)
            self.said[frames] = body["input"]
        wav = io.BytesIO()
        sf.write(wav, (8000 * np.sin(np.arange(frames, dtype=np.float32) / 16)).astype(np.int16), 24000, format="WAV")
        return status, kind, wav.getvalue()

work = Path(tempfile.mkdtemp(prefix="knyholos-e2e-"))
root = work / "data"
fakes = LongerFakes()
held = []           # the fakes.hold() blocks that are open
began = 0           # how many requests the fakes had when the project began
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
app = App(root, fakes, port=port)


def release():
    while held:
        held.pop().__exit__(None, None, None)


def removed(folder):
    for attempt in range(50):       # Windows frees the files of a killed process a moment later
        try:
            return shutil.rmtree(folder)
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 49:
                raise
            time.sleep(0.1)


def long_book(count):
    """A project whose book and lines are `count` lines, and a voice for each of its speakers."""
    names = ["NARRATOR", "АННА", "БОРИС", "ВЕРА", "ГЛЕБ"]
    speakers = [names[n % len(names)] for n in range(count)]
    texts = [("" if speaker == "NARRATOR" else "— ") + f"Строка номер {n + 1}." for n, speaker in enumerate(speakers)]
    book = work / "long.txt"
    book.write_text("\n\n".join(texts), encoding="utf-8")
    app.upload(book)
    app.kill()
    rows = [{"uid": f"u{n}", "id": n, "speaker": speaker, "text": text, "instruct": "", "status": "pending",
             "audio_path": None} for n, (speaker, text) in enumerate(zip(speakers, texts))]
    app.write("chunks.json", json.dumps(rows, ensure_ascii=False).encode("utf-8"))
    app.start()
    app.save_voices({name: app.design(name) for name in names})


def project(book=True, script=False, lines=0, stage=None):
    global app, began
    release()
    for kept in (fakes.delay, fakes.status, fakes.wrong):
        kept.clear()
    fakes.seconds = 0
    app.kill()
    removed(root)
    app = App(root, fakes, port=port)
    if lines:
        long_book(lines)
    elif book:
        app.upload(RU_BOOK)
        if script or stage:
            app.make_script()
        if stage in ("voices", "recorded"):
            app.work("/api/voices/describe", {"again": False})
            app.work("/api/voices/create", {"speakers": None})
        if stage == "recorded":
            app.render()
    began = len(fakes.asked)


def interrupt(**journal):
    app.kill()
    app.write(project_store.OPEN_JOURNAL, json.dumps({"upload": None, "started_at": None, **journal}).encode())
    app.start()


def hold(server):
    block = fakes.hold(server)
    block.__enter__()
    held.append(block)


ACTIONS = {
    "/project": lambda body: project(**body),
    "/delay": fakes.delay.update,
    "/hold": lambda body: hold(body["server"]),
    "/release": lambda body: release(),
    "/status": lambda body: (fakes.status.clear(), fakes.status.update(body)),
    "/wrong": fakes.wrong.update,
    "/seconds": lambda body: setattr(fakes, "seconds", body["design"]),
    "/stop": lambda body: app.kill(),
    "/start": lambda body: app.start(),
    "/settings": lambda body: app.post("/api/config", body),
    "/interrupt": lambda body: interrupt(**body),
}


class Control(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.path.removeprefix("/asked/")
        asked = [{"text": a["text"], "description": a["body"].get("options", {}).get("instruct"), "voice": a["body"].get("voice_ref")}
                 for a in fakes.asked[began:] if a["server"] == server and a["text"] != PROBE]
        self.reply(200, asked)

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        status, reply = 200, {}
        try:
            ACTIONS[self.path](body)
        except Exception as e:
            status, reply = 500, {"error": f"{type(e).__name__}: {e}"}
        self.reply(status, reply)

    def log_message(self, *args):
        pass


control = http.server.HTTPServer(("127.0.0.1", 0), Control)
threading.Thread(target=control.serve_forever, daemon=True).start()
try:
    print(json.dumps({"url": app.url, "control": f"http://127.0.0.1:{control.server_address[1]}"}), flush=True)
    sys.stdin.read()
finally:
    control.shutdown()
    release()
    app.kill()
    fakes.close()
    removed(work)
