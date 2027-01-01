"""A scratch app with fake model servers for the tests of the page. Prints {"url", "control"} as one line of JSON, and
ends, removing its data root, when its standard input closes. Run with the app's Python.

POST to `control`:
  /project {"book": true, "script": false, "lines": 0}  a new project, the app on the same port: with the Russian book of
                                                        the qualification, with its script too, or with a book of `lines`
                                                        lines and the lines of it
  /delay {"llm": 0.3}, /hold {"server": "llm"}, /release, /status {"llm": 500}, /wrong {"text": "heard"}
  /stop, /start                                         the app, on the same port and data root"""
import http.server
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "qualification"))
from harness import App, Fakes, RU_BOOK

work = Path(tempfile.mkdtemp(prefix="knyholos-e2e-"))
root = work / "data"
fakes = Fakes()
held = []           # the fakes.hold() blocks that are open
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
    """A project whose book and lines are `count` lines, in the Editor's file."""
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


def project(book=True, script=False, lines=0):
    global app
    release()
    for kept in (fakes.delay, fakes.status, fakes.wrong):
        kept.clear()
    app.kill()
    removed(root)
    app = App(root, fakes, port=port)
    if lines:
        long_book(lines)
    elif book:
        app.upload(RU_BOOK)
        if script:
            app.make_script()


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
    "/stop": lambda body: app.kill(),
    "/start": lambda body: app.start(),
}


class Control(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        status, reply = 200, {}
        try:
            ACTIONS[self.path](body)
        except Exception as e:
            status, reply = 500, {"error": f"{type(e).__name__}: {e}"}
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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
