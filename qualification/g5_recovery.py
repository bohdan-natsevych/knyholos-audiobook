"""G5, rendering and recovery: every way to render, the retries of failed clips, and a cancel, a kill with resume and a
delayed write in each stage (script, review, design, render, check, merge), on projects of books 1 and 2. The cases use the
fake model servers of harness.py and act while one of their answers, a file or an encode is held; each says how it knows
that it hit the moment. Each ends with the same end check (end_check).

  <python> -B qualification/g5_recovery.py [--work DIR] [CASE...]
  <python> -B qualification/g5_recovery.py --real WORK --books DIR        with the real engines (g5_real.py)"""
import contextlib
import functools
import glob
import json
import os
import re
import sys
import threading
import time
from collections import Counter

import soundfile as sf

from harness import EN_BOOK, PROBE, RU_BOOK, WAIT_SECONDS, App, config_code, in_use, run_cases, until, HERE

import jobs

BOOKS = {1: (RU_BOOK, "Russian"), 2: (EN_BOOK, "English")}
JOIN_FRAMES = 7200      # the pause between the parts of a clip (project.PART_JOIN_PAUSE_MS) at 24 kHz
CLIP_NAME = re.compile(r"voicelines/voiceline_([^_]+)_.+_[0-9a-f]{12}\.wav")
# What a run that is cancelled or killed must leave as it was.
GOOD = r"annotated_script\.json|script_sources\.json|chunks\.json|voice_config\.json|state\.json|voicelines/.+"


# --- Projects -------------------------------------------------------------------------------------------------------------

def setup(fakes, work, book, voices=True, rendered=False, tts=None, generation=None):
    """A project of the book with its script and, if asked, voices and clips."""
    path, language = BOOKS[book]
    app = App(work / "app", fakes, language, **(tts or {}))
    if generation:
        config = app.json("config.json")
        config["generation"].update(generation)
        app.write("config.json", json.dumps(config).encode())
    app.upload(path)
    app.make_script()
    app.lines()
    if voices:
        app.make_voices()
    if rendered:
        app.render()
    return app


def set_tts(app, **settings):
    app.post("/api/config", {"tts": {**app.get("/api/config")["tts"], **settings}})


def disk_lines(app):
    """{uid: line} of chunks.json as it is on the disk."""
    for _ in range(200):
        if not os.path.exists(app.path("chunks.json")):
            break
        with contextlib.suppress(PermissionError):      # the app is replacing the file
            return {line["uid"]: line for line in app.json("chunks.json")}
        time.sleep(0.01)
    return {}


def statuses(app):
    return Counter(line["status"] for line in app.lines())


def check_states(lines):
    return Counter((line.get("check") or {}).get("state") for line in lines)


def clips(app):
    return {f"voicelines/{name}" for name in os.listdir(app.path("voicelines"))} if os.path.isdir(app.path("voicelines")) else set()


def named(app):
    return {line["audio_path"] for line in app.lines() if line.get("audio_path")}


def good(app):
    return {rel: sha for rel, sha in app.digests().items() if re.fullmatch(GOOD, rel)}


def changed(before, after):
    return sorted(rel for rel in before.keys() | after.keys() if before.get(rel) != after.get(rel))


def words(text):
    return re.findall(r"\w+", text)


def sent(fakes, server, since=0):
    """The requests to the server since `since` (len(fakes.asked)), without the tests of a reference clip."""
    return [asked for asked in fakes.asked[since:] if asked["server"] == server and asked["text"] != PROBE]


# --- Moments ---------------------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def answers(fakes, change):
    """change(server, body, reply) sees each answer of the fake servers and returns what is sent."""
    original = fakes._answer
    fakes._answer = lambda server, body: change(server, body, original(server, body))
    try:
        yield
    finally:
        fakes._answer = original


@contextlib.contextmanager
def held_at(fakes, server, skip=0):
    """The requests to `server` after the first `skip` ones wait until go is set, or the block ends. Gives (arrived, go):
    `arrived` is set when the first one waits."""
    original, count = fakes._answer, []
    arrived, go = threading.Event(), threading.Event()

    def answer(name, body):
        if name == server and not (name == "drama3" and body["input"].endswith(PROBE)):
            count.append(body)
            if len(count) > skip:
                arrived.set()
                go.wait(WAIT_SECONDS)
        return original(name, body)
    fakes._answer = answer
    try:
        yield arrived, go
    finally:
        go.set()
        fakes._answer = original
        time.sleep(0.2)     # the answers that waited are sent, and noted in fakes.asked


def held(check, what, arrived, app, job_id):
    """The request is held and the job runs: what a case does next, it does in the middle of the work."""
    check(f"{what}: the moment (the request is held, the job runs)",
          (arrived.wait(WAIT_SECONDS), app.get(f"/api/jobs/{job_id}")["state"]), (True, "running"))


def cancel(app, job_id):
    app.post(f"/api/jobs/{job_id}/cancel")


def status(app, task):
    return app.get(f"/api/status/{task}")


# --- The end check --------------------------------------------------------------------------------------------------------

def active_jobs(app):
    found = []
    for task in sorted(jobs.TASKS):
        reply = app.send("GET", f"/api/status/{task}")
        if reply.status_code == 200 and reply.json()["running"]:
            found.append(task)
    return found


def said_in(app, fakes, rel):
    """What the fake engine was asked to speak in the clip."""
    return said(fakes, sf.info(app.path(rel)).frames)


def said(fakes, frames):
    """What the fake engine was asked to speak in a clip of this length, None if none: the clip of a request has a length of
    its own, and a clip of two parts has theirs and the pause between them."""
    if frames in fakes.said:
        return fakes.said[frames]
    for first in fakes.said:
        if first + 3 in fakes.said and first + first + 3 + JOIN_FRAMES == frames:
            return f"{fakes.said[first]} {fakes.said[first + 3]}"
    return None


def clip_faults(app, fakes, lines):
    """What is wrong with the clips of the lines, as GET /api/chunks gives them: beside chunks.json, the files and, with
    `fakes`, what the engine was asked to say."""
    faults, disk = [], disk_lines(app)
    paths = Counter(line["audio_path"] for line in lines if line.get("audio_path"))
    faults += [f"{path} is the clip of {n} lines" for path, n in paths.items() if n > 1]
    for line in lines:
        what, path, row = f"line {line['id']}", line.get("audio_path"), disk.get(line["uid"], {})
        check = line.get("check") or {}
        if line["status"] == "generating" or check.get("state") in ("pending", "checking"):
            faults.append(f"{what} is still active: {line['status']}, check {check.get('state')}")
        if path and not os.path.isfile(app.path(path)):
            faults.append(f"{what}: its clip {path} is missing")
        elif line["status"] == "done":
            name = CLIP_NAME.fullmatch(path or "")
            if not name or name[1] != line["uid"]:
                faults.append(f"{what}: its clip is {path}, not one of its uid")
            if os.path.getsize(app.path(path)) != row.get("clip_bytes"):
                faults.append(f"{what}: its clip has another size than recorded")
            if not row.get("render_sig") or not row.get("clip_version"):
                faults.append(f"{what}: it records no render_sig or no take")
            if check and check["take"] != row.get("clip_version"):
                faults.append(f"{what}: its check is of another take")
            if (row.get("status"), row.get("audio_path")) != ("done", path):
                faults.append(f"{what}: chunks.json has {row.get('status')} {row.get('audio_path')}")
            if fakes and words(said_in(app, fakes, path) or "") != words(line.get("spoken") or line["text"]):
                faults.append(f"{what}: its clip says {said_in(app, fakes, path)!r}")
    return faults


def temporaries(app):
    """The temporary files and folders of the data root, and the journal of an open."""
    found = []
    for folder, folders, names in os.walk(app.root):
        for name in folders + names:
            if ".tmp" in name or name.startswith("temp_") or name == ".project_open.json":
                found.append(os.path.relpath(os.path.join(folder, name), app.root).replace(os.sep, "/"))
    return sorted(found)


def end_check(check, what, app, orphans=()):
    """The same after every case, once the app was started again: no job and no line is active, every clip is the one that
    its line records, no file in voicelines/ is one that no line names, and no temporary file is left. `orphans`: clips of
    lines that a new script or review replaced, which are kept for an Undo."""
    check(f"{what}, end: jobs active before the next start", active_jobs(app), [])
    app.restart()
    until("the jobs of the start", lambda: not active_jobs(app), 300)      # clips may be heard again, on the CPU
    lines = app.lines()
    until("no check waits", lambda: not {"pending", "checking"} & set(check_states(app.lines())), 30)
    lines = app.lines()
    check(f"{what}, end: faults of the {sum(bool(line.get('audio_path')) for line in lines)} clips of {len(lines)} lines",
          clip_faults(app, app.fakes, lines)[:6], [])
    check(f"{what}, end: files in voicelines/ that no line names", sorted(clips(app) - named(app) - set(orphans))[:4], [])
    check(f"{what}, end: temporary files after the start", temporaries(app)[:6], [])


def counts(check, what, job, asked):
    """The outputs of a render job sum to what was asked for."""
    out = job["outputs"]
    check(f"{what}: requested, and done + failed + uncertain + cancelled + skipped + invalidated",
          (out["requested"], sum(out[key] for key in ("done", "failed", "uncertain", "cancelled", "skipped", "invalidated"))),
          (len(asked), len(asked)))
    return out


def outcome(out):
    return {key: out[key] for key in ("done", "failed", "uncertain", "cancelled", "skipped", "invalidated") if out[key]}


def batch(app, uids, fast=False):
    """(job id, uids) of a batch render of these lines."""
    page = {**app.lists(), "uids": list(uids)}
    return app.post(f"/api/generate_batch{'_fast' if fast else ''}", page)["job_id"], list(uids)


def pending(app):
    """The lines that are left to render."""
    return [line["uid"] for line in app.lines()
            if line["has_word"] and (line["status"] != "done" or (line.get("check") or {}).get("state") == "failed")]


def render_pending(check, what, app, expected=None):
    """A render of the rest; the requests to Drama 3 are one for each line that it takes."""
    uids, since = pending(app), len(app.fakes.asked)
    if expected is not None:
        check(f"{what}: the lines that are left to render", sorted(uids), sorted(expected))
    job_id, asked = batch(app, uids, fast=True)
    job = app.wait(job_id)
    out = counts(check, what, job, asked)
    check(f"{what}: the job, its outcome and its requests", (job["state"], outcome(out), len(sent(app.fakes, "drama3", since))),
          ("succeeded", {"done": len(uids)} if uids else {}, len(uids)))
    check(f"{what}: every line is done", statuses(app), Counter(done=len(app.lines())))


# --- Every way to render --------------------------------------------------------------------------------------------------

def renders(book, check, fakes, work):
    """One line, fast and parallel batches, the rest, one speaker again, all again, and missing clips; a supplied clip,
    designed voices and an alias."""
    app = setup(fakes, work, book)
    lines = app.lines()
    uids = [line["uid"] for line in lines]

    def only(what, asked, work_):
        before = {line["uid"]: line.get("audio_path") for line in app.lines()}
        since = len(fakes.asked)
        job = app.wait(work_())
        out = counts(check, what, job, asked)
        after = {line["uid"]: line.get("audio_path") for line in app.lines()}
        check(f"{what}: the job and its outcome", (job["state"], outcome(out)), ("succeeded", {"done": len(asked)}))
        check(f"{what}: requests to Drama 3, and the lines whose clip is new", (len(sent(fakes, "drama3", since)),
              sorted(uid for uid in after if after[uid] != before[uid])), (len(asked), sorted(asked)))
        return sent(fakes, "drama3", since)

    only("Gen of one line", uids[:1], lambda: app.post(f"/api/chunks/{uids[0]}/generate",
                                                       {"voice_revision": app.lists()["voice_revision"]})["job_id"])
    only("a fast batch of 5 lines", uids[1:6], lambda: batch(app, uids[1:6], fast=True)[0])
    only("a parallel batch of 5 lines", uids[6:11], lambda: batch(app, uids[6:11])[0])
    render_pending(check, "a render of the rest", app, uids[11:])

    voices = app.json("voice_config.json")
    alias, owner = next((name, voice["alias_of"]) for name, voice in voices.items() if voice.get("alias_of"))
    of_speaker = [line["uid"] for line in app.lines() if line["speaker"] in (alias, owner)]
    check("the speaker to render again has lines under his own name and under the alias",
          {line["speaker"] for line in app.lines() if line["uid"] in of_speaker}, {alias, owner})
    only(f"all {len(of_speaker)} lines of one speaker again", of_speaker, lambda: batch(app, of_speaker, fast=True)[0])

    requests_ = only("all lines again", uids, lambda: batch(app, uids, fast=True)[0])
    wanted = {" ".join(words(line.get("spoken") or line["text"])): (voices[voices[line["speaker"]].get("alias_of") or line["speaker"]])["ref_audio"]
              for line in app.lines()}
    wrong = [request["text"][:40] for request in requests_
             if os.path.normcase(request["body"]["voice_ref"]) != os.path.normcase(app.path(wanted[" ".join(words(request["text"]))]))]
    kinds = Counter(ref.split("/")[0] for ref in set(wanted.values()))
    check(f"the mixed cast: each line was sent with the reference of its own voice ({dict(kinds)})",
          (wrong[:3], kinds["clone_voices"], kinds["designed_voices"] > 1), ([], 1, True))

    gone = [line for line in app.lines() if line["id"] in (2, 7, 13)]
    for line in gone:
        os.remove(app.path(line["audio_path"]))
    check("3 deleted clips: those lines are pending", statuses(app)["pending"], 3)
    render_pending(check, "a render of the missing clips", app, [line["uid"] for line in gone])
    end_check(check, "renders", app)


# --- Retries --------------------------------------------------------------------------------------------------------------

def retries(check, fakes, work):
    """A clip that ends early is rendered again with a new seed, the last time in halves; the same defect twice stops it."""
    app = setup(fakes, work, 1, tts={"check_clips": True})
    lines = [line for line in app.lines() if len(words(line["text"])) >= 14][:3] \
        + [line for line in app.lines() if len(words(line["text"])) < 14][:5]
    a, b, c = lines[:3]
    heard_of = Counter()

    def change(server, body, reply):
        """A is heard without its last words, fewer at each take, B without the same ones every time, both only as a whole
        line; C ends early in any part that has its end. The second hearing of a take hears what the first did."""
        if server != "hearing":
            return reply
        status_, kind, data = reply
        text = json.loads(data)["text"] or said(fakes, body["frames"]) or ""
        for name, line in (("a", a), ("b", b), ("c", c)):
            whole = words(text) == words(line["text"])
            if whole or (name == "c" and words(text)[-3:] == words(line["text"])[-3:]):
                heard_of[name] += body["hearing"] == "first"
                cut = {"a": 5 - heard_of["a"], "b": 4, "c": 5 - heard_of["c"]}[name]
                if name != "a" or heard_of["a"] <= 3:
                    text = " ".join(words(text)[:-max(cut, 1) - (name == "c")])
        return status_, kind, json.dumps({"text": text}).encode()

    def requests_of(line, since):
        whole = words(line["text"])
        return [len(words(r["text"])) for r in sent(fakes, "drama3", since) if set(words(r["text"])) <= set(whole)]

    since = len(fakes.asked)
    with answers(fakes, change):
        job_id, asked = batch(app, [line["uid"] for line in lines], fast=True)
        job = app.wait(job_id)
    out = counts(check, "a batch of 8 lines", job, asked)
    after = {line["uid"]: line for line in app.lines()}
    check("the job failed for the two lines that no retry helps", (job["state"], outcome(out)), ("failed", {"done": 6, "failed": 2}))
    check("states of A, B, C and of the other 5", ([after[x["uid"]]["check"]["state"] for x in (a, b, c)],
          check_states(after[x["uid"]] for x in lines[3:])), (["passed", "failed", "failed"], Counter(passed=5)))
    log = "".join(job["logs"])
    check("the log: retries 1 to 3, the last in halves; B failed the same way twice",
          (re.findall(r"Clip check retry (\d)/3: (\d) line", log), "rendering them in halves" in log,
           "1 line(s) failed the same way twice" in log), ([("1", "3"), ("2", "2"), ("3", "2")], True, True))
    for name, line, takes in (("A", a, 5), ("B", b, 2), ("C", c, 5)):
        lengths = requests_of(line, since)
        full = len(words(line["text"]))
        check(f"{name}: requests to Drama 3 (3 whole takes and 2 halves, or 2 whole takes), in words",
              (len(lengths), lengths[:3] if takes == 5 else lengths, sum(lengths[3:]) if takes == 5 else full),
              (takes, [full] * min(takes, 3), full))
    check("renders counted (8 first, then 3 + 2 + 2)", out["attempts"], 15)
    clip = after[a["uid"]]["audio_path"]
    check("the clip of A is its two halves joined, with all its words", words(said_in(app, fakes, clip)), words(a["text"]))
    check("one clip for each line, no other left", clips(app), named(app))
    check("the failed lines are done with a failed check, and a render of the rest takes them",
          (sorted(pending(app)) == sorted([b["uid"], c["uid"], *[x["uid"] for x in app.lines() if x["status"] != "done"]]),
           [after[x["uid"]]["status"] for x in (b, c)]), (True, ["done", "done"]))
    job_id, asked = batch(app, [b["uid"], c["uid"]], fast=True)
    out = counts(check, "B and C again, heard right", app.wait(job_id), asked)
    check("they pass", outcome(out), {"done": 2})
    app.render([n for n, line in enumerate(app.lines()) if line["status"] != "done"])
    end_check(check, "retries", app)


# --- Script and review ----------------------------------------------------------------------------------------------------

def _marked_script(fakes):
    """The fake LLM gives every entry it writes the direction fakes.mark, for a script and for a review."""
    written = fakes._written
    fakes.mark = "First."

    def _written(prompt):
        if "SCRIPT ENTRIES TO REVIEW:\n" in prompt:
            after = prompt.rsplit("SCRIPT ENTRIES TO REVIEW:\n", 1)[1]
            rows = json.JSONDecoder().raw_decode(after[after.index("["):])[0]
        else:
            rows = written(prompt)
        if isinstance(rows, list):
            rows = [{**row, "instruct": fakes.mark} if row["speaker"] != "NARRATOR" else row for row in rows]
        return rows
    fakes._written = _written


def marks(app):
    """The directions of the characters' lines in the script."""
    return {row["instruct"] for row in app.json("annotated_script.json") if row["speaker"] != "NARRATOR"}


def stage(name, book, check, fakes, work):
    """A script or review run over a rendered book: cancelled, killed and resumed, and its write delayed."""
    _marked_script(fakes)
    app = setup(fakes, work, book, rendered=True, generation={"review_batch_size": 8})
    source = app.get("/api/config")["source_id"]
    progress = "script_progress.json" if name == "script" else "review_progress.json"

    def start():
        body = {"source_id": source, "only_failed": False} if name == "script" else None
        return app.post("/api/generate_script" if name == "script" else "/api/review_script", body)["job_id"]

    def run(mark):
        """A whole run: (the job, the number of LLM requests)."""
        fakes.mark, since = mark, len(fakes.asked)
        job = app.wait(start())
        return job, len(sent(fakes, "llm", since))

    def saved():
        """What the checkpoint has of the work, and the script's entries of the whole run."""
        if not os.path.exists(app.path(progress)):
            return 0
        return len(app.json(progress)["entries" if name == "script" else "results"])

    job, units = run("Second.")
    check(f"a whole {name} run: it succeeds, writes the directions, and asks the LLM several times",
          (job["state"], marks(app), units > 2), ("succeeded", {"Second."}, True))
    orphans = clips(app)        # the run replaced the lines: their clips stay, for an Undo
    check("its lines are new and have no clip", (statuses(app), bool(orphans)), (Counter(pending=len(app.lines())), True))
    app.render()

    # Cancel
    before, fakes.mark = good(app), "Third."
    with held_at(fakes, "llm", skip=units - 2) as (arrived, go):
        job_id = start()
        held(check, "cancel", arrived, app, job_id)
        check("cancel: the checkpoint has some of the work", saved() > 0, True)
        cancel(app, job_id)
        job = app.wait(job_id)
    check("cancel: the job is cancelled", job["state"], "cancelled")
    check("cancel: files of the script, the lines, the voices and the clips that changed", changed(before, good(app))[:5], [])
    end_check(check, "cancel", app, orphans)

    # Kill and resume. The checkpoint of the cancelled run has its mark: another one, to see whose answers are used.
    os.remove(app.path(progress))
    before, fakes.mark = good(app), "Fourth."
    with held_at(fakes, "llm", skip=units - 2) as (arrived, go):
        job_id = start()
        held(check, "kill", arrived, app, job_id)
        app.kill()
    check("kill: the checkpoint is there with the work of the answered requests", saved() > 0, True)
    app.start()
    check("kill: no job after the start, and nothing changed", (active_jobs(app), changed(before, good(app))[:5]), ([], []))
    job, asked = run("Fourth.")
    check(f"resume: it succeeds, asks only for the 2 of {units} requests that were not answered, and writes the directions",
          (job["state"], asked, marks(app)), ("succeeded", 2, {"Fourth."}))
    orphans |= clips(app)
    end_check(check, "resume", app, orphans)

    # A write that waits for chunks.json longer than the stage tries: nothing is written, the next run finishes it.
    app.render()
    before, fakes.mark = good(app), "Fifth."
    with held_at(fakes, "llm", skip=units - 1) as (arrived, go):
        job_id = start()
        held(check, "long delay", arrived, app, job_id)
        with in_use(app.path("chunks.json")):
            go.set()
            job = app.wait(job_id)
    check("long delay: the moment (the job failed and names chunks.json in use)",
          (job["state"], "chunks.json is in use" in "".join(job["logs"])), ("failed", True))
    check("long delay: files of the script, the lines, the voices and the clips that changed", changed(before, good(app))[:5], [])
    job, asked = run("Fifth.")
    check("long delay: the next run writes the script from its checkpoint, without the LLM",
          (job["state"], asked, marks(app)), ("succeeded", 0, {"Fifth."}))
    orphans |= clips(app)
    end_check(check, "long delay", app, orphans)

    # A write that waits for chunks.json for a moment: it lands late.
    app.render()
    fakes.mark = "Sixth."
    with held_at(fakes, "llm", skip=units - 1) as (arrived, go):
        job_id = start()
        held(check, "short delay", arrived, app, job_id)
        script = app.read("annotated_script.json")
        with in_use(app.path("chunks.json")):
            go.set()
            whole = units if name == "review" else len(json.loads(script))
            until("the last unit is saved", lambda: saved() == whole)
            time.sleep(0.2)
            waited = app.read("annotated_script.json") == script and app.get(f"/api/jobs/{job_id}")["state"] == "running"
        job = app.wait(job_id)
    check("short delay: the moment (all answered, the file held, the script not written yet)", waited, True)
    check("short delay: it succeeds and the new script is there", (job["state"], marks(app)), ("succeeded", {"Sixth."}))
    orphans |= clips(app)
    end_check(check, "short delay", app, orphans)


# --- Voice design ---------------------------------------------------------------------------------------------------------

def voiced(app):
    """{speaker: reference clip} of the voices whose clip is there."""
    found = app.json("voice_config.json") if os.path.exists(app.path("voice_config.json")) else {}
    return {name: voice["ref_audio"] for name, voice in found.items()
            if voice.get("ref_audio") and os.path.isfile(app.path(voice["ref_audio"]))}


def design(book, check, fakes, work):
    """Persona generation cancelled, killed and resumed, and its voices written late."""
    app = setup(fakes, work, book, voices=False)
    speakers = [voice["name"] for voice in app.get("/api/voices")]

    def start(**body):
        return app.post("/api/generate_personas", body)["job_id"]

    with held_at(fakes, "design", skip=1) as (arrived, go):
        job_id = start()
        held(check, "cancel", arrived, app, job_id)
        first = voiced(app)
        check("cancel: one voice is made by then", len(first), 1)
        cancel(app, job_id)
        job = app.wait(job_id)
    check("cancel: the job is cancelled, and the voice made stays, the only one", (job["state"], voiced(app)), ("cancelled", first))
    end_check(check, "cancel", app)

    with held_at(fakes, "design", skip=1) as (arrived, go):
        job_id = start(new_only=True)
        held(check, "kill", arrived, app, job_id)
        second = voiced(app)
        app.kill()
    check("kill: the checkpoint and two voices are on the disk",
          (len(second), os.path.exists(app.path("persona_progress.json"))), (2, True))
    app.start()
    since = len(fakes.asked)
    job = app.wait(start(new_only=True))
    check("resume: it succeeds and designs only the speakers without a voice",
          (job["state"], len(sent(fakes, "design", since)), len(voiced(app))), ("succeeded", len(speakers) - 2, len(speakers)))
    check("resume: the voices made before are the same", {name: voiced(app)[name] for name in second}, second)
    end_check(check, "resume", app)

    # The user gives the speaker a voice while its design is on the way: the late result must not replace it.
    speaker, other = speakers[1], speakers[2]
    with open(HERE / "voices" / f"{config_code(BOOKS[book][1])}.wav", "rb") as f:
        uploaded = app.post("/api/clone_voices/upload", files={"file": ("own.wav", f)})["filename"]
    text = json.loads((HERE / "voices" / f"{config_code(BOOKS[book][1])}.json").read_text(encoding="utf-8"))["transcript"]
    with held_at(fakes, "design") as (arrived, go):
        job_id = start(speakers=[speaker])
        held(check, "user's change", arrived, app, job_id)
        app.save_voices({speaker: {"type": "clone", "ref_audio": f"clone_voices/{uploaded}", "ref_text": text, "seed": 7}})
        go.set()
        job = app.wait(job_id)
    voice = app.json("voice_config.json")[speaker]
    check("user's change: the late design does not replace the voice the user chose",
          (voice["ref_audio"], voice.get("seed")), (f"clone_voices/{uploaded}", 7))
    check("user's change: the run says that it left the speaker",
          (job["state"], f"The voice of {speaker} was changed during this run and stays" in "".join(job["logs"])), ("succeeded", True))
    end_check(check, "user's change", app)

    # voice_config.json held open while the run writes the new voice: longer than it tries, then for a moment.
    for what, seconds in (("long delay", 8), ("short delay", 0.3)):
        before, library = app.read("voice_config.json"), set(os.listdir(app.path("designed_voices")))
        with held_at(fakes, "design") as (arrived, go):
            job_id = start(speakers=[other])
            held(check, what, arrived, app, job_id)
            with in_use(app.path("voice_config.json")):
                go.set()
                until("the new clip", lambda: set(os.listdir(app.path("designed_voices"))) - library - {"previews", "takes"})
                time.sleep(seconds)
                state = app.get(f"/api/jobs/{job_id}")["state"]
                unchanged = app.read("voice_config.json") == before
            job = app.wait(job_id)
        if seconds > 1:
            check(f"{what}: the moment (the file held, the clip made, the voices not written), and the job fails",
                  (unchanged, job["state"]), (True, "failed"))
            check(f"{what}: the voices are as before", app.read("voice_config.json") == before, True)
        else:
            check(f"{what}: the moment (the file held, the clip made, the voices not written)", (unchanged, state), (True, "running"))
            check(f"{what}: the run succeeds, and the voice has the new clip",
                  (job["state"], app.json("voice_config.json")[other]["ref_audio"] != json.loads(before)[other]["ref_audio"]),
                  ("succeeded", True))
        end_check(check, what, app)
    job = app.wait(start(new_only=True))
    check("afterwards every speaker has a voice with its clip", (job["state"], len(voiced(app))), ("succeeded", len(speakers)))


# --- Render ---------------------------------------------------------------------------------------------------------------

def render(book, check, fakes, work):
    """A render cancelled, killed and resumed, also during its retries, its write delayed, lines edited while it works,
    and a Gen that ends before the batch that rendered the line first."""
    app = setup(fakes, work, book)
    uids = [line["uid"] for line in app.lines()]
    total = len(uids)

    # Cancel of a parallel render
    with held_at(fakes, "drama3", skip=3) as (arrived, go):
        job_id, asked = batch(app, uids)
        held(check, "cancel", arrived, app, job_id)
        until("3 clips", lambda: statuses(app)["done"] == 3)
        cancel(app, job_id)
        go.set()
        job = app.wait(job_id)
    out = counts(check, "cancel", job, asked)
    done = statuses(app)["done"]
    check("cancel: the job is cancelled; the lines done are those counted; the others are pending",
          (job["state"], done == out["done"], done >= 3, statuses(app)["pending"]), ("cancelled", True, True, total - done))
    end_check(check, "cancel", app)

    # Cancel of a fast batch, as "Record the rest" makes it: the group of lines that the engine has (tts.sub_batch_max_items) is
    # rendered to its end, and no other is made.
    group, since = app.get("/api/config")["tts"]["sub_batch_max_items"] or 16, len(fakes.asked)
    with held_at(fakes, "drama3", skip=2) as (arrived, go):
        job_id, asked = batch(app, pending(app), fast=True)
        held(check, "cancel of a fast batch", arrived, app, job_id)
        cancel(app, job_id)
        go.set()
        job = app.wait(job_id)
    out = counts(check, "cancel of a fast batch", job, asked)
    check(f"cancel of a fast batch: cancelled; the {group} lines of the running group are done, the others stay pending",
          (job["state"], outcome(out), len(sent(fakes, "drama3", since)), statuses(app)["pending"]),
          ("cancelled", {"done": group, "cancelled": len(asked) - group}, group, len(asked) - group))
    end_check(check, "cancel of a fast batch", app)

    # Kill in a fast batch, in the middle of a call of the engine
    def killed(what, asked, skip, hit):
        with held_at(fakes, "drama3", skip=skip) as (arrived, go):
            job_id, _ = batch(app, asked, fast=True)
            held(check, what, arrived, app, job_id)
            if skip:
                until("the clips of the call", lambda: len(clips(app) - named(app)) >= 1 or statuses(app)["done"] >= hit)
            before = {line["uid"]: line["audio_path"] for line in app.json("chunks.json") if line["status"] == "done"}
            unrecorded = clips(app) - {line.get("audio_path") for line in app.json("chunks.json")}
            app.kill()
        check(f"{what}: the kill left clips that no line has yet", bool(unrecorded), bool(skip))
        app.start()
        return before

    rest = pending(app)
    before = killed("kill", rest, 5, total)
    kept = {line["uid"]: line["audio_path"] for line in app.lines() if line["status"] == "done"}
    check("kill: every clip that was recorded is kept, and no line is generating",
          (all(kept.get(uid) == path for uid, path in before.items()), statuses(app)["generating"]), (True, 0))
    render_pending(check, "resume", app, [uid for uid in uids if uid not in kept])
    end_check(check, "resume", app)

    # Kill while all lines are rendered again: every line keeps a clip that is good.
    old = {line["uid"]: line["audio_path"] for line in app.lines()}
    killed("kill while everything is recorded again", uids, 4, total)
    lines = app.lines()
    check("kill while everything is recorded again: every line is still done, with its old or its new clip",
          (statuses(app), sum(line["audio_path"] == old[line["uid"]] for line in lines) > 0), (Counter(done=total), True))
    end_check(check, "kill while everything is recorded again", app)

    # The write at the end of a call waits for chunks.json.
    def delayed(what, gone):
        for line in app.lines():
            if line["uid"] in gone:
                os.remove(app.path(line["audio_path"]))
        app.lines()     # marks them pending
        since = len(fakes.asked)
        with held_at(fakes, "drama3") as (arrived, go):
            job_id, _ = batch(app, gone, fast=True)
            held(check, what, arrived, app, job_id)
            handle = in_use(app.path("chunks.json"))
            go.set()
            job = app.wait(job_id)
        out = counts(check, what, job, gone)
        check(f"{what}: the moment (the job has ended, chunks.json still has the lines without their clips)",
              (job["state"], {disk_lines(app)[uid]["status"] for uid in gone} - {"done"} != set()), ("succeeded", True))
        check(f"{what}: the app shows the clips all the same, and rendered each line once",
              ({line["status"] for line in app.lines() if line["uid"] in gone}, outcome(out), len(sent(fakes, "drama3", since))),
              ({"done"}, {"done": len(gone)}, len(gone)))
        return handle

    handle = delayed("delayed write", uids[2:6])
    handle.close()
    until("the ends are saved", lambda: all(disk_lines(app)[uid]["status"] == "done" for uid in uids[2:6]), 90)
    check("delayed write: saved by the app's timer once the file is free, with the clips that the app showed", clip_faults(app, fakes, app.lines()), [])
    end_check(check, "delayed write", app)

    handle = delayed("kill before the delayed write", uids[6:10])
    app.kill()
    handle.close()
    app.start()
    check("kill before the delayed write: the lines were never recorded, so they are pending",
          sorted(line["uid"] for line in app.lines() if line["status"] != "done"), sorted(uids[6:10]))
    render_pending(check, "kill before the delayed write, resume", app, uids[6:10])
    end_check(check, "kill before the delayed write", app)

    # Lines edited while the render works: a clip of the old direction must not take the place of the good one.
    old = {line["uid"]: line["audio_path"] for line in app.lines()}
    since = len(fakes.asked)
    x, y = uids[0], uids[8]
    with held_at(fakes, "drama3") as (arrived, go):
        job_id, asked = batch(app, uids[:10], fast=True)
        held(check, "edit during the render", arrived, app, job_id)
        for uid in (x, y):
            app.post(f"/api/chunks/{uid}", {"instruct": "Much louder."})
        go.set()
        job = app.wait(job_id)
    out = counts(check, "edit during the render", job, asked)
    lines = {line["uid"]: line for line in app.lines()}
    check("edit during the render: the two edited lines are counted as changed meanwhile",
          (job["state"], outcome(out)), ("succeeded", {"done": 8, "invalidated": 2}))
    check("edit during the render: they keep the clip they had, which is out of date now",
          [(lines[uid]["status"], lines[uid]["audio_path"] == old[uid]) for uid in (x, y)], [("pending", True)] * 2)
    check("edit during the render: the clips of the old direction are not kept", clips(app), named(app))
    render_pending(check, "edit during the render, then a render of the rest", app, [x, y])
    check("its requests have the new direction",
          [request["body"]["input"].startswith("[much louder]") for request in sent(fakes, "drama3")[-2:]], [True, True])
    end_check(check, "edit during the render", app)

    older_render(app, check, fakes, uids[:8])
    stopped_retries(app, check, fakes)


def older_render(app, check, fakes, asked):
    """A fast batch renders a line, the user presses Gen on it, and the Gen ends before the batch writes its clips."""
    what, uid, since = "Gen during a batch", asked[0], len(fakes.asked)
    original, count = fakes._answer, []
    arrived, go, last = threading.Event(), threading.Event(), threading.Event()

    def answer(server, body):
        if server == "drama3" and not body["input"].endswith(PROBE):
            count.append(body)
            if len(count) == 3:     # the engine sends one request at a time: the Gen waits behind this one
                arrived.set()
                go.wait(WAIT_SECONDS)
            elif len(count) == len(asked) + 1:      # the batch's last request, once the Gen had its turn
                last.wait(WAIT_SECONDS)
        return original(server, body)

    fakes._answer = answer
    try:
        job_id, _ = batch(app, asked, fast=True)
        held(check, what, arrived, app, job_id)
        gen = app.post(f"/api/chunks/{uid}/generate", {"voice_revision": app.lists()["voice_revision"]})["job_id"]
        time.sleep(1)       # the Gen's job reaches the engine
        go.set()
        ended = app.wait(gen)
        newer = next(line["audio_path"] for line in app.lines() if line["uid"] == uid)
        check(f"{what}: the moment (the Gen succeeded and gave the line its clip while the batch runs)",
              (ended["state"], app.get(f"/api/jobs/{job_id}")["state"]), ("succeeded", "running"))
    finally:
        go.set()
        last.set()
        fakes._answer = original
    job = app.wait(job_id)
    out = counts(check, what, job, asked)
    check(f"{what}: the batch counts the line as changed meanwhile, by another render",
          (job["state"], outcome(out), out["reasons"].get(uid), len(sent(fakes, "drama3", since))),
          ("succeeded", {"done": len(asked) - 1, "invalidated": 1}, "another render gave the line a newer clip", len(asked) + 1))
    line = next(line for line in app.lines() if line["uid"] == uid)
    check(f"{what}: the line keeps the take of the Gen, and the clip of the batch is not kept",
          (line["status"], line["audio_path"] == newer, clips(app) == named(app)), ("done", True, True))
    end_check(check, what, app)


def stopped_retries(app, check, fakes):
    """A render whose clips fail their check for two lines, cancelled and killed while it renders them again."""
    set_tts(app, check_clips=True)
    until("the checks of the clips of before", lambda: not active_jobs(app), 60)
    lines = {line["uid"]: line for line in app.lines()}
    asked = [uid for uid, line in lines.items() if len(words(line["text"])) >= 8][:6]
    two = asked[:2]
    texts = [words(lines[uid].get("spoken") or lines[uid]["text"]) for uid in two]
    takes = Counter()

    def change(server, body, reply):
        """The two lines are heard without their last words, fewer at each take: every take fails in another way, so the
        render would make all its retries. The second hearing of a take hears what the first did."""
        status_, kind, data = reply
        if server != "hearing" or (heard := words(json.loads(data)["text"])) not in texts:
            return reply
        takes[n := texts.index(heard)] += body["hearing"] == "first"
        return status_, kind, json.dumps({"text": " ".join(heard[:-max(7 - takes[n], 3)])}).encode()

    def failed_lines():
        return sorted(line["uid"] for line in app.lines() if (line.get("check") or {}).get("state") == "failed")

    def retried(since):
        """The requests after those of the first pass."""
        return [words(request["text"]) for request in sent(fakes, "drama3", since)][len(asked):]

    with answers(fakes, change):
        what, since = "cancel during the retries", len(fakes.asked)
        with held_at(fakes, "drama3", skip=len(asked)) as (arrived, go):
            job_id, _ = batch(app, asked, fast=True)
            held(check, what, arrived, app, job_id)
            cancel(app, job_id)
            go.set()
            job = app.wait(job_id)
        out = counts(check, what, job, asked)
        check(f"{what}: cancelled; the retry of the two lines that was running ends, and no other is made",
              (job["state"], retried(since)), ("cancelled", texts))
        check(f"{what}: every line has a clip", (statuses(app)["done"], out["done"] + out["failed"]),
              (len(app.lines()), len(asked)))
        end_check(check, what, app)

        what, since = "kill during the retries", len(fakes.asked)
        takes.clear()
        with held_at(fakes, "drama3", skip=len(asked)) as (arrived, go):
            job_id, _ = batch(app, asked, fast=True)
            held(check, what, arrived, app, job_id)
            app.kill()
        app.start()
        until("the checks of the start", lambda: failed_lines() == sorted(two), 60)
        check(f"{what}: the moment (the first retry was asked for); the start renders nothing",
              retried(since), texts[:1])
        check(f"{what}: every line keeps a clip, and the two have their failed check",
              (statuses(app), failed_lines()), (Counter(done=len(app.lines())), sorted(two)))
        end_check(check, what, app)

    render_pending(check, "the two failed lines after the retries were stopped", app, two)
    check("then no check is failed", failed_lines(), [])
    set_tts(app, check_clips=False)
    end_check(check, "after the stopped retries", app)


# --- Clip checks ----------------------------------------------------------------------------------------------------------

def checks(book, check, fakes, work):
    """The checks of clips cancelled, killed and resumed, their write delayed, and a result that comes too late."""
    app = setup(fakes, work, book, rendered=True)
    total = len(app.lines())
    uids = [line["uid"] for line in app.lines()]

    def unheard():
        """All lines rendered anew with the checks off: nobody heard their clips."""
        set_tts(app, check_clips=False)
        app.render()

    def check_job():
        return until("the job that hears the clips", lambda: status(app, "clip_check")["running"] and status(app, "clip_check")["job_id"])

    def passed():
        return [uid for uid, line in disk_lines(app).items() if (line.get("check") or {}).get("state") == "passed"]

    def write_lines():
        """A request that writes chunks.json and changes no clip."""
        app.post(f"/api/chunks/{uids[0]}/speaker_ok", {"ok": True})

    # Cancel
    unheard()
    with held_at(fakes, "hearing", skip=2) as (arrived, go):
        set_tts(app, check_clips=True)
        job_id = check_job()
        held(check, "cancel", arrived, app, job_id)
        cancel(app, job_id)
        go.set()
        job = app.wait(job_id)
    states = check_states(app.lines())
    check("cancel: the job is cancelled; the clips heard are passed, the others unchecked, none waits",
          (job["state"], states["passed"] >= 2, states["passed"] + states["unverified"]), ("cancelled", True, total))
    since = len(fakes.heard)
    job = app.work("/api/check_clips", {})
    check("cancel: a check then hears the others, each once, and all pass",
          (len(fakes.heard) - since, job["outputs"]["checked"], job["outputs"]["failed"], check_states(app.lines())),
          (states["unverified"], states["unverified"], 0, Counter(passed=total)))
    end_check(check, "cancel", app)

    # Kill and resume
    unheard()
    with held_at(fakes, "hearing", skip=4) as (arrived, go):
        set_tts(app, check_clips=True)
        job_id = check_job()
        held(check, "kill", arrived, app, job_id)
        write_lines()       # the results wait for the next write of the lines, or a minute
        saved = len(passed())
        app.kill()
    since = len(fakes.heard)
    app.start()
    until("the checks of the start", lambda: check_states(app.lines())["passed"] == total, 60)
    check("kill: after the start the app hears the clips whose result was not saved, and only those",
          (len(fakes.heard) - since, 0 < saved < total), (total - saved, True))
    end_check(check, "resume", app)

    # The results wait for chunks.json.
    unheard()
    since = len(fakes.heard)
    with held_at(fakes, "hearing") as (arrived, go):
        set_tts(app, check_clips=True)
        job_id = check_job()
        held(check, "delayed write", arrived, app, job_id)
        with in_use(app.path("chunks.json")):
            go.set()
            job = app.wait(job_id)
            waiting = (len(passed()), check_states(app.lines()))
    check("delayed write: the moment (the job ended; the file has no result, the app shows them all)",
          waiting, (0, Counter(passed=total)))
    write_lines()
    check("delayed write: the next write of the lines saves them all, each clip heard once",
          (len(passed()), len(fakes.heard) - since), (total, total))
    end_check(check, "delayed write", app)

    # A result for a take that is no longer the line's: a second Gen ends while the first one's clip is being heard. The
    # hearing of the first take says other words; the hearing of the second is held, to see the line between the two.
    uid = uids[3]
    arrived, go, heard = [threading.Event(), threading.Event()], [threading.Event(), threading.Event()], []
    original = fakes._answer

    def answer(server, body):
        if server != "hearing" or len(heard) > 1:
            return original(server, body)
        n = len(heard) if body["hearing"] == "first" else 0     # only the first take is heard twice: it has other words
        if n == len(heard):
            heard.append(body)
            arrived[n].set()
            go[n].wait(WAIT_SECONDS)
        status_, kind, data = original(server, body)
        return status_, kind, data if n else json.dumps({"text": "Something else."}).encode()

    def gen():
        return app.post(f"/api/chunks/{uid}/generate", {"voice_revision": app.lists()["voice_revision"]})["job_id"]

    def line_now():
        return next(line for line in app.lines() if line["uid"] == uid)

    old_take = disk_lines(app)[uid]["clip_version"]
    fakes._answer = answer
    try:
        first = gen()
        held(check, "late result", arrived[0], app, first)
        take = until("the first new take", lambda: disk_lines(app)[uid]["clip_version"] != old_take and disk_lines(app)[uid]["clip_version"])
        second = gen()
        newer = until("the second new take", lambda: disk_lines(app)[uid]["clip_version"] not in (old_take, take)
                      and disk_lines(app)[uid]["clip_version"])
        go[0].set()
        check("late result: the moment (the first take's result has landed, the second take is being heard)",
              arrived[1].wait(WAIT_SECONDS), True)
        between = line_now()
        check("late result: the result of the first take is not on the line of the second",
              (between["check"]["state"] in ("pending", "checking"), between["check"]["take"] == newer), (True, True))
    finally:
        for event in go:
            event.set()
        fakes._answer = original
    ends = [app.wait(first), app.wait(second)]
    line = line_now()
    check("late result: the line keeps the second take, which passes its own check",
          (line["status"], line["check"]["state"], line["check"]["take"] == newer), ("done", "passed", True))
    check("late result: the second job succeeds", ends[1]["state"], "succeeded")
    end_check(check, "late result", app)


# --- Merge ----------------------------------------------------------------------------------------------------------------

def merge(book, check, fakes, work):
    """Exports cancelled, killed and made again, their write delayed, and lines that change while one is made."""
    app = setup(fakes, work, book, rendered=True)
    app.finish()

    def exports_():
        return {rel: sha for rel, sha in app.digests().items() if rel.startswith("exports/")}

    def current():
        return {kind: entry["current"] for kind, entry in app.get("/api/exports")["final"].items() if entry}

    def outdate(n):
        """A new clip of one line: the finals are of the old one."""
        uid = app.lines()[n]["uid"]
        job_id, asked = batch(app, [uid])
        app.wait(job_id)
        check("a new clip makes the finals outdated", current(), {"mp3": False, "m4b": False})

    @contextlib.contextmanager
    def gate():
        path = app.root + ".gate"
        open(path, "w").close()
        try:
            yield lambda: until("the encode", lambda: os.path.exists(path + "-arrived"))
        finally:
            for name in (path, path + "-arrived"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(name)

    def start(kind):
        return app.post("/api/merge" if kind == "mp3" else "/api/merge_m4b", {} if kind == "mp3" else {"title": "Qualification"})["job_id"]

    def making():
        return glob.glob(app.path("exports/.tmp-*"), include_hidden=True)

    outdate(0)
    before = exports_()
    for kind in ("mp3", "m4b"):
        with gate() as arrived:
            job_id = start(kind)
            arrived()
            check(f"cancel of the {kind}: the moment (the encode is held, the job runs, its folder is there)",
                  (app.get(f"/api/jobs/{job_id}")["state"], len(making())), ("running", 1))
            cancel(app, job_id)
        job = app.wait(job_id)
        check(f"cancel of the {kind}: cancelled, and the exports are the files of before", (job["state"], changed(before, exports_())),
              ("cancelled", []))
    end_check(check, "cancel", app)

    for kind in ("mp3", "m4b"):
        with gate() as arrived:
            job_id = start(kind)
            arrived()
            app.kill()
            left = len(making())
        app.start()
        check(f"kill during the {kind}: its folder was left, the start removes it, the exports are those of before",
              (left, len(making()), changed(before, exports_())), (1, 0, []))
    end_check(check, "kill", app)
    app.finish()
    check("then both finals are made and current", current(), {"mp3": True, "m4b": True})

    # The list of the exports held open when the new file is published.
    def mp3s():
        return set(os.listdir(app.path("exports/mp3")))

    for what, seconds in (("long delay", 3), ("short delay", 0.2)):
        outdate(1 if seconds > 1 else 2)
        files, listed, before = mp3s(), app.read("exports/exports.json"), exports_()
        with in_use(app.path("exports/exports.json")):
            job_id = start("mp3")
            until("the new file has its place", lambda: mp3s() - files, 60)
            time.sleep(seconds)
            waited = app.read("exports/exports.json") == listed
        job = app.wait(job_id)
        check(f"{what}: the moment (the new file is there, the list still the old one)", waited, True)
        if seconds > 1:
            check(f"{what}: the job fails, the list and the files are those of before", (job["state"], changed(before, exports_())),
                  ("failed", []))
            app.work("/api/merge", {})
        else:
            check(f"{what}: it succeeds late", job["state"], "succeeded")
        check(f"{what}: then the final is current, the only MP3", (current()["mp3"], len(mp3s())), (True, 1))
        end_check(check, what, app)

    # Lines or pauses that change while the export is made: it must not take the place of a final that is current.
    pause = app.get("/api/config")["tts"]["pause_same_speaker_ms"]
    app.finish()
    final = app.get("/api/exports")["final"]["mp3"]["path"]
    set_tts(app, pause_same_speaker_ms=pause + 100)
    with gate() as arrived:
        job_id = start("mp3")
        arrived()
        set_tts(app, pause_same_speaker_ms=pause)
    job = app.wait(job_id)
    entry = app.get("/api/exports")["final"]["mp3"]
    check("changed back meanwhile: the job fails, and the current final of before stays",
          (job["state"], entry["path"] == final, entry["current"], os.path.isfile(app.path(final))), ("failed", True, True, True))
    with gate() as arrived:
        job_id = start("mp3")
        arrived()
        app.post(f"/api/chunks/{app.lines()[4]['uid']}", {"instruct": "Edited."})
    job = app.wait(job_id)
    entry = app.get("/api/exports")["final"]["mp3"]
    check("a line edited meanwhile: the job fails, and no final counts as current or can be downloaded",
          (job["state"], entry["current"], app.send("GET", "/api/audiobook").status_code), ("failed", False, 409))
    render_pending(check, "the edited line again", app)
    app.finish()
    check("then the finals are current", current(), {"mp3": True, "m4b": True})
    end_check(check, "changed meanwhile", app)


CASES = {"retries": retries}
for _book in BOOKS:
    for _name, _case in (("renders", renders), ("script", functools.partial(stage, "script")),
                         ("review", functools.partial(stage, "review")), ("design", design), ("render", render),
                         ("check", checks), ("merge", merge)):
        _named = functools.partial(_case, _book)
        _named.__doc__ = f"book {_book}: {(getattr(_case, 'func', _case)).__doc__}"
        CASES[f"{_name}_b{_book}"] = _named


if __name__ == "__main__":
    if "--real" in sys.argv[1:]:
        import g5_real
        sys.exit(g5_real.main(sys.argv[1:]))
    run_cases(CASES)
