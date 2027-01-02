"""G6: quality and exports. Every export is decoded with ffmpeg, soundfile and zipfile and compared with a timeline that
this file rebuilds from chunks.json, the clip files and the pause settings, without the app's export code.

<python> -B qualification/g6_exports.py [--books DIR] [--models DIR] [--work DIR] [CASE...]

Without --books (finished projects in DIR/book1..book4/knyholos, which are only read) the cases run on a book of their
own with fake model servers; `spoiled` also needs --models (TinyASR in DIR/huggingface) and ffmpeg.

The rules of the timeline:
  1. A line without a letter or digit gives no audio and no pause; a scene break behind it stands behind the line before.
  2. Behind a line: its own "Pause after" when it has one; else the scene break pause when a scene break follows; else the
     pause for another speaker or for the same speaker, by the speaker of the next line.
  3. No silence before the first line or behind the last.
M4B chapters: at the headings ("Introduction" for what stands before the first), else at the scene breaks, else one with
the title of the book. Audacity: one FLAC track per speaker, each as long as the book, with that speaker's clips at their
places and silence everywhere else."""
import argparse
import collections
import contextlib
import functools
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

import numpy as np
import soundfile as sf

import harness
from harness import App, Fakes, run_cases

BOOKS = MODELS = None
NAMES = ("book1", "book2", "book3", "book4")
DOWNLOADS = {"mp3": "/api/audiobook", "m4b": "/api/audiobook_m4b", "audacity": "/api/export_audacity"}
ENDPOINTS = {"mp3": "/api/merge", "m4b": "/api/merge_m4b", "audacity": "/api/export_audacity"}
TITLE = "Qualification"
# The pauses of a config.json that names none (README, Settings).
PAUSES = {"pause_between_speakers_ms": 500, "pause_same_speaker_ms": 250, "pause_scene_break_ms": 1500}


# --- The expected timeline ---------------------------------------------------------------------------------------------

def spoken(rows):
    found = []
    for row in rows:
        if any(c.isalnum() for c in row.get("text", "")):
            found.append(dict(row))
        elif row.get("scene_break_after") and found:
            found[-1]["scene_break_after"] = True
    return found


def pause_ms(row, following, tts):
    if row.get("pause_after") is not None:
        return row["pause_after"]
    if row.get("scene_break_after"):
        return tts["pause_scene_break_ms"]
    return tts["pause_same_speaker_ms" if row["speaker"] == following["speaker"] else "pause_between_speakers_ms"]


class Book:
    """The book as the export of `rows` must sound. `pcm` and each of `tracks` {speaker: pcm}: int16 at `rate`, that of
    the first clip; `lines`: [(row, first frame, frame behind the last)]; `resampled`: the clips at another rate, whose
    samples and lengths this file can only give about (by linear interpolation)."""

    def __init__(self, root, rows=None):
        root = Path(root)
        rows = json.loads((root / "chunks.json").read_text(encoding="utf-8")) if rows is None else rows
        self.tts = PAUSES | json.loads((root / "config.json").read_text(encoding="utf-8"))["tts"]
        self.rows, self.rate, self.resampled = spoken(rows), None, 0
        pieces, cursor, self.lines = [], 0, []
        for n, row in enumerate(self.rows):
            samples, rate = sf.read(root / row["audio_path"], dtype="int16", always_2d=True)
            samples = samples[:, 0]
            self.rate = self.rate or rate
            if rate != self.rate:
                frames = len(samples) * self.rate // rate
                samples = np.interp(np.arange(frames) * rate / self.rate, np.arange(len(samples)), samples).astype(np.int16)
                self.resampled += 1
            if n:
                gap = self.rate * pause_ms(self.rows[n - 1], row, self.tts) // 1000
                pieces.append(np.zeros(gap, np.int16))
                cursor += gap
            self.lines.append((row, cursor, cursor + len(samples)))
            pieces.append(samples)
            cursor += len(samples)
        self.pcm = np.concatenate(pieces)
        self.tracks = {}
        for row, start, end in self.lines:
            track = self.tracks.setdefault(row["speaker"], np.zeros(len(self.pcm), np.int16))
            track[start:end] = self.pcm[start:end]

    def chapters(self, title):
        """[(title, start in seconds)]"""
        starts = {n: row["text"].strip() for n, (row, _, _) in enumerate(self.lines) if row.get("heading")}
        if starts:
            starts.setdefault(0, "Introduction")
        else:
            at = [0] + [n + 1 for n, (row, _, _) in enumerate(self.lines[:-1]) if row.get("scene_break_after")]
            starts = ({0: title or "Audiobook"} if len(at) == 1 else
                      {n: f"{i}. {self.lines[n][0]['text'].strip()[:60]}" for i, n in enumerate(at, 1)})
        return [(name if len(name) <= 120 else name[:117] + "...", self.lines[n][1] / self.rate)
                for n, name in sorted(starts.items())]


# --- What a file holds -------------------------------------------------------------------------------------------------

def probe(path):
    done = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-show_streams", "-show_format", "-of", "json",
                           str(path)], capture_output=True, check=True)
    return json.loads(done.stdout.decode("utf-8"))


def decode(path):
    done = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-map", "0:a:0", "-f", "s16le", "-acodec",
                           "pcm_s16le", "pipe:1"], capture_output=True, check=True)
    return np.frombuffer(done.stdout, np.int16)


@functools.cache
def codec_delay(kind, rate):
    """The samples in front of the sound in what ffmpeg decodes of its own encoding: measured with noise."""
    noise = np.random.default_rng(1).integers(-8000, 8000, rate, dtype=np.int16)
    with tempfile.TemporaryDirectory() as folder:
        sf.write(f"{folder}/noise.wav", noise, rate, subtype="PCM_16")
        subprocess.run(["ffmpeg", "-v", "error", "-i", f"{folder}/noise.wav", "-c:a",
                        "libmp3lame" if kind == "mp3" else "aac", "-b:a", "128k",
                        f"{folder}/noise.{kind}"], check=True)
        heard = decode(f"{folder}/noise.{kind}")
    probe = noise[rate // 4:rate // 2].astype(np.float64)
    return max(range(4096), key=lambda lag: float(probe @ heard[rate // 4 + lag:rate // 2 + lag].astype(np.float64)))


def likeness(a, b):
    a, b = a.astype(np.float64), b[:len(a)].astype(np.float64)
    if len(b) < len(a):
        return 0.0
    norm = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / norm) if norm else float(not a.any() and not b.any())


def check_lossy(check, kind, path, book, title):
    """An MP3 or M4B against `book`. What a codec may add: its delay in front (codec_delay) and less than one of its
    frames behind the end."""
    found = probe(path)
    audio = [s for s in found["streams"] if s["codec_type"] == "audio"]
    check(f"{kind}: one mono stream of its codec at the rate of the clips",
          [(s["codec_name"], s["channels"], int(s["sample_rate"])) for s in audio],
          [({"mp3": "mp3", "m4b": "aac"}[kind], 1, book.rate)])
    delay = codec_delay(kind, book.rate)
    heard = decode(path)[delay:]
    frame = 1024 if kind == "m4b" else 1152 if book.rate >= 32000 else 576
    extra = len(heard) - len(book.pcm)
    check(f"{kind}: {len(book.pcm) / book.rate:.3f} s expected, decoded {delay} samples of codec delay and {extra} "
          f"({1000 * extra / book.rate:.1f} ms) behind the end, less than a frame of {frame}",
          -book.resampled <= extra < frame + book.resampled)
    heard = np.pad(heard, (0, max(0, len(book.pcm) - len(heard))))
    likenesses = [likeness(book.pcm[start:end], heard[start:]) for _, start, end in book.lines]
    worst = int(np.argmin(likenesses))
    check(f"{kind}: each of {len(book.lines)} clips stands at its place (likeness of the worst, line {worst}: "
          f"{likenesses[worst]:.4f})", likenesses[worst] > (0.6 if book.resampled else 0.9))
    edge = book.rate // 20
    quiet = [int(np.abs(heard[end + edge:start - edge].astype(np.int32)).max())
             for (_, _, end), (_, start, _) in zip(book.lines, book.lines[1:]) if start - end > 2 * edge]
    check(f"{kind}: the {len(quiet)} pauses of over 100 ms are silent (loudest sample {max(quiet, default=0)})",
          max(quiet, default=0) <= (40 if not book.resampled else 200))
    if kind == "m4b":
        chapters = [((c.get("tags") or {}).get("title"), float(c["start_time"])) for c in found["chapters"]]
        expected = book.chapters(title)
        check("m4b: the chapter titles in their order", [c[0] for c in chapters], [c[0] for c in expected])
        off = [abs(a[1] - b[1]) for a, b in zip(chapters, expected)]
        check(f"m4b: {len(expected)} chapters start within 50 ms (worst {1000 * max(off, default=0):.1f} ms)",
              len(chapters) == len(expected) and max(off, default=0) <= 0.05)
        check("m4b: the title", found["format"].get("tags", {}).get("title"), title or "Audiobook")


def check_zip(check, path, book):
    """An Audacity zip against `book`."""
    with zipfile.ZipFile(path) as zf:
        check("zip: every part matches its checksum", zf.testzip(), None)
        names = zf.namelist()
        tracks = json.loads(zf.read("tracks.json").decode("utf-8"))
        lof = zf.read("project.lof").decode("utf-8").splitlines()
        labels = [line.split("\t") for line in zf.read("labels.txt").decode("utf-8").splitlines()]
        audio = {name: sf.read(io.BytesIO(zf.read(name)), dtype="int16") for name in tracks if name in names}
        formats = {sf.info(io.BytesIO(zf.read(name))).format for name in audio}
    check("zip: a track per speaker, named after the speaker",
          sorted(tracks.items()),
          sorted((re.sub(r"[^\w-]+", "_", speaker).strip("_") + ".flac", speaker) for speaker in book.tracks))
    check("zip: names that differ also without case", len({n.casefold() for n in tracks}), len(tracks))
    check("zip: nothing else in it", sorted(names), sorted([*tracks, "labels.txt", "project.lof", "tracks.json"]))
    check("zip: project.lof opens every track", sorted(lof), sorted(f'file "{name}"' for name in tracks))
    check("zip: FLAC tracks at the rate of the clips", (formats, {rate for _, rate in audio.values()}),
          ({"FLAC"}, {book.rate}))
    lengths = sorted({len(samples) for samples, _ in audio.values()})
    check(f"zip: every track as long as the book ({len(book.pcm)} frames)",
          [n for n in lengths if abs(n - len(book.pcm)) > book.resampled], [])
    wrong = []
    for name, (samples, _) in audio.items():
        expected = book.tracks.get(tracks[name])
        if expected is None:
            continue
        if not (np.array_equal(samples, expected) if not book.resampled else
                likeness(expected[:len(samples)], samples[:len(expected)]) > 0.6):
            wrong.append(tracks[name])
    check("zip: each track has its speaker's clips at their places and silence elsewhere", wrong, [])
    expected = [(start / book.rate, end / book.rate, f"[{row['speaker']}] {' '.join(row['text'].split())[:80]}")
                for row, start, end in book.lines]
    check("zip: one label per line of the file, with three columns", [n for n, label in enumerate(labels) if len(label) != 3],
          [])
    labels = [label for label in labels if len(label) == 3]
    check("zip: a label per line with its speaker and text", [label[2] for label in labels], [e[2] for e in expected])
    off = max((max(abs(float(label[0]) - e[0]), abs(float(label[1]) - e[1])) for label, e in zip(labels, expected)), default=0)
    check(f"zip: the labels stand at the lines (worst {1000 * off:.2f} ms)", off <= 0.0011 + book.resampled / book.rate)


def check_export(check, app, role, kind, book, title):
    """The listed export of this role and kind: its entry, its file and, of a final, its download."""
    entry = app.get("/api/exports")[role].get(kind)
    if not check(f"{kind}: the {role} is listed", entry is not None):
        return None
    path = app.path(entry["path"])
    check(f"{kind}: listed as whole and current, with the size and length of its file",
          (entry["complete"], entry["current"], entry["size"], abs(entry["duration_s"] - len(book.pcm) / book.rate) <
           0.002 + book.resampled / book.rate), (True, True, os.path.getsize(path), True))
    if kind == "audacity":
        check_zip(check, path, book)
    else:
        check_lossy(check, kind, path, book, title)
    if role == "final":
        reply = app.send("GET", DOWNLOADS[kind])
        check(f"{kind}: the download gives this file", (reply.status_code, reply.content == app.read(entry["path"])),
              (200, True))
    return entry


def export(app, kind, **body):
    return app.work(ENDPOINTS[kind], ({"title": TITLE} | body) if kind == "m4b" else body)


# --- A book of the check's own, with fake servers ----------------------------------------------------------------------

def paragraph(n):
    return (f"Абзац номер {n}: по старой дороге неспешно шёл путник и пел негромкую песню.")


BOOK_SHAPES = {
    "headings": ["Пролог начинается здесь, до первой главы, и он длиннее обычной строки.", "Глава 1", 1, 2, "***", 3,
                 "Глава 2", 4, 5, "***", 6, 7],
    "scenes": [1, 2, "***", 3, 4, "***", 5],
    "plain": [1, 2, 3],
}
NARRATOR = "Рассказчик"


class Speaking(Fakes):
    """Drama 3 answers each text with tones of its own (at `rate_of` {text: rate}, else 24000), or with the file of
    `give` {text: path}."""

    def __init__(self):
        super().__init__()
        self.rate_of, self.give = {}, {}

    def _answer(self, server, body):
        if server != "drama3" or body["input"] == harness.PROBE:
            return super()._answer(server, body)
        text = re.sub(r"^\[[^\]]*\] ", "", body["input"])
        if text in self.give:
            return 200, "audio/wav", Path(self.give[text]).read_bytes()
        with self._lock:
            self.asked.append({"server": server, "body": body, "text": text})
            rate, n = self.rate_of.get(text, 24000), len(self.asked)
            frames = rate + 7 * n
            self.said[frames] = text
        t = np.arange(frames) / rate
        tone = 6000 * np.sin(2 * np.pi * (180 + 37 * (n % 31)) * t) + 3000 * np.sin(2 * np.pi * (700 + 53 * (n % 29)) * t)
        wav = io.BytesIO()
        sf.write(wav, tone.astype(np.int16), rate, format="WAV", subtype="PCM_16")
        return 200, "audio/wav", wav.getvalue()


def speaking(case):
    """Run the case with fake servers of its own that are Speaking, not with those of the runner."""
    @functools.wraps(case)
    def run(check, fakes, work):
        with contextlib.closing(Speaking()) as own:
            case(check, own, work)
    return run


def make_project(fakes, root, shape, relabel=(), checks=False):
    """An app with the rendered lines of BOOK_SHAPES[shape] on `root`. `relabel`: {paragraph: speaker}."""
    app = App(root, fakes, max_chunk_chars=100, check_clips=checks, check_retry_passes=0)
    book = Path(root).parent / f"{shape}.txt"
    book.write_text("\n\n".join(p if isinstance(p, str) else paragraph(p) for p in BOOK_SHAPES[shape]) + "\n",
                    encoding="utf-8")
    app.upload(book)
    app.work("/api/generate_script", {"source_id": app.get("/api/config")["source_id"], "only_failed": False,
                                      "single_speaker": True, "speaker_name": NARRATOR})
    for n, speaker in dict(relabel).items():
        line = next(row for row in app.lines() if row["text"] == paragraph(n))
        app.post(f"/api/chunks/{line['uid']}", {"speaker": speaker})
    speakers = dict.fromkeys(row["speaker"] for row in app.lines())
    app.save_voices({speaker: app.design(f"voice {n}") for n, speaker in enumerate(speakers)})
    return app


def line_with(app, text):
    return next(row for row in app.lines() if row["text"] == text)


def add_line(app, after_uid, text, **fields):
    app.post("/api/chunks/restore", {"after_uid": after_uid, "chunk": {
        "uid": uuid.uuid4().hex, "id": 0, "speaker": NARRATOR, "text": text, "instruct": "", "status": "pending",
        "audio_path": None, **fields}})


@speaking
def case_timeline(check, fakes, work):
    """Pauses, scene breaks, headings, a line without a word and clips of two rates, in every export."""
    fakes.rate_of[paragraph(5)] = 44100
    for shape, relabel in (("headings", {2: "Томский", 3: "Один из гостей", 5: "Гость"}), ("scenes", {3: "Томский"}),
                           ("plain", {})):
        print(f"  -- {shape}", flush=True)
        app = make_project(fakes, work / shape / "root", shape, relabel)
        if shape == "headings":
            add_line(app, line_with(app, paragraph(1))["uid"], "—", scene_break_after=True)
            for n, pause in ((2, 900), (3, 100), (6, 0)):       # 3 has a scene break behind it
                app.post(f"/api/chunks/{line_with(app, paragraph(n))['uid']}", {"pause_after": pause})
        if shape == "plain":
            app.post(f"/api/chunks/{line_with(app, paragraph(2))['uid']}",
                     {"text": paragraph(2).replace(" по ", "\n\tпо ")})
        app.render()
        book = Book(app.root)
        rows = app.lines()
        if shape == "headings":
            check("the book has what the case is about: scene breaks, headings, own pauses, a line without a word",
                  (sum(bool(r.get("scene_break_after")) for r in rows), sum(bool(r.get("heading")) for r in rows),
                   sum(r.get("pause_after") is not None for r in rows), len(rows) - len(book.rows)), (3, 2, 3, 1))
            check("one clip has another rate", book.resampled, 1)
        for kind in ENDPOINTS:
            export(app, kind)
            check_export(check, app, "final", kind, book, TITLE)
        if shape == "headings":
            export(app, "m4b", per_chunk_chapters=True)
            found = probe(app.path(app.get("/api/exports")["final"]["m4b"]["path"]))["chapters"]
            off = [abs(float(c["start_time"]) - start / book.rate) for c, (_, start, _) in zip(found, book.lines)]
            check("m4b: per line chapters, one at each line", (len(found), max(off) <= 0.05), (len(book.lines), True))


# --- What must not become a final -------------------------------------------------------------------------------------

def refusals(app, **body):
    """{kind: the reply's key that names why}, for the requests of an export; 200 where one is accepted, once it ran."""
    found = {}
    for kind, path in ENDPOINTS.items():
        reply = app.send("POST", path, body)
        if reply.status_code == 200:
            app.wait(reply.json()["job_id"])
            found[kind] = 200
        else:
            found[kind] = (reply.status_code, *sorted(set(reply.json()) - {"detail"}))
    return found


def downloads(app):
    return {kind: app.send("GET", path).status_code for kind, path in DOWNLOADS.items()}


def current(app, role="final"):
    return {kind: entry["current"] for kind, entry in app.get("/api/exports")[role].items()}


def every(value):
    return dict.fromkeys(ENDPOINTS, value)


def check_outdated(check, app, what):
    check(f"{what}: no final is offered", (downloads(app), current(app)), (every(409), every(False)))


def check_again_current(check, app, what):
    check(f"{what}: the finals are current again", (downloads(app), current(app)), (every(200), every(True)))


def accept(app, row):
    return app.send("POST", "/api/chunks/accept", {"takes": {row["uid"]: {"take": row["clip_version"],
                                                                        "state": row["check"]["state"]}},
                                                  "note": "The words are right."})


def gen(app, uid):
    return app.wait(app.post(f"/api/chunks/{uid}/generate", {"voice_revision": app.lists()["voice_revision"]})["job_id"])


@speaking
def case_gates(check, fakes, work):
    """Failed and accepted clips, stale downloads, previews and text discrepancies."""
    fakes.wrong[paragraph(2)] = "совсем другие слова о погоде"
    app = make_project(fakes, work / "root", "headings", {2: "Томский"}, checks=True)
    app.wait(app.start_render())
    bad = line_with(app, paragraph(2))
    check("the fake hearing fails the clip of one line", [r["check"]["state"] for r in app.lines()
                                                           if r["check"]["state"] not in ("passed", "exempt")], ["failed"])

    print("  -- a failed clip and a preview", flush=True)
    check("a final is refused and names the line", refusals(app), every((409, "unready")))
    check("the refusal names that line", list(app.send("POST", "/api/merge", {}).json()["unready"]), [bad["uid"]])
    check("a preview is made", refusals(app, allow_partial=True), every(200))
    listed = app.get("/api/exports")
    check("it is listed as a preview, not whole, and no final is", (sorted(listed["preview"]),
          {e["complete"] for e in listed["preview"].values()}, listed["final"]), (sorted(ENDPOINTS), {False}, {}))
    check("there is no final to download", downloads(app), every(404))
    previewed = Book(app.root, [r for r in app.lines() if r["uid"] != bad["uid"]])
    check_lossy(check, "mp3", app.path(listed["preview"]["mp3"]["path"]), previewed, TITLE)

    print("  -- an accepted false positive", flush=True)
    check("the failed clip is accepted", accept(app, bad).status_code, 200)
    book = Book(app.root)
    for kind in ENDPOINTS:
        export(app, kind)
        check_export(check, app, "final", kind, book, TITLE)
    check("with it all three finals are made", (downloads(app), current(app)), (every(200), every(True)))

    print("  -- changes of the book", flush=True)
    row = line_with(app, paragraph(3))
    app.post(f"/api/chunks/{row['uid']}", {"text": paragraph(3).replace("старой", "новой")})
    check_outdated(check, app, "a changed word")
    check("an export is refused by the text check", refusals(app), every((409, "discrepancies")))
    check("also a preview", refusals(app, allow_partial=True), every((409, "discrepancies")))
    ids = [d["id"] for d in app.get("/api/text_check")["discrepancies"]]
    app.post("/api/text_check/approve", {"ids": ids, "note": "Meant so."})
    check("approved, the final still waits for a clip of the new text", refusals(app), every((409, "unready")))
    check_outdated(check, app, "an approved change without its clip")
    app.post(f"/api/chunks/{row['uid']}", {"text": paragraph(3)})
    check_again_current(check, app, "the edit undone")

    saved = PAUSES["pause_same_speaker_ms"]
    app.post("/api/config", {"tts": {"pause_same_speaker_ms": saved + 100}})
    check_outdated(check, app, "a changed pause setting")
    app.post("/api/config", {"tts": {"pause_same_speaker_ms": saved}})
    check_again_current(check, app, "the setting undone")
    app.post(f"/api/chunks/{row['uid']}", {"pause_after": 1234})
    check_outdated(check, app, "a changed pause of a line")
    app.post(f"/api/chunks/{row['uid']}", {"pause_after": None})
    check_again_current(check, app, "that undone")

    deleted = app.send("DELETE", f"/api/chunks/{row['uid']}").json()
    check_outdated(check, app, "a deleted line")
    app.post("/api/chunks/restore", {"chunk": deleted["deleted"], "after_uid": deleted["after_uid"],
                                     "before_uid": deleted["before_uid"]})
    check_again_current(check, app, "the line put back")

    clip = app.path(line_with(app, paragraph(3))["audio_path"])
    os.rename(clip, clip + ".away")
    check_outdated(check, app, "a missing clip file")
    check("and no new final", refusals(app), every((409, "unready")))
    os.rename(clip + ".away", clip)
    app.lines()     # the line is pending since its clip was found missing
    print(f"    with the file back: downloads {downloads(app)}, line {line_with(app, paragraph(3))['status']}", flush=True)

    print("  -- new takes", flush=True)
    before = line_with(app, paragraph(3))["clip_version"]
    gen(app, row["uid"])
    check("a render of the line made another take", line_with(app, paragraph(3))["clip_version"] != before)
    check_outdated(check, app, "a new clip")
    export(app, "mp3", allow_partial=True)
    check("a preview of the new clip does not make the final current",
          (current(app)["mp3"], app.send("GET", DOWNLOADS["mp3"]).status_code, current(app, "preview")["mp3"]),
          (False, 409, True))
    export(app, "mp3")
    check("a new final is", (current(app)["mp3"], app.send("GET", DOWNLOADS["mp3"]).status_code), (True, 200))
    old = app.get("/api/exports")["final"]["mp3"]["path"]
    gen(app, bad["uid"])
    again = line_with(app, paragraph(2))
    check("a new take of the accepted line fails again and is not accepted by the old acceptance",
          (again["check"]["state"], again["check_blocks"]), ("failed", True))
    check("so the final is refused", refusals(app), every((409, "unready")))
    check("the refused exports leave the final of before", app.get("/api/exports")["final"]["mp3"]["path"], old)
    check("an old take and state cannot be accepted for it", accept(app, bad).status_code, 409)


# --- Without TinyASR ---------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def real_hearing(hub):
    """Apps started within hear with TinyASR from the Hugging Face folder `hub`, not with the fake of the runner."""
    before = {name: os.environ.get(name) for name in ("PYTHONPATH", "HF_HOME")}
    os.environ.pop("PYTHONPATH", None)
    os.environ["HF_HOME"] = str(hub)
    try:
        yield
    finally:
        for name, value in before.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value


def settled(app, seconds=900):
    """The lines, once no clip waits for its check."""
    def ended():
        rows = app.lines()
        busy = any((r.get("check") or {}).get("state") in ("pending", "checking") for r in rows)
        return None if busy else rows
    return harness.until("every clip check ends", ended, seconds)


@speaking
def case_hearing_down(check, fakes, work):
    """The app's own TinyASR finds no model: nothing that nobody heard goes into a final."""
    (work / "no-models").mkdir()
    with real_hearing(work / "no-models"):
        app = make_project(fakes, work / "root", "plain", checks=True)
        job = app.wait(app.start_render())
        rows = settled(app, 120)
        check("the render makes its clips and says that nobody heard them",
              (job["state"], job["outputs"]["done"], job["outputs"]["unverified"]), ("succeeded", len(rows), len(rows)))
        check("every line is unchecked and blocks", {(r["check"]["state"], r["check_blocks"]) for r in rows},
              {("unverified", True)})
        print(f"    why: {next(iter(job['outputs']['reasons'].values()))[:300]}", flush=True)
        check("no final is made", refusals(app), every((409, "unready")))
        again = app.wait(app.post("/api/check_clips", {})["job_id"])
        check("a check of the clips fails and says why", again["state"], "failed")
        print(f"    error: {str(again['error'])[:300]}", flush=True)
        check("still no final", refusals(app), every((409, "unready")))
        check("a preview is made", refusals(app, allow_partial=True), every(200))
        listed = app.get("/api/exports")
        check("and is no final", (sorted(listed["preview"]), listed["final"], downloads(app)),
              (sorted(ENDPOINTS), {}, every(404)))
        check("unheard clips can be accepted by the user", [accept(app, r).status_code for r in settled(app, 120)],
              [200] * len(rows))
        for kind in ENDPOINTS:
            export(app, kind)
            check_export(check, app, "final", kind, Book(app.root), TITLE)


# --- The finished projects of the four books --------------------------------------------------------------------------

PROJECT = ("state.json", "chunks.json", "annotated_script.json", "voice_config.json", "script_sources.json",
           "text_check.json", "review_result.json", "character_guide.json", "persona_lines.json",
           "persona_progress.json", "recognition_variants.json", "voice_descriptions.json", "uploads", "voicelines",
           "designed_voices",
           "clone_voices", "persona_refs", "exports")


def copy_project(name, root, tts=None):
    """A data root with copies of the project of this book; `tts`: settings of its config that differ."""
    source = BOOKS / name / "knyholos"
    root.mkdir(parents=True)
    for part in PROJECT:
        if (source / part).is_dir():
            shutil.copytree(source / part, root / part)
        elif (source / part).is_file():
            shutil.copy2(source / part, root / part)
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    state["input_file_path"] = str(root / "uploads" / Path(state["input_file_path"]).relative_to(source / "uploads"))
    (root / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    config = json.loads((source / "app" / "config.json").read_text(encoding="utf-8"))
    config["tts"].update(tts or {})
    (root / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    (root / harness.paths.TEST_MARKER).write_bytes(b"")
    return root


def artifacts(app, name, work):
    """Keep the finals of `app` under WORK/artifacts and print their digests."""
    (work / "artifacts").mkdir(exist_ok=True)
    for kind, entry in app.get("/api/exports")["final"].items():
        path = work / "artifacts" / f"{name}.{'zip' if kind == 'audacity' else kind}"
        shutil.copy2(app.path(entry["path"]), path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"    artifact {path.name}: {os.path.getsize(path)} bytes, {entry['duration_s']:.3f} s, sha256 {digest}",
              flush=True)


def finals_of(name):
    def case(check, fakes, work):
        app = App(copy_project(name, work / "root"), fakes)
        rows = app.lines()
        book = Book(app.root)
        states = collections.Counter(((r.get("check") or {}).get("state"), bool((r.get("check") or {}).get("accepted")))
                                     for r in rows)
        print(f"    {len(rows)} lines, {len(book.rows)} with a word, checks (state, accepted): {dict(states)}", flush=True)
        check("every line with a word has a current clip whose check passed, is exempt or was accepted",
              [r["id"] for r in rows if any(map(str.isalnum, r["text"])) and not
               (r["status"] == "done" and not r["check_blocks"])], [])
        old = app.get("/api/exports")["final"]
        print(f"  -- the finals made before ({', '.join(sorted(old))})", flush=True)
        for kind in sorted(old):
            title = probe(app.path(old[kind]["path"]))["format"].get("tags", {}).get("title") if kind == "m4b" else None
            check_export(check, app, "final", kind, book, title)
        print("  -- new finals by this app", flush=True)
        for kind in ENDPOINTS:
            export(app, kind)
            check_export(check, app, "final", kind, book, TITLE)
        artifacts(app, name, work.parent)
    case.__doc__ = f"The finals of {name}: MP3, M4B and the Audacity zip."
    return case


# --- Spoiled clips, judged by the real TinyASR ------------------------------------------------------------------------

def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def spoil(clip, other, folder, stem):
    """{variant: path} of `clip`: its copies spoiled by ffmpeg, the clip itself, and `other`, the clip of another line."""
    info = sf.info(clip)
    seconds, pcm = info.frames / info.samplerate, ("-c:a", "pcm_s16le")
    made = {variant: folder / f"{stem}_{variant}.wav"
            for variant in ("good", "clipped", "repeated whole", "repeated end", "cut short", "silent", "other words")}
    shutil.copy2(clip, made["good"])
    ffmpeg("-i", clip, "-af", "volume=30dB", *pcm, made["clipped"])
    ffmpeg("-i", clip, "-i", clip, "-filter_complex", "[0]apad=pad_dur=0.3[a];[a][1]concat=n=2:v=0:a=1", *pcm,
           made["repeated whole"])
    ffmpeg("-i", clip, "-i", clip, "-filter_complex",
           f"[0]apad=pad_dur=0.3[a];[1]atrim=start={0.65 * seconds:.3f},asetpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=0:a=1",
           *pcm, made["repeated end"])
    ffmpeg("-i", clip, "-t", f"{0.6 * seconds:.3f}", *pcm, made["cut short"])
    ffmpeg("-i", clip, "-af", "volume=0", *pcm, made["silent"])
    shutil.copy2(other, made["other words"])
    return made


def known_good(root, count=3):
    """The first lines of 8 words or more whose clip passed its check, short enough for one pass of Drama 3, of different
    speakers where the book has them."""
    rows = json.loads((root / "chunks.json").read_text(encoding="utf-8"))
    good = [r for r in rows if (r.get("check") or {}).get("state") == "passed" and len(r["text"].split()) >= 8
            and len(r["text"]) <= 200]
    chosen, seen = [], set()
    for row in good:
        if row["speaker"] not in seen:
            chosen.append(row)
            seen.add(row["speaker"])
    chosen += [r for r in good if r not in chosen]
    return chosen[:count]


def place_take(root, uid, clip):
    """Make `clip` the current take of the line, as the app stores one: a file of its own, its size, a new clip_version,
    and no check yet."""
    path = root / "chunks.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    row = next(r for r in rows if r["uid"] == uid)
    take = uuid.uuid4().hex[:len(row["clip_version"])]
    name = f"voicelines/voiceline_{uid}_spoiled_{uuid.uuid4().hex[:12]}.wav"
    shutil.copyfile(clip, root / name)
    row.update(audio_path=name, clip_version=take, clip_bytes=os.path.getsize(clip))
    row.pop("check", None)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def verdict(row):
    check = row.get("check") or {}
    return {"state": check.get("state"), "reason": check.get("reason"), "heard": check.get("heard"),
            "blocks": row["check_blocks"]}


# (book, how its takes get in, the check that hears them, settings)
SPOILED = [("book1", "render", "whole line", "Russian", {}),
           ("book2", "render", "whole line", "English", {"clone_engine": "drama3"}),
           ("book3", "place", "ending", "Russian", {}),
           ("book2", "place", "ending", "English", {}),
           ("book4", "place", "ending", "English", {})]
# What the app says it finds. A repeated phrase may be written once by speech recognition, and nothing claims to find clipping.
MUST_NOT_PASS = ("cut short", "silent", "other words")


@speaking
def case_spoiled(check, fakes, work):
    """Clipped, repeated, cut short, silent and wrong clips made from good ones, heard by the real TinyASR on the CPU."""
    table = []
    with real_hearing(MODELS / "huggingface"):
        for number, (name, way, policy, language, tts) in enumerate(SPOILED):
            print(f"  -- {name}, {language}, {policy} check", flush=True)
            folder = work / f"{number}-{name}"
            root = copy_project(name, folder / "root", {**tts, "check_retry_passes": 0, "check_clips": True,
                                                       "drama3_url": f"{fakes.url}/drama3"})
            lines = known_good(root)
            variants = {row["uid"]: spoil(root / row["audio_path"], root / lines[(n + 1) % len(lines)]["audio_path"],
                                          folder, f"line{row['id']}") for n, row in enumerate(lines)}
            found = collections.defaultdict(dict)
            clipping = {}
            for uid, made in variants.items():
                samples, _ = sf.read(made["clipped"], dtype="int16")
                clipping[uid] = float(np.mean(np.abs(samples.astype(np.int32)) >= 32760))
            app = App(root, fakes) if way == "render" else None
            for variant in next(iter(variants.values())):
                if way == "render":
                    for row in lines:
                        fakes.give[row["text"]] = variants[row["uid"]][variant]
                        job = gen(app, row["uid"])
                        now = next(r for r in app.lines() if r["uid"] == row["uid"])
                        if job["state"] != "succeeded" and now["status"] != "done":
                            found[variant][row["uid"]] = {"state": "render failed", "reason": str(now.get("error")),
                                                          "heard": None, "blocks": True}
                        else:
                            found[variant][row["uid"]] = verdict(now)
                else:
                    if app:
                        app.kill()
                    for uid in variants:
                        place_take(root, uid, variants[uid][variant])
                    app = App(root, fakes)
                    app.wait(app.post("/api/check_clips", {"uids": list(variants)})["job_id"])
                    for row in settled(app):
                        if row["uid"] in variants:
                            found[variant][row["uid"]] = verdict(row)
                for row in lines:
                    got = found[variant][row["uid"]]
                    print(f"    line {row['id']} {variant}: {got['state']} {got['reason'] or ''} | heard: "
                          f"{str(got['heard'])[:100]}", flush=True)
                    table.append({"book": name, "language": language, "check": policy, "line": row["id"],
                                  "variant": variant, "text": row["text"], **got,
                                  "full_scale_share": clipping[row["uid"]] if variant == "clipped" else None})
            for variant, results in found.items():
                passed = sum(r["state"] == "passed" for r in results.values())
                if variant == "good":
                    check(f"{variant}: the {len(results)} known good clips pass", passed, len(results))
                elif variant in MUST_NOT_PASS:
                    check(f"{variant}: none of {len(results)} passes", passed, 0)
                else:
                    print(f"    note {variant}: {passed} of {len(results)} pass", flush=True)
                if variant != "good":
                    check(f"{variant}: a clip that did not pass keeps the book out of a final",
                          [uid for uid, r in results.items() if r["state"] != "passed" and not r["blocks"]], [])
            if app:
                blocked = [r["uid"] for r in app.lines() if r["check_blocks"]]
                if blocked:
                    check("the final names every clip that blocks", set(blocked) <= set(
                        app.send("POST", "/api/merge", {}).json().get("unready", {})), True)
                app.kill()
    (work / "spoiled.json").write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")


# --- Run ---------------------------------------------------------------------------------------------------------------

def main():
    global BOOKS, MODELS
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--books", type=Path)
    parser.add_argument("--models", type=Path)
    given, rest = parser.parse_known_args()
    sys.argv[1:] = rest
    BOOKS, MODELS = given.books and given.books.resolve(), given.models and given.models.resolve()
    cases = {"timeline": case_timeline, "gates": case_gates, "hearing_down": case_hearing_down}
    if BOOKS:
        cases.update({name: finals_of(name) for name in NAMES})
        if MODELS:
            cases["spoiled"] = case_spoiled
    run_cases(cases)


if __name__ == "__main__":
    main()
