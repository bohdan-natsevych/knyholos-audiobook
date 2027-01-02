"""What the cases of the qualification share: apps on scratch data roots, fake model servers whose answers can be delayed or
held, projects of the books made through the API, digests of every file of a data root, and the runner of named cases.

Run a file of cases with the app's Python and ffmpeg on PATH:  <python> -B qualification/g1_state.py [--work DIR] [CASE...]"""
import argparse
import contextlib
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "app"))

import numpy as np
import requests
import soundfile as sf

import drama3_tts
import paths
import server_process
import test_api

RU_BOOK = HERE / "books" / "book1_pikovaya_dama_ch1.txt"
EN_BOOK = HERE / "books" / "book2 The Gift of the Magi é.epub"
LOGS = re.compile(r"server\.log|logs/.*|" + re.escape(paths.TEST_MARKER))    # what is no part of a project
WAIT_SECONDS = 120
PROBE = drama3_tts._PROBE_TEXT


# --- Fake model servers ----------------------------------------------------------------------------------------------

class Fakes:
    """One server that plays the LLM, Drama 3, voice design and speech recognition, each under a path of its own.

    `asked`: every request, as {"server", "body", "text"}; `text` is what is to be spoken. Each clip has a length of its
    own, so that `said` tells the fake hearing (fake_hearing/) what was spoken in it. `delay` {server: seconds} makes the
    answers slow, hold(server) keeps them back, and `status` {server: HTTP code} makes a server refuse. With `long` every
    clip has LONG_BYTES, so that writing it takes a while."""
    LONG_BYTES = 200_000_044

    def __init__(self):
        self.asked, self.said, self.heard, self.delay, self.status = [], {}, [], {}, {}
        self.wrong = {}         # {a text: what the fake hearing hears in its place}
        self.long = False
        self._held, self._lock = {}, threading.Lock()
        self._books = [_parts(json.loads((HERE / "expected" / f"book{n}.json").read_text(encoding="utf-8"))) for n in (1, 2)]
        fakes = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.reply(200, "application/json", json.dumps({"data": [{"id": "fake"}]}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with contextlib.suppress(ConnectionError):      # the app that asked was killed
                    self.reply(*fakes._answer(self.path.split("/")[1], body))

            def reply(self, status, kind, data):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._server.handle_error = lambda *args: None      # a connection of an app that was killed
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        os.environ["FAKE_HEARING_URL"] = f"{self.url}/hearing"

    def close(self):
        for held in list(self._held.values()):
            held["go"].set()
        self._server.shutdown()
        self._server.server_close()

    @contextlib.contextmanager
    def hold(self, server):
        """Requests to `server`, but for Drama 3's tests of a reference, wait for the end of the block; it gets an Event
        that is set when the first has arrived."""
        held = self._held[server] = {"arrived": threading.Event(), "go": threading.Event()}
        try:
            yield held["arrived"]
        finally:
            del self._held[server]
            held["go"].set()

    def _answer(self, server, body):
        text = None
        if server == "drama3":
            text = re.sub(r"^\[[^\]]*\] ", "", body["input"])
        elif server == "design":
            text = body["input"]
        if server == "hearing":
            text = self.said.get(body["frames"], "")
            self.heard.append({**body, "text": text})
        else:
            with self._lock:
                self.asked.append({"server": server, "body": body, "text": text})
                frames = 24000 + 3 * len(self.asked)
                self.said[frames] = text
        if (held := self._held.get(server)) and text != PROBE:
            held["arrived"].set()
            held["go"].wait(WAIT_SECONDS)
        time.sleep(self.delay.get(server, 0))
        if server in self.status:
            return self.status[server], "application/json", b'{"error": "refused by the fake server"}'
        if server == "hearing":
            return 200, "application/json", json.dumps({"text": self.wrong.get(text, text)}).encode()
        if server == "llm":
            return 200, "application/json", self._completion(body)
        wav = io.BytesIO()
        if self.long:
            frames = (self.LONG_BYTES - 44) // 2
        sf.write(wav, (8000 * np.sin(np.arange(frames, dtype=np.float32) / 16)).astype(np.int16), 24000, format="WAV")
        return 200, "audio/wav", wav.getvalue()

    def _completion(self, body):
        content = json.dumps(self._written(body["messages"][-1]["content"]), ensure_ascii=False)
        return json.dumps({"id": "fake", "object": "chat.completion", "created": 0, "model": body["model"],
                           "choices": [{"index": 0, "finish_reason": "stop",
                                        "message": {"role": "assistant", "content": content}}],
                           "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()

    def _written(self, prompt):
        if "SOURCE TEXT:\n" in prompt:
            return self._script(prompt.rsplit("SOURCE TEXT:\n", 1)[1])
        if "Allowed speaker labels:" in prompt:
            return {}
        return {"description": "Male, about 40, low-pitched, calm.", "voice_traits": "Low-pitched.",
                "ref_text": "It is good to see all of you here again."}

    def _script(self, chunk):
        """The rows of the expected script that this part of a book holds."""
        wanted = _words(chunk)
        for parts in self._books:
            spoken = [(n, word) for n, part in enumerate(parts) for word in re.finditer(r"\w+", part["text"])]
            for start in range(len(spoken) - len(wanted) + 1):
                if [word[0] for _, word in spoken[start:start + len(wanted)]] == wanted:
                    (first, begin), (last, end) = spoken[start], spoken[start + len(wanted) - 1]
                    rows = [dict(part) for part in parts[first:last + 1]]
                    # A long paragraph is cut between two sentences, which one row can hold.
                    if any(n == last for n, _ in spoken[start + len(wanted):][:1]):
                        rest = re.match(r"\W*?(?=\s)", parts[last]["text"][end.end():])
                        rows[-1]["text"] = parts[last]["text"][:end.end() + rest.end()]
                    if start and spoken[start - 1][0] == first:
                        rows[0]["text"] = rows[0]["text"][begin.start():]
                    return rows
        raise ValueError(f"no expected script has the text {chunk[:200]!r}")


def _words(text):
    return re.findall(r"\w+", text)


def _parts(rows):
    """The rows of an expected script, cut at blank lines as the app cuts the book. Every third has a direction."""
    texts = [(row["speaker"], text) for row in rows for text in re.split(r"\n\s*\n", row["text"]) if _words(text)]
    return [{"speaker": speaker, "text": text, "instruct": "" if n % 3 else "Quietly."}
            for n, (speaker, text) in enumerate(texts)]


# --- Apps --------------------------------------------------------------------------------------------------------------

_running = []       # the processes of the apps that a case started


def _kill_tree(pid):
    """SIGKILL for a process and those that it started; server_process does it on Windows."""
    import psutil
    with contextlib.suppress(psutil.NoSuchProcess):
        process = psutil.Process(pid)
        for each in (process, *process.children(recursive=True)):
            with contextlib.suppress(psutil.NoSuchProcess):
                each.kill()


class App:
    """An app of this checkout on the data root `root` (made when it is missing), whose model servers are `fakes`."""

    def __init__(self, root, fakes, language="Russian", port=0, **tts):
        self.root, self.fakes, self.process = str(Path(root).resolve()), fakes, None
        self.port = port        # 0: a free one at each start
        if not os.path.isdir(self.root):
            os.makedirs(self.root)
            self.write(paths.TEST_MARKER, b"")
            self.write("config.json", json.dumps({
                "language": language, "llm": {"base_url": f"{fakes.url}/llm/v1"},
                "tts": {"drama3_url": f"{fakes.url}/drama3", "voice_design_url": f"{fakes.url}/design",
                        "check_clips": False, **tts},
                "generation": {"character_guide_section_chars": 0, "chunk_size": 1500},
                # CLAUDE CODE: The app opens and closes none: the model servers of a check are the fakes.
                "models": {"text": "self", "voice": "self", "speech": "self"}}).encode())
        self.start()

    def start(self):
        self.process, self.url = test_api.launch_server(self.root, port=self.port)
        _running.append(self.process)
        self.http = requests.Session()
        return self

    def kill(self):
        """TerminateProcess, on Windows: the app gets no chance to finish anything. Returns when it has ended. The
        python.exe of a venv runs the interpreter as a child of its own, which is what must have ended: a file that was held
        for the app to wait at may be closed after this."""
        if os.name != "nt":
            _kill_tree(self.process.pid)
        elif record := server_process.identity(self.process.pid):
            server_process.stop(record)         # with its children
        self.process.wait(30)

    def restart(self):
        self.kill()
        return self.start()

    # Files of the data root
    def path(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def read(self, rel):
        with open(self.path(rel), "rb") as f:
            return f.read()

    def json(self, rel):
        return json.loads(self.read(rel))

    def write(self, rel, data):
        with open(self.path(rel), "wb") as f:
            f.write(data)

    def digests(self):
        """{path: sha256} of every file of the data root but the logs."""
        found = {}
        for folder, _, names in os.walk(self.root):
            for name in names:
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, self.root).replace(os.sep, "/")
                if not LOGS.fullmatch(rel):
                    with open(path, "rb") as f:
                        found[rel] = hashlib.sha256(f.read()).hexdigest()
        return found

    # Requests
    def send(self, method, path, body=None, **kwargs):
        return self.http.request(method, f"{self.url}{path}", json=body, timeout=WAIT_SECONDS, **kwargs)

    def get(self, path):
        return self.ok("GET", path)

    def post(self, path, body=None, **kwargs):
        return self.ok("POST", path, body, **kwargs)

    def ok(self, method, path, body=None, **kwargs):
        reply = self.send(method, path, body, **kwargs)
        if reply.status_code != 200:
            raise RuntimeError(f"{method} {path}: {reply.status_code} {reply.text[:500]}")
        return reply.json()

    def wait(self, job_id, seconds=WAIT_SECONDS):
        """The job once it has ended."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.get(f"/api/jobs/{job_id}")
            if job["state"] not in ("queued", "running"):
                return job
            time.sleep(0.05)
        raise RuntimeError(f"the job {job_id} did not end within {seconds} s")

    def work(self, path, body=None):
        """The job that this request starts, once it has succeeded."""
        job = self.wait(self.post(path, body)["job_id"])
        if job["state"] != "succeeded":
            raise RuntimeError(f"{path}: {job['state']} {job['error']}\n" + "".join(job["logs"][-20:]))
        return job

    # A project, step by step
    def upload(self, book):
        with open(book, "rb") as f:
            return self.post("/api/upload", files={"file": (Path(book).name, f)})

    def make_script(self):
        """The script of the uploaded book, as its expected file has it."""
        self.work("/api/generate_script", {"source_id": self.get("/api/config")["source_id"], "only_failed": False})

    def design(self, name, language=None):
        """A designed voice in the library: the fields of a clone voice that uses it."""
        language = language or self.get("/api/config")["language"]
        text = {"Russian": "Вечер был тихий, и в саду долго горели фонари.",
                "English": "The evening was quiet, and the lamps burned long in the garden."}[language]
        description = f"The voice of {name}."
        made = self.post("/api/voice_design/preview", {"description": description, "sample_text": text, "language": language})
        voice_id = self.post("/api/voice_design/save", {
            "name": name, "description": description, "sample_text": text, "language": made["language"],
            "preview_file": made["audio_url"].rsplit("/", 1)[1]})["voice_id"]
        clip = next(v["filename"] for v in self.get("/api/voice_design/list") if v["id"] == voice_id)
        return {"type": "clone", "ref_audio": f"designed_voices/{clip}", "ref_text": text, "description": description}

    def save_voices(self, voices):
        return self.post("/api/save_voice_config", {"revision": self.lists()["voice_revision"], "voices": voices})

    def make_voices(self):
        """A voice for every speaker: the supplied clip for the first one but the narrator, an alias for the last one, a
        designed voice with its traits for each of the others."""
        language = self.get("/api/config")["language"]
        speakers = [voice["name"] for voice in self.get("/api/voices")]
        supplied, *designed, alias = [s for s in speakers if s != "NARRATOR"]
        clip = HERE / "voices" / f"{config_code(language)}.wav"
        with open(clip, "rb") as f:
            uploaded = self.post("/api/clone_voices/upload", files={"file": (clip.name, f)})["filename"]
        voices = {supplied: {"type": "clone", "ref_audio": f"clone_voices/{uploaded}",
                             "ref_text": json.loads(clip.with_suffix(".json").read_text(encoding="utf-8"))["transcript"]}}
        for n, speaker in enumerate(["NARRATOR", *designed]):
            voices[speaker] = {**self.design(f"{language} {n}"), "character_style": "Low voice.", "seed": 1000 + n}
        self.save_voices(voices)
        self.save_voices({alias: {"alias_of": designed[0]}})

    def lines(self):
        return self.get("/api/chunks")

    def lists(self):
        """What a page knows after it read the lines and the voices: the ids that its requests send back."""
        chunks, voices = self.send("GET", "/api/chunks"), self.send("GET", "/api/voices")
        return {"uids": [line["uid"] for line in chunks.json()], "chunks_version": chunks.headers["X-Chunks-Version"],
                "voice_revision": voices.headers["X-Voices-Revision"]}

    def start_render(self, positions=None):
        """The id of the job that renders the lines at these positions (None: all of them)."""
        page = self.lists()
        if positions is not None:
            page["uids"] = [page["uids"][n] for n in positions]
        return self.post("/api/generate_batch", page)["job_id"]

    def render(self, positions=None):
        job = self.wait(self.start_render(positions))
        if job["state"] != "succeeded":
            raise RuntimeError(f"the render: {job['state']} {job['error']}\n" + "".join(job["logs"][-20:]))
        return job

    def finish(self):
        """The finals of a project whose lines are rendered."""
        self.work("/api/merge", {})
        self.work("/api/merge_m4b", {"title": "Qualification"})


def until(what, condition, seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if found := condition():
            return found
        time.sleep(0.0005)
    raise RuntimeError(f"it did not come to this within {seconds} s: {what}")


def in_use(path):
    """The file, open: Windows lets nobody replace or delete it until it is closed, so the app stands still in its write."""
    return open(path, "rb")


def config_code(language):
    import config_store
    return config_store.LANGUAGE_CODES[language]


def notebook(kernel, work, *steps):
    """Run these steps after Step 1 of the notebook and steps/choice.py in WORK (notebook_run.py); returns the exit code."""
    return subprocess.run([kernel, "-B", HERE / "notebook_run.py", "run", work, HERE / "choices" / "audition_ru.json",
                           "Step 1", HERE / "steps" / "choice.py", *map(str, steps)]).returncode


# --- Cases -------------------------------------------------------------------------------------------------------------

class Check:
    """check(what, found, expected) prints both and counts."""

    def __init__(self):
        self.good = self.bad = 0

    def __call__(self, what, found, expected=True):
        same = found == expected
        self.good += same
        self.bad += not same
        if same:
            print(f"    ok   {what}: {_short(found)}", flush=True)
        else:
            print(f"    BAD  {what}\n         expected {_short(expected, 1500)}\n         found    {_short(found, 1500)}", flush=True)
        return same


def _short(value, limit=160):
    text = repr(value)
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text)} characters)"


def run_cases(cases):
    """Run the named cases of the command line, all without a name; exits 1 when one failed. Each gets (check, fakes, work):
    `work` is a new folder of its own."""
    parser = argparse.ArgumentParser(epilog="Cases: " + ", ".join(cases))
    parser.add_argument("cases", nargs="*", metavar="CASE")
    parser.add_argument("--work", type=Path, help="keep the data roots in this folder")
    args = parser.parse_args()
    if unknown := set(args.cases) - set(cases):
        parser.error(f"no such case: {', '.join(unknown)}")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not shutil.which("ffmpeg"):
        parser.error("ffmpeg is not on PATH")
    # The apps and their stages: no GPU, no download, the fake hearing, no .pyc in the checkout.
    os.environ.update(CUDA_VISIBLE_DEVICES="-1", HF_HUB_OFFLINE="1", PYTHONPATH=str(HERE / "fake_hearing"), PYTHONDONTWRITEBYTECODE="1")
    work = args.work or Path(tempfile.mkdtemp(prefix="knyholos-qualification-"))
    results = {}
    for name in args.cases or cases:
        folder = work / name
        test_api.remove_data_root(folder)
        folder.mkdir(parents=True)
        print(f"\n==== {name}: {(cases[name].__doc__ or '').strip()}", flush=True)
        check, fakes, began = Check(), Fakes(), time.time()
        try:
            cases[name](check, fakes, folder)
        except Exception:
            check.bad += 1
            print("    BAD  the case stopped:\n" + traceback.format_exc(), flush=True)
        finally:
            fakes.close()
            while _running:
                test_api.stop_server(_running.pop())
        results[name] = check
        print(f"==== {name}: {'FAILED' if check.bad else 'passed'}, {check.good} ok, {check.bad} bad, "
              f"{time.time() - began:.0f} s", flush=True)
    if not args.work:
        test_api.remove_data_root(work)
    failed = [name for name, check in results.items() if check.bad]
    print(f"\n{len(results) - len(failed)} of {len(results)} cases passed, {sum(c.good for c in results.values())} checks ok"
          + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    sys.exit(1 if failed else 0)
