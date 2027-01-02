"""G1, isolation and state: two books in one data root, processes killed while they write, damaged files, failed uploads and
the requests of a page that still shows another book. Projects are made through the API with fake model servers (harness.py).

  <python> -B qualification/g1_state.py [--work DIR] [CASE...]"""
import contextlib
import glob
import hashlib
import json
import os
import random
import re
import socket
import subprocess
import threading
import time
from collections import Counter

from harness import EN_BOOK, RU_BOOK, App, in_use, run_cases, until

# --- Which files belong to what ------------------------------------------------------------------------------------------

LINES = r"chunks\.json|text_check\.json"
CLIPS = r"voicelines/.+"
VOICES = r"voice_config\.json"
DESCRIPTIONS = r"voice_descriptions\.json"
LIBRARY = r"(designed_voices|clone_voices)/.+"      # of the app, whatever project is open
AUTO = r"projects/auto-[\d-]+/.+"                   # a backup, and the oldest that it pushes out
SCRIPT = r"annotated_script\.json|script_sources\.json|script_progress\.json|\.stage_run\.json"
# What a saved project holds and an open replaces: the lines and everything that was made from them, the voices with the
# clips they name, the book, and the settings.
PROJECT = "|".join([LINES, CLIPS, VOICES, DESCRIPTIONS, SCRIPT, r"exports/.+|state\.json|config\.json|recognition_variants\.json"
                    r"|character_guide\.json|review_\w+\.json|persona_\w+\.json|persona_refs/.+|m4b_cover\.jpg"])
# {operation: the files that it may write, change or delete}
MAY_CHANGE = {
    "upload": rf"uploads/.+|state\.json|recognition_variants\.json|exports/.+|{VOICES}|{DESCRIPTIONS}|{AUTO}",
    "script": rf"{SCRIPT}|{LINES}|state\.json|{AUTO}",       # state.json has the narration mode
    "voices": f"{VOICES}|{LIBRARY}",
    "edit": LINES,
    "render": f"{LINES}|{CLIPS}",
    "export": rf"exports/.+|audiobooks/.+|{LINES}",      # audiobooks/: the copy of the export
    "settings": r"config\.json",
    "save": r"projects/{name}/.+",
    "open": f"{PROJECT}|{LIBRARY}|uploads/.+|{AUTO}",
    "read": LINES,          # the first read of a new script makes its lines
}
# A restore of clips or a book that are there already changes nothing: these files must stay as they are, too.
KEPT_BY_OPEN = r"designed_voices/.+|clone_voices/.+|uploads/.+"


def changed(before, after):
    return sorted(rel for rel in before.keys() | after.keys() if before.get(rel) != after.get(rel))


class Watch:
    """Runs operations on the app and collects the files that one changed without a right to."""

    def __init__(self, app):
        self.app, self.outside, self.operations = app, {}, 0

    def __call__(self, operation, work, name=""):
        before = self.app.digests()
        result = work()
        allowed = MAY_CHANGE[operation].replace("{name}", re.escape(name))
        bad = [rel for rel in changed(before, self.app.digests()) if not re.fullmatch(allowed, rel)]
        if bad:
            self.outside[f"{self.operations} {operation} {name}".strip()] = bad
        self.operations += 1
        return result


def project(app):
    """The working project: {path: sha256} of its files, and what the app shows of it. The clips of a book that was replaced
    lie in voicelines/ until a project is opened; no line names them, and a save leaves them out."""
    shown = {"lines": app.lines(), "voices": app.get("/api/voices"), "exports": app.get("/api/exports"),
             "config": app.get("/api/config")}
    status = app.get("/api/project/status")
    shown["status"] = {key: status[key] for key in ("lines", "narration", "interrupted_open", "error")}
    if shown["lines"]:
        shown["text check"] = app.get("/api/text_check")["discrepancies"]
    files = app.digests()
    named = {voice.get("ref_audio") for voice in (app.json("voice_config.json") if "voice_config.json" in files else {}).values()}
    named |= {line.get("audio_path") for line in shown["lines"]}
    book = os.path.relpath(app.json("state.json")["input_file_path"], app.root).replace(os.sep, "/")
    return {"files": {rel: sha for rel, sha in files.items() if rel in named or rel == book or re.fullmatch(PROJECT, rel)
                      and not re.fullmatch(rf"{CLIPS}|\.stage_run\.json", rel)}, **shown}


def differences(found, expected):
    """What of two projects (project) differs; of the files, which."""
    return [key if key != "files" else f"files {changed(expected['files'], found['files'])[:6]}"
            for key in sorted(expected.keys() | found.keys()) if found.get(key) != expected.get(key)]


def compare(check, what, app, expected):
    """The working project is the one of `expected` (project), file by file and as the app shows it."""
    different = differences(project(app), expected)
    return check(f"{what}: {len(expected['files'])} files, {len(expected['lines'])} lines, their voices, exports and settings"
                 " are those that were saved", different, [])


# What a project holds besides the lines, voices and exports. The app makes these in runs that a case does not do.
EXTRA_FILES = ("recognition_variants.json", "character_guide.json", "voice_descriptions.json", "persona_lines.json", "persona_progress.json",
               "persona_refs/NARRATOR.json", "review_progress.json", "review_result.json", "m4b_cover.jpg")


def extras(app):
    """Give the working project each of EXTRA_FILES, with content of its own book: the cover through the app, the others
    written as the app would hold them."""
    book = os.path.basename(app.json("state.json")["input_file_path"])
    source = app.get("/api/config")["source_id"]
    os.makedirs(app.path("persona_refs"), exist_ok=True)
    texts = {"description": book, "ref_text": book, "voice_traits": "", "edited": True, "by_model": None}
    content = {"recognition_variants.json": {"KR-7": [book]}, "character_guide.json": {"source_id": source, "guide": [{"label": book}]},
               "voice_descriptions.json": {"NARRATOR": texts}}
    for rel in EXTRA_FILES[:-1]:
        app.write(rel, json.dumps(content.get(rel, {"of": f"{rel} of {book}"}), ensure_ascii=False).encode())
    cover = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=0x{hashlib.sha256(book.encode()).hexdigest()[:6]}:s=64x64",
                            "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", "-"], capture_output=True, check=True).stdout
    app.post("/api/m4b_cover", files={"file": ("cover.jpg", cover, "image/jpeg")})


def strangers(app, other):
    """What in the working project is from the book of `other` (the uids and files of its lines)."""
    lines = app.lines()
    uids = Counter(line["uid"] for line in lines)
    found = [f"uid {uid} twice" for uid, n in uids.items() if n > 1]
    found += [f"uid {uid}" for uid in uids if uid in other["uids"]]
    found += [f"clip {line['audio_path']}" for line in lines if any(uid in (line.get("audio_path") or "") for uid in other["uids"])]
    for name in ("chunks.json", "annotated_script.json", "voice_config.json", "state.json", "exports/exports.json", "text_check.json",
                 *EXTRA_FILES[:-1]):
        if os.path.isfile(app.path(name)):
            text = app.read(name).decode()
            found += [f"{name} names {mark}" for mark in other["marks"] if json.dumps(mark, ensure_ascii=False)[1:-1] in text]
    digests = app.digests()
    found += [f"{rel} is that of the other book" for rel in EXTRA_FILES if digests.get(rel) in other.get("extras", ())]
    missing = [line["audio_path"] for line in lines if line.get("audio_path") and not os.path.isfile(app.path(line["audio_path"]))]
    return found + [f"missing {path}" for path in missing]


def marks(app):
    """What only this book has: its uids, its folder in uploads/ and its reference clips."""
    source = app.get("/api/config")["source_id"]
    clips = {voice["ref_audio"] for voice in app.json("voice_config.json").values() if voice.get("ref_audio")}
    digests = app.digests()
    return {"uids": {line["uid"] for line in app.lines()}, "marks": {source, *clips},
            "extras": {digests[rel] for rel in EXTRA_FILES if rel in digests}}


def save(app, name, overwrite=False):
    return app.post("/api/projects/save", {"name": name, "overwrite": overwrite})


def open_project(app, name):
    return app.post(f"/api/projects/{name}/open")


# --- Projects -------------------------------------------------------------------------------------------------------------

def line_faults(expected, found):
    """How the lines `found` differ from the lines `expected` (both as GET /api/chunks gives them), line by line by uid."""
    want, got = ({line["uid"]: line for line in lines} for lines in (expected, found))
    faults = [f"{uid} is gone" for uid in want.keys() - got.keys()] + [f"{uid} is new" for uid in got.keys() - want.keys()]
    faults += [f"line {got[uid]['id']}: {key} is {got[uid].get(key)!r}, not {want[uid].get(key)!r}" for uid in want.keys() & got.keys()
               for key in sorted(want[uid].keys() | got[uid].keys()) if want[uid].get(key) != got[uid].get(key)]
    if not faults and list(want) != list(got):
        faults.append("the order of the lines is another")
    return faults


class LineEdits:
    """Sends changes of single lines. After each, the lines must be those before it with exactly what was sent; what
    differs is in `faults`."""

    def __init__(self, app):
        self.app, self.lines, self.faults = app, app.lines(), []

    def change(self, uid, **fields):
        self.app.post(f"/api/chunks/{uid}", fields)
        line = self.lines[self._row(uid)]
        if line["status"] == "done" and fields.keys() & {"text", "instruct", "speaker"}:
            line["status"] = "pending"      # its clip is of other words
            line.pop("error", None)
        line.update(fields)
        if "text" in fields:
            line["has_word"] = True
        self._compare(f"{', '.join(fields)} of line {line['id']}")

    def insert(self, after):
        """The uid of the new line, which the app names."""
        row = self._row(after)
        self.app.post(f"/api/chunks/{after}/insert")
        uid = self.app.lines()[row + 1]["uid"]
        self.lines.insert(row + 1, {"uid": uid, "speaker": self.lines[row]["speaker"], "text": "", "instruct": "", "status": "pending",
                                    "audio_path": None, "check_blocks": False, "has_word": False})
        self._compare(f"a line inserted after line {row}")
        return uid

    def delete(self, uid):
        gone = self.lines.pop(self._row(uid))
        reply = self.app.ok("DELETE", f"/api/chunks/{uid}")["deleted"]
        if reply["text"] != gone["text"]:
            self.faults.append(f"the delete of line {gone['id']} replied with another line")
        self._compare(f"line {gone['id']} deleted")

    def _row(self, uid):
        return next(n for n, line in enumerate(self.lines) if line["uid"] == uid)

    def _compare(self, what):
        for n, line in enumerate(self.lines):
            line["id"] = n
        found = self.app.lines()
        self.faults += [f"{what}: {fault}" for fault in line_faults(self.lines, found)]
        self.lines = found


def make_edits(app):
    """What a person changes in the lines: a direction, a pause, a relabel, a line inserted and one deleted with its text
    moved into the next, and an approved difference with the book. Returns how the lines differ, after each, from those
    before it with exactly what was sent."""
    editor = LineEdits(app)
    lines = [dict(line) for line in editor.lines]
    editor.change(lines[13]["uid"], instruct="Slowly, with a smile.")
    editor.change(lines[14]["uid"], pause_after=900)
    editor.change(lines[-1]["uid"], speaker=lines[17]["speaker"])
    editor.change(editor.insert(lines[14]["uid"]), text="Конец первой сцены.", speaker="NARRATOR")
    editor.delete(lines[3]["uid"])
    editor.change(lines[4]["uid"], text=f"{lines[3]['text']} {lines[4]['text']}")
    differences = app.get("/api/text_check")["discrepancies"]
    app.post("/api/text_check/approve", {"ids": [d["id"] for d in differences], "note": "a line of the reader"})
    return editor.faults + [f"the approval: {fault}" for fault in line_faults(editor.lines, app.lines())]


def lines_and_clips(app):
    """{uid: (the line, the sha256 of the file of its clip)}."""
    digests = app.digests()
    return {line["uid"]: (line, digests.get(line.get("audio_path"))) for line in app.lines()}


def only_these(check, what, app, asked, work):
    """Run `work`, which may change the lines `asked` (uids): the others, and their clips, stay the same."""
    before = lines_and_clips(app)
    result = work()
    after = lines_and_clips(app)
    check(f"{what}: of the {len(before.keys() - set(asked))} lines that were not asked for, those that changed or whose clip did",
          sorted(uid for uid in before.keys() | after.keys() if uid not in asked and before.get(uid) != after.get(uid))[:8], [])
    return result


def finished_project(app, book=RU_BOOK):
    app.upload(book)
    app.make_script()
    app.make_voices()
    extras(app)
    app.render()
    app.finish()


ENGLISH = {"language": "English", "tts": {"pause_between_speakers_ms": 700, "clone_instruct_mode": "line_and_traits"}}


# --- Cases ----------------------------------------------------------------------------------------------------------------

def round_trip(check, fakes, work):
    """Books A and B in one data root: A saved at four points, B over it, each opened again; B open in a second app."""
    other = App(work / "other", fakes, "English")
    finished_project(other, EN_BOOK)
    save(other, "b")
    idle = other.digests()

    app = App(work / "app", fakes)
    watch, saved = Watch(app), {}

    def keep(name):
        watch("save", lambda: save(app, name), name)
        saved[name] = project(app)
    watch("upload", lambda: app.upload(RU_BOOK))
    keep("a_empty")
    watch("script", app.make_script)
    watch("read", app.lines)
    watch("voices", app.make_voices)
    extras(app)
    check("each edit changes what it sent, and no other line", watch("edit", lambda: make_edits(app)), [])
    edited = app.lines()
    keep("a_edited")

    def render(positions, what):
        asked = [line["uid"] for n, line in enumerate(app.lines()) if n in positions]
        only_these(check, what, app, asked, lambda: watch("render", lambda: app.render(positions)))

    def export(what):
        only_these(check, what, app, [], lambda: watch("export", app.finish))
    render(range(30), "the render of 30 lines of A")
    keep("a_partly")
    render(range(30, len(edited)), "the render of the rest of A")
    export("the finals of A")
    keep("a_completed")
    a = marks(app)
    check("the four projects of A: (lines, rendered lines, current finals)",
          {name: (len(p["lines"]), sum(line["status"] == "done" for line in p["lines"]),
                  sorted(kind for kind, final in p["exports"]["final"].items() if final and final["current"]))
           for name, p in saved.items()},
          {"a_empty": (0, 0, []), "a_edited": (len(edited), 0, []), "a_partly": (len(edited), 30, []),
           "a_completed": (len(edited), len(edited), ["m4b", "mp3"])})

    watch("upload", lambda: app.upload(EN_BOOK))
    watch("settings", lambda: app.post("/api/config", ENGLISH))
    watch("script", app.make_script)
    watch("read", app.lines)
    check("the script of B has no voice of A", [v["name"] for v in app.get("/api/voices") if v["has_voice"]], [])
    watch("voices", app.make_voices)
    extras(app)
    render(range(len(app.lines())), "the render of B")
    export("the finals of B")
    keep("b")
    b = marks(app)
    check("nothing of A is in the project of B", strangers(app, a), [])
    held = {name: {rel.removeprefix(f"projects/{name}/files/") for rel in app.digests() if rel.startswith(f"projects/{name}/files/")}
            for name in saved}
    check(f"of the {len(EXTRA_FILES)} other files of a project, those that each saved one holds",
          {name: len(files & set(EXTRA_FILES)) for name, files in held.items()}, {**dict.fromkeys(saved, len(EXTRA_FILES)), "a_empty": 0})

    order = ["a_partly", "b", "a_empty", "a_completed", "b", "a_edited", "a_completed", "a_partly", "b"]
    for name in order:
        before = app.digests()
        watch("open", lambda: open_project(app, name))
        after = app.digests()
        touched = [rel for rel in changed(before, after) if re.fullmatch(KEPT_BY_OPEN, rel)]
        unnamed = {rel for rel in after if rel.startswith("voicelines/")} - {line.get("audio_path") for line in app.lines()}
        if touched or unnamed:
            check(f"open {name}: changed libraries and books, clips that no line names", (touched, unnamed), ([], set()))
        compare(check, f"open {name}", app, saved[name])
        if name != "a_empty":
            check(f"open {name}: no uid twice, and nothing of the other book", strangers(app, b if name[0] == "a" else a), [])

    editor = LineEdits(app)
    watch("edit", lambda: editor.change(editor.lines[2]["uid"], instruct="An edit that nobody saved."))
    check("that edit changes what it sent, and no other line", editor.faults, [])
    unsaved = project(app)
    backup = watch("open", lambda: open_project(app, "a_partly"))["backup"]
    app.restart()
    compare(check, "after a restart, a_partly", app, saved["a_partly"])
    watch("open", lambda: open_project(app, backup))
    compare(check, "the backup that an open made, with the unsaved edit", app, unsaved)
    watch("open", lambda: open_project(app, "a_partly"))
    render(range(30, len(edited)), "a_partly goes on")
    check("a_partly goes on: every line has a clip", {line["status"] for line in app.lines()}, {"done"})
    check(f"{watch.operations} operations: the files that one changed and may not", watch.outside, {})
    check("the files of the second app, which had B open meanwhile", changed(idle, other.digests()), [])


# --- Kills

def sizes(app, pattern):
    """{name: bytes} of the files that match, as they are on the disk now."""
    found = {}
    for path in glob.glob(app.path(pattern), include_hidden=True):
        with contextlib.suppress(OSError):
            found[os.path.basename(path)] = os.path.getsize(path)
    return found


def stuck(app):
    """Whether an upload waits for a file in use: its journal is there, and a temporary file of a write stays."""
    def temporary():
        return {*sizes(app, ".tmp_*"), *sizes(app, "exports/.tmp_*")}
    if not os.path.exists(app.path(".project_open.json")) or not (first := temporary()):
        return False
    time.sleep(0.2)
    return bool(first & temporary())


def in_background(work):
    """`work` in a thread; what it raises is expected, since its app is killed."""
    def quiet():
        with contextlib.suppress(Exception):
            work()
    thread = threading.Thread(target=quiet, daemon=True)
    thread.start()
    return thread


def kill_clip_store(check, fakes, work):
    """The app killed 12 times while it stores a clip: in the write of its WAV, before its move, before its line has it."""
    app = App(work / "app", fakes)
    app.upload(RU_BOOK)
    app.make_script()
    app.make_voices()
    check("each edit changes what it sent, and no other line", make_edits(app), [])
    save(app, "before")
    prior, texts = project(app), [line["text"] for line in app.lines()]
    fakes.delay["drama3"] = 0.15
    hits, edits, lost, outside = Counter(), {}, [], []
    for n in range(12):
        moment = ("writing", "moving", "recording")[n % 3]
        lines = app.lines()
        finished = sum(line["status"] == "done" for line in lines)
        pending = [i for i, line in enumerate(lines) if line["status"] != "done"][:5]
        before = app.digests()
        with fakes.hold("drama3") as arrived:
            app.start_render(pending)
            until("the first request", arrived.is_set)
            uid = lines[-1 - n]["uid"]
            app.post(f"/api/chunks/{uid}", {"instruct": f"Edit {n}."})      # answered with 200: it must stay
            edits[uid] = f"Edit {n}."
        # Some clips of the render are stored first, so that it is not always its first one.
        until(f"{n % 4} clips", lambda: sum(line["status"] == "done" for line in app.lines()) >= finished + n % 4)
        fakes.long = moment != "recording"
        if moment == "recording":
            with fakes.hold("drama3") as arrived:       # the line is marked as being rendered before its request
                until("a request", arrived.is_set)
                time.sleep(0.1)
                lines_file = in_use(app.path("chunks.json"))
            with lines_file:
                proof = until("a new chunks.json beside a clip that no line has", lambda: sizes(app, ".tmp_*.json") and (
                    set(sizes(app, "voicelines/*.wav")) - {os.path.basename(line.get("audio_path") or "") for line in app.json("chunks.json")}))
                app.kill()
        else:
            wav = until("the file of a clip", lambda: list(sizes(app, "temp_*.wav")))[0]
            if moment == "moving":
                with in_use(app.path(wav)):
                    until("the whole WAV", lambda: sizes(app, wav).get(wav) == fakes.LONG_BYTES)
                    time.sleep(0.05 * (n % 4))
                    app.kill()
                proof = sizes(app, wav).get(wav) == fakes.LONG_BYTES
            else:
                time.sleep(0.03 * (n % 4))
                proof = sizes(app, wav).get(wav) == 0       # Windows shows the size when the write has ended
                app.kill()
        fakes.long = False
        hits[moment] += bool(proof)
        kept = {line["uid"]: line["audio_path"] for line in app.json("chunks.json") if line["status"] == "done"}

        app.start()
        now = app.lines()
        lines = {line["uid"]: line for line in now}
        lost += [f"kill {n}: {uid}" for uid, instruct in edits.items() if lines[uid]["instruct"] != instruct]
        lost += [f"kill {n}: the clip of {uid}" for uid, clip in kept.items()
                 if (lines[uid]["status"], lines[uid]["audio_path"]) != ("done", clip) or not os.path.isfile(app.path(clip))]
        lost += [f"kill {n}: only {len(kept)} finished lines of {finished + n % 4}"] if len(kept) < finished + n % 4 else []
        lost += [f"kill {n}: the lines are others"] if [line["text"] for line in now] != texts or len(lines) != len(now) else []
        lost += [f"kill {n}: {line['uid']} is {line['status']}" for line in now if line["status"] not in ("done", "pending")]
        after, clips = app.digests(), {line.get("audio_path") for line in now}
        outside += [f"kill {n} ({moment}): {rel}" for rel in changed(before, after) if not re.fullmatch(f"{LINES}|{CLIPS}", rel)]
        outside += [f"kill {n} ({moment}): {rel} belongs to no line" for rel in after if rel.startswith("voicelines/") and rel not in clips]
    check("kills that hit the write, by what was on the disk after them", dict(hits), {"writing": 4, "moving": 4, "recording": 4})
    check("saved edits, finished clips and lines that a kill lost", lost, [])
    check("files that a kill left or changed beside the lines and their clips", outside, [])
    fakes.delay.clear()
    app.render([i for i, line in enumerate(app.lines()) if line["status"] != "done"])
    app.finish()
    check("then the lines without a clip are rendered and the final is made",
          (Counter(line["status"] for line in app.lines()), app.get("/api/exports")["final"]["mp3"]["current"]),
          (Counter(done=len(texts)), True))
    open_project(app, "before")
    compare(check, "the project saved before the kills", app, prior)


def kill_save(check, fakes, work):
    """The app killed while it saves a project: 10 times under a new name, 10 times over a saved one, 4 times between the two
    renames of an overwrite."""
    app = App(work / "app", fakes)
    finished_project(app)
    save(app, "one")
    one = project(app)
    app.post(f"/api/chunks/{app.lines()[5]['uid']}", {"instruct": "The second state."})
    began = time.time()
    save(app, "two")
    took = time.time() - began
    two, hits, wrong, tries, kept = project(app), Counter(), [], 0, Counter()
    for kind, wanted in (("new", 10), ("over", 10), ("renames", 4)):
        while hits[kind] < wanted and tries < 100:
            tries += 1
            open_project(app, "one")
            save(app, "prior", overwrite=True)
            open_project(app, "two")
            working = {rel: sha for rel, sha in app.digests().items() if not rel.startswith("projects/")}
            request = in_background(lambda: save(app, "new" if kind == "new" else "prior", overwrite=True))
            folder = until("the folder of the new revision", lambda: glob.glob(app.path("projects/.tmp-*"), include_hidden=True))[0]
            if kind == "renames":
                file = os.path.join(folder, "files", "chunks.json")
                until("a file of it", lambda: os.path.isfile(file))
                with in_use(file):
                    until("the old revision is moved aside", lambda: not os.path.exists(app.path("projects/prior")))
                    app.kill()
            else:
                time.sleep(took * random.random())
                app.kill()
            request.join(30)
            left = [name for name in os.listdir(app.path("projects")) if name.startswith(".")]
            hit = any(name.startswith(".old-" if kind == "renames" else ".tmp-") for name in left)
            hits[kind] += hit

            app.start()
            what = f"{kind}, try {tries}"
            if bad := [rel for rel in changed(working, app.digests()) if not rel.startswith("projects/")]:
                wrong.append(f"{what}: the working project has other files: {bad}")
            if left := [name for name in os.listdir(app.path("projects")) if name.startswith(".")]:
                wrong.append(f"{what}: {left} stay")
            listed = {p["name"]: p.get("damaged") for p in app.get("/api/projects") if p.get("kind") != "auto"}
            finished = kind == "new" and not hit
            if listed != dict.fromkeys(["one", "two", "prior", *["new"] * finished]):
                wrong.append(f"{what}: the saved projects are {listed}")
            open_project(app, "prior")
            state = project(app)
            kept["one"] += state == one
            kept["two"] += state == two
            if state != one and (state != two or kind != "over" or hit):
                wrong.append(f"{what}, hit {bool(hit)}: prior is not the project that was saved; it differs from the old one in "
                             f"{differences(state, one)}, from the new one in {differences(state, two)}")
            if finished:
                app.ok("DELETE", "/api/projects/new")
    check(f"kills that hit the save, by its unfinished folder ({tries} kills; a save takes {took * 1000:.0f} ms)", dict(hits),
          {"new": 10, "over": 10, "renames": 4})
    check("after each kill the working project, the list and the prior revision, which was opened: faults", wrong, [])
    print(f"         (prior was the old project {kept['one']} times, the new one {kept['two']} times)")


def kill_open(check, fakes, work):
    """The app killed 14 times while it opens a project: with a file of the working project held, and at random times."""
    app = App(work / "app", fakes)
    finished_project(app)
    save(app, "a")
    a = project(app)
    app.upload(EN_BOOK)
    app.post("/api/config", ENGLISH)
    app.make_script()
    app.make_voices()
    extras(app)
    app.render(range(12))
    save(app, "b")
    refused, wrong, hits, mixed = {}, [], Counter(), 0
    held = ["annotated_script.json", "chunks.json", "voice_config.json", "script_sources.json", "exports/exports.json",
            "state.json", "config.json", "chunks.json"]
    for n, file in enumerate([*held, *[None] * 40]):
        if hits["held"] + hits["at a random time"] >= 14:
            break
        app.post(f"/api/chunks/{app.lines()[2]['uid']}", {"instruct": f"Edit {n} of B, not saved."})
        b = project(app)
        with in_use(app.path(file)) if file else contextlib.nullcontext():
            request = in_background(lambda: open_project(app, "a"))
            until("the open has begun", lambda: os.path.exists(app.path(".project_open.json")))
            if file:
                until("a copy that waits for the file", lambda: sizes(app, ".tmp_*") or sizes(app, "exports/.tmp_*"))
            else:
                time.sleep(0.1 * random.random())
            app.kill()
        request.join(30)
        hit = os.path.exists(app.path(".project_open.json"))
        hits["held" if file else "at a random time"] += hit
        app.start()
        what = f"kill {n} ({file or 'random'})"
        if not hit:
            newest = next(p["name"] for p in app.get("/api/projects") if p["kind"] == "auto")
            open_project(app, newest)
            continue
        journal = app.get("/api/project/status")["interrupted_open"]
        reply = app.send("GET", "/api/chunks")      # it may mark lines of the mix as pending
        uid = reply.json()[0]["uid"] if reply.status_code == 200 else "none"
        before = app.digests()
        files = {rel: before.get(rel) for rel in ("annotated_script.json", "chunks.json", "voice_config.json", "state.json", "config.json")}
        mixed += len({"a" if sha == a["files"].get(rel) else "b" for rel, sha in files.items()}) == 2
        for name, (method, path, body) in {
                "edit": ("POST", f"/api/chunks/{uid}", {"text": "x"}),
                "render": ("POST", "/api/generate_batch", {"uids": [uid], "chunks_version": "x", "voice_revision": "x"}),
                "script": ("POST", "/api/generate_script", {"source_id": "x", "only_failed": False}),
                "voices": ("POST", "/api/save_voice_config", {"revision": "x", "voices": {}}),
                "merge": ("POST", "/api/merge", {}), "save": ("POST", "/api/projects/save", {"name": "mix"}),
                "delete the project": ("DELETE", "/api/projects/a", None),
                "delete the backup": ("DELETE", f"/api/projects/{journal['backup']}", None)}.items():
            reply = app.send(method, path, body)
            refused.setdefault(name, set()).add((reply.status_code, "interrupted" in reply.text))
        if journal["revision"] != "a" or changed(before, app.digests()):
            wrong.append(f"{what}: {journal}, changed {changed(before, app.digests())}")
        if n % 2:
            open_project(app, "a")
            if project(app) != a:
                wrong.append(f"{what}: opened again, a is not as it was saved")
        open_project(app, journal["backup"])
        if project(app) != b:
            wrong.append(f"{what}: the backup is not B with its edit")
        if stray := [rel for rel in app.digests() if ".tmp" in rel]:
            wrong.append(f"{what}: {stray} stay")
    check("kills that hit the open, by its journal on the disk", sum(hits.values()) >= 14 and hits["held"] == len(held), True)
    check("of them with a working project that was a mix of both", mixed > 0, True)
    check("every request about the mix is refused (409, says why)", refused, {name: {(409, True)} for name in refused})
    check("after each kill: the project opened again, or its backup with the unsaved edit: faults", wrong, [])
    print(f"         ({dict(hits)}, a mix {mixed} times)")


# --- Damaged files, failed uploads

def corrupt(check, fakes, work):
    """chunks.json, voice_config.json and the manifest of a saved project cut in half, empty and of the wrong shape."""
    app = App(work / "app", fakes)
    finished_project(app)
    save(app, "good")
    save(app, "spare")
    good, page = project(app), app.lists()
    uid = page["uids"][3]
    requests_ = {
        "lines": ("GET", "/api/chunks", None), "voices": ("GET", "/api/voices", None), "routes": ("GET", "/api/routes", None),
        "text check": ("GET", "/api/text_check?force=true", None), "speaker checks": ("GET", "/api/speaker_checks", None),
        "edit": ("POST", f"/api/chunks/{uid}", {"instruct": "x"}), "insert": ("POST", f"/api/chunks/{uid}/insert", None),
        "delete": ("DELETE", f"/api/chunks/{uid}", None),
        "relabel": ("POST", "/api/speakers/relabel", {"old": "NARRATOR", "new": "N", "uids": page["uids"]}),
        "save voices": ("POST", "/api/save_voice_config", {"revision": page["voice_revision"], "voices": {"NARRATOR": {"seed": 5}}}),
        "render": ("POST", "/api/generate_batch", page), "render one": ("POST", f"/api/chunks/{uid}/generate", {"voice_revision": page["voice_revision"]}),
        "personas": ("POST", "/api/generate_personas", {}), "review": ("POST", "/api/review_script", None),
        "merge": ("POST", "/api/merge", {}), "exports": ("GET", "/api/exports", None),
        "impact": ("POST", "/api/config/impact", {"language": "English"}), "save": ("POST", "/api/projects/save", {"name": "damaged"}),
        "status": ("GET", "/api/project/status", None)}
    # Which of them need the file; the others work without it.
    uses = {"chunks.json": {"lines", "voices", "routes", "text check", "speaker checks", "edit", "insert", "delete", "relabel", "render", "render one",
                            "personas", "review", "merge", "exports", "impact", "save", "status"},
            "voice_config.json": {"lines", "voices", "routes", "speaker checks", "edit", "save voices", "render", "render one", "personas", "review", "merge",
                                  "exports", "impact", "save", "status"}}
    shapes = {"chunks.json": [b"{}", b"[1, 2]", b'[{"uid": "a", "text": 5, "speaker": "NARRATOR"}]'],
              "voice_config.json": [b"[]", b'{"NARRATOR": 5}', b'{"NARRATOR": {"type": "clone", "ref_audio": 7, "ref_text": "x"}}']}
    for file, reads in uses.items():
        whole = app.read(file)
        for how, data in {"half": whole[:len(whole) // 2], "empty": b"", **{f"shape {s.decode()}": s for s in shapes[file]}}.items():
            for when in ("while the app works", "at its start"):
                app.write(file, data)
                if when == "at its start":
                    app.restart()
                before, answers = app.digests(), {}
                for name in sorted(reads):
                    reply = app.send(*requests_[name][:2], requests_[name][2])
                    refused = 400 <= reply.status_code < 500 or name in ("status", "exports") and reply.status_code == 200
                    # A page has to read the lines after a start, before it can name them.
                    if not refused or not (file in reply.text or when == "at its start" and "lines_changed" in reply.text):
                        answers[name] = (reply.status_code, reply.text[:150])
                    if reply.status_code == 200 and "job_id" in reply.text:
                        app.wait(reply.json()["job_id"])
                check(f"{file}, {how}, {when}: of the {len(reads)} requests that need it, those that go on, or do not say which file",
                      answers, {})
                check(f"{file}, {how}, {when}: changed files", changed(before, app.digests()), [])
                others = {}
                for name in sorted(requests_.keys() - reads, key=lambda name: (name == "delete", name)):
                    reply = app.send(*requests_[name][:2], requests_[name][2])
                    if reply.status_code != 200:
                        others[name] = (reply.status_code, reply.text[:150])
                check(f"{file}, {how}, {when}: of the {len(requests_) - len(reads)} requests that do not need it, those refused", others, {})
                open_project(app, "good")
                compare(check, f"{file}, {how}, {when}: the saved project opened", app, good)

    manifest = "projects/good/manifest.json"
    whole = app.read(manifest)
    for how, data in {"half": whole[:len(whole) // 2], "empty": b"", "shape []": b"[]", 'shape {"format": 1}': b'{"format": 1}',
                      "files of a wrong shape": json.dumps({**json.loads(whole), "files": {"chunks.json": 3}}).encode()}.items():
        app.write(manifest, data)
        before = app.digests()
        listed = {p["name"]: bool(p.get("damaged")) for p in app.get("/api/projects")}
        if "files" not in how:
            check(f"the manifest, {how}: the list says it is damaged, and only it",
                  [name for name, damaged in listed.items() if damaged], ["good"])
        reply = app.send("POST", "/api/projects/good/open")
        check(f"the manifest, {how}: an open is refused, names the file, and changes nothing",
              (reply.status_code, "manifest.json" in reply.text or "chunks.json" in reply.text, changed(before, app.digests())), (422, True, []))
        open_project(app, "spare")
        compare(check, f"the manifest, {how}: another saved project opened", app, good)
    app.write(manifest, whole)
    open_project(app, "good")
    compare(check, "the manifest repaired: its project opened", app, good)


def failed_upload(check, fakes, work):
    """Uploads that fail: a broken EPUB, no text, a name that cannot be kept, a cut connection, a file in use, a kill."""
    app = App(work / "app", fakes)
    finished_project(app)
    save(app, "good")
    good, before, page = project(app), app.digests(), app.lists()
    epub = EN_BOOK.read_bytes()
    for what, name, data in (("half an EPUB", "half.epub", epub[:len(epub) // 2]), ("an EPUB that is a text", "text.epub", b"No zip."),
                             ("an empty EPUB", "empty.epub", b""), ("a name that is too long", "x" * 252 + ".txt", b"One day."),
                             ("a file that is no text", "image.txt", bytes(range(256)) * 20)):
        reply = app.send("POST", "/api/upload", files={"file": (name, data)})
        check(f"{what}: refused with a reason, and no file changes",
              (400 <= reply.status_code < 500, bool(reply.json().get("detail")), changed(before, app.digests())), (True, True, []))
    host, port = app.url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port))) as s:
        s.sendall(b"POST /api/upload HTTP/1.1\r\nHost: x\r\nContent-Type: multipart/form-data; boundary=x\r\nContent-Length: 900000\r\n\r\n"
                  b'--x\r\nContent-Disposition: form-data; name="file"; filename="cut.txt"\r\n\r\n' + b"One day. " * 9000)
    time.sleep(0.5)
    check("a connection cut in the middle: no file changes", changed(before, app.digests()), [])
    compare(check, "after them the project", app, good)

    # An upload that stops after its backup: with a file of the project held by another program, without and with a kill.
    held = ["voice_config.json", "state.json", "exports/exports.json"]
    results, texts = [], set()
    for how, files in (("an error", [*held, "recognition_variants.json"]), ("a kill", held * 2)):
        for file in files:
            what = f"{how} at {file}"
            with in_use(app.path(file)):
                if how == "an error":
                    reply = app.send("POST", "/api/upload", files={"file": (EN_BOOK.name, epub)})
                    check(f"{what}: 500, and the reply names a backup to open and the cause",
                          (reply.status_code, "open the backup auto-" in reply.text, "Cause: " in reply.text), (500, True, True))
                else:
                    request = in_background(lambda: app.upload(EN_BOOK))
                    until("the upload waits for the file", lambda: stuck(app))
                    app.kill()
                    request.join(30)
            if how == "a kill":
                app.start()
            journal = app.get("/api/project/status")["interrupted_open"] or {}
            backup = journal.get("backup")
            said = (journal.get("upload"), journal.get("revision") == backup, str(backup).startswith("auto-"))
            refused = True
            for method, path, body in (("POST", "/api/upload", None), ("POST", "/api/generate_batch", page),
                                       ("POST", f"/api/chunks/{page['uids'][3]}", {"instruct": "x"}), ("POST", "/api/merge", {}),
                                       ("POST", "/api/projects/save", {"name": "mix"}), ("DELETE", f"/api/projects/{backup}", None)):
                reply = app.send(method, path, body, **({"files": {"file": (EN_BOOK.name, epub)}} if path == "/api/upload" else {}))
                refused &= reply.status_code == 409 and "Replacing the book by" in reply.text and str(backup) in reply.text
                texts.add(reply.json().get("detail", "").replace(str(backup), "<backup>"))
            open_project(app, backup)
            results.append((what, said, refused, app.get("/api/project/status")["interrupted_open"], project(app) == good,
                            [rel for rel in app.digests() if ".tmp" in rel or ".incoming/" in rel]))
    check("after each: (what, what the app says to open: (upload, its backup, automatic), other work refused, the journal and "
          "the project once that is opened, what is left)", results,
          [(what, (EN_BOOK.name, True, True), True, None, True, []) for what, *_ in results])
    check(f"the {len(results)} uploads stopped at: {len(held) + 1} held files with an error, {len(held)} twice with a kill", len(results), 10)
    print("         the refusals:", *sorted(texts), sep="\n           ")
    reply = app.upload(EN_BOOK)
    check("then the upload goes through: no journal, a backup, no voice",
          (app.get("/api/project/status")["interrupted_open"], reply["backup"].startswith("auto-"), app.json("voice_config.json")),
          (None, True, {}))
    open_project(app, "good")
    compare(check, "the prior revision", app, good)


# --- A page that shows another book

BY_DESIGN = {       # requests that are about the project that is open, whichever that is
    "POST /api/config": "the settings", "POST /api/config/impact": "saves nothing", "POST /api/m4b_cover": "a cover",
    "DELETE /api/m4b_cover": "a cover", "POST /api/review_script": "the script", "POST /api/review_script_contextual": "the script",
    "POST /api/generate_personas": "the voices, after a backup", "POST /api/project/narration": "the project, after a backup",
    "POST /api/merge": "an export of the lines", "POST /api/merge_m4b": "an export of the lines",
    "POST /api/export_audacity": "an export of the lines", "POST /api/projects/save": "the project", "POST /api/upload": "replaces the project",
    "POST /api/projects/{name}/open": "replaces the project", "DELETE /api/projects/{name}": "a saved project",
    "POST /api/voice_design/preview": "the library", "POST /api/voice_design/save": "the library",
    "PUT /api/voice_design/{voice_id}": "the library", "DELETE /api/voice_design/{voice_id}": "the library",
    "POST /api/clone_voices/upload": "the library", "DELETE /api/clone_voices/{voice_id}": "the library",
    "PUT /api/clone_voices/{voice_id}": "the library",
    "POST /api/unload": "the models", "POST /api/models/{model_id}/close": "the models",
    "POST /api/voices/describe": "the descriptions, after a backup when they are replaced",
    "PUT /api/voices/{speaker}/description": "the texts of a speaker of the open project",
    "POST /api/voices/create": "voices from the descriptions: a voice that is there stays",
    "POST /api/voices/{speaker}/keep": "the library", "POST /api/voice_design/sample": "the library",
    "PUT /api/project/details": "the details of the audiobook, like its cover",
    "POST /api/files/open_folder": "a folder of this PC"}


def stale_tab(check, fakes, work):
    """A page shows book A, and another one opened book B: each request of the first about lines or voices, sent to B."""
    app = App(work / "app", fakes, check_clips=True)
    app.upload(RU_BOOK)
    app.make_script()
    app.make_voices()
    code = app.lines()[20]["uid"]
    app.post(f"/api/chunks/{code}", {"text": "Код KR-7."})
    app.post("/api/text_check/approve", {"ids": [d["id"] for d in app.get("/api/text_check")["discrepancies"]], "note": "a code"})
    fakes.wrong["Код KR-7."] = "Код кей эр восемь."
    app.wait(app.start_render(range(21)))
    changed_line = app.lines()[30]["uid"]
    app.post(f"/api/chunks/{changed_line}", {"text": "Другой текст."})
    deleted = app.ok("DELETE", f"/api/chunks/{app.lines()[0]['uid']}")
    page, lines = app.lists(), app.lines()
    difference = [d["id"] for d in app.get("/api/text_check")["discrepancies"]]
    checked = next(line for line in lines if line["uid"] == code)
    source, job = app.get("/api/config")["source_id"], app.get("/api/status/audio")["job_id"]
    seen = {"take": checked["clip_version"], "identifier": "KR-7", "heard": "кей эр восемь"}
    save(app, "a")
    app.upload(EN_BOOK)
    app.post("/api/config", {"language": "English"})
    app.make_script()
    app.make_voices()
    app.render(range(10))
    save(app, "b")
    open_project(app, "b")      # which forgets the lists that were sent of A
    app.get("/api/text_check")      # the first one writes its file
    voices = app.json("voice_config.json")      # a reference of B whose text waits for the user, as the one of A did
    voices["NARRATOR"]["ref_check"] = {"ref_audio": voices["NARRATOR"]["ref_audio"], "best": 0, "takes": []}
    voices["NARRATOR"]["version"] = {"id": "of-b", "ref_audio": voices["NARRATOR"]["ref_audio"], "ref_text": "B."}
    app.write("voice_config.json", json.dumps(voices, ensure_ascii=False).encode())
    speakers = {line["speaker"] for line in app.lines()}
    check("a label that both books have", "NARRATOR" in speakers, True)
    now = app.lists()

    uid = page["uids"][3]
    line, voices = f"/api/chunks/{uid}", {"revision": page["voice_revision"], "voices": {"NARRATOR": {"seed": 5}}}
    # Each with why it is refused: a mark of a 409 reply, or (status, words of the reply).
    stale = {
        "POST /api/chunks/{uid}": (line, {"text": "Of A."}, "line_gone"), "DELETE /api/chunks/{uid}": (line, None, "line_gone"),
        "POST /api/chunks/{uid}/insert": (f"{line}/insert", None, "line_gone"),
        "POST /api/chunks/{uid}/generate": (f"{line}/generate", {"voice_revision": page["voice_revision"]}, "line_gone"),
        "POST /api/chunks/{uid}/speaker_ok": (f"{line}/speaker_ok", {"ok": True}, "line_gone"),
        "POST /api/chunks/{uid}/confirm_hearing": (f"/api/chunks/{code}/confirm_hearing", seen, "line_gone"),
        "DELETE /api/chunks/{uid}/confirm_hearing": (f"/api/chunks/{code}/confirm_hearing", seen, "line_gone"),
        "POST /api/chunks/accept": ("/api/chunks/accept", {"takes": {code: {"take": checked["clip_version"], "state": "failed"}},
                                                           "note": "fine"}, "line_gone"),
        "DELETE /api/chunks/{uid}/accept": (f"/api/chunks/{code}/accept", {"take": checked["clip_version"]}, "line_gone"),
        "POST /api/chunks/restore": ("/api/chunks/restore", {"chunk": deleted["deleted"], "after_uid": deleted["after_uid"],
                                                             "before_uid": deleted["before_uid"]}, "line_gone"),
        "POST /api/speakers/relabel": ("/api/speakers/relabel", {
            "old": "NARRATOR", "new": "СУРИН", "uids": [line["uid"] for line in lines if line["speaker"] == "NARRATOR"]}, "line_gone"),
        "POST /api/generate_batch": ("/api/generate_batch", page, "lines_changed"),
        "POST /api/generate_batch_fast": ("/api/generate_batch_fast", page, "lines_changed"),
        "POST /api/check_clips": ("/api/check_clips", {"uids": page["uids"][:9]}, "line_gone"),
        "POST /api/text_check/approve": ("/api/text_check/approve", {"ids": difference, "note": "fine"}, (404, "There is no text discrepancy")),
        "POST /api/save_voice_config": ("/api/save_voice_config", voices, "voices_changed"),
        "POST /api/voices/{speaker}/ref_check": ("/api/voices/NARRATOR/ref_check",
                                                 {"take": 0, "use": "heard", "ref_audio": "designed_voices/a.wav"}, "voices_changed"),
        "POST /api/voices/{speaker}/version": ("/api/voices/NARRATOR/version", {"id": "of-a"}, "voices_changed"),
        "DELETE /api/voices/{speaker}/version": ("/api/voices/NARRATOR/version?id=of-a", None, "voices_changed"),
        "POST /api/text_check/put_back": ("/api/text_check/put_back", {"id": difference[0]}, (404, "There is no text discrepancy")),
        "POST /api/generate_script": ("/api/generate_script", {"source_id": source, "only_failed": False},
                                     (409, "The book changed since it was selected")),
        "POST /api/jobs/{job_id}/cancel": (f"/api/jobs/{job}/cancel", None, (200, '"status":"ended"'))}
    # One part of the page of A at a time, the rest of B: each part is refused for itself.
    alone = {"the lines of A": ({**now, "uids": page["uids"]}, "line_gone"),
             "the chunks_version of A": ({**now, "chunks_version": page["chunks_version"]}, "lines_changed"),
             "the voice_revision of A": ({**now, "voice_revision": page["voice_revision"]}, "voices_changed")}
    check("the versions of A and B differ", [now[key] != page[key] for key in ("chunks_version", "voice_revision")], [True, True])
    unknown, closed = set(), 0
    for path, methods in app.get("/openapi.json")["paths"].items():
        for name in {f"{method.upper()} {path}" for method in methods if method != "get"} - stale.keys() - BY_DESIGN.keys():
            reply = app.send(name.split()[0], re.sub(r"\{\w+\}", "x", path), {})
            if reply.status_code == 404 and "not available in this release" in reply.text:
                closed += 1
            else:
                unknown.add(name)
    check(f"endpoints that change something and are in no table of this case ({closed} more are closed in this release)", unknown, set())
    requests_ = [(name, name.split()[0], path, body, why) for name, (path, body, why) in stale.items()]
    requests_ += [(f"POST /api/{kind} with {what}", "POST", f"/api/{kind}", body, why)
                  for kind in ("generate_batch", "generate_batch_fast") for what, (body, why) in alone.items()]
    requests_.append(("POST /api/chunks/{uid}/generate of a line of B with the voice_revision of A", "POST",
                      f"/api/chunks/{now['uids'][3]}/generate", {"voice_revision": page["voice_revision"]}, "voices_changed"))
    for name, method, path, body, why in requests_:
        before, jobs_before = app.digests(), {task: app.get(f"/api/status/{task}")["job_id"] for task in ("script", "audio", "line", "clip_check")}
        reply = app.send(method, path, body)
        jobs_after = {task: app.get(f"/api/status/{task}")["job_id"] for task in jobs_before}
        if isinstance(why, str):
            because = reply.status_code == 409 and reply.json().get(why) is True
        else:
            because = reply.status_code == why[0] and why[1] in reply.text
        found = (because, changed(before, app.digests()), jobs_before == jobs_after)
        if not check(f"{name}: refused ({why}), no file changes, no job starts", found, (True, [], True)):
            print(f"         the reply: {reply.status_code} {reply.text[:200]}")
    check("no uid twice, and nothing of A in B", strangers(app, {"uids": {*page["uids"], deleted["deleted"]["uid"]}, "marks": {source}}), [])


if __name__ == "__main__":
    run_cases({case.__name__: case for case in (round_trip, kill_clip_store, kill_save, kill_open, corrupt, failed_upload, stale_tab)})
