"""The real part of G5 (g5_recovery.py --real runs it): on copies of finished projects of the four books, Gen of one line,
Render Pending, one speaker again, a fast and a parallel batch, book 2's supplied and persona voices together, and an app
killed in the middle of a render and resumed, with Drama 3 on the card and with Qwen3-TTS in the app. Whisper checks the
clips. The results go to WORK/g5_real.json.

  <python> -B qualification/g5_recovery.py --real WORK --books DIR --kernel PYTHON --models DIR

DIR has the finished data roots as DIR/book<n>/alexandria; they are only read. PYTHON is that of the notebook's kernel,
whose Step 11 helper starts the Drama 3 server."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections import Counter
from pathlib import Path

import harness
import server_process
from harness import HERE, App, Check, until
from g5_recovery import batch, clips, counts, disk_lines, end_check, named, outcome

# What of a data root is the project: the finished roots are copies of the whole repo too.
PROJECT = ("annotated_script.json", "character_guide.json", "chunks.json", "persona_lines.json", "persona_progress.json",
           "review_result.json", "script_sources.json", "state.json", "text_check.json", "voice_config.json", "voicelines",
           "exports", "designed_voices", "clone_voices", "persona_refs", "uploads")
JOB_SECONDS = 1800


def copy_project(source, root):
    """A data root of its own with the project of `source`."""
    root.mkdir(parents=True)
    for name in PROJECT:
        if (source / name).is_dir():
            shutil.copytree(source / name, root / name)
        elif (source / name).is_file():
            shutil.copyfile(source / name, root / name)
    shutil.copyfile(source / "app" / "config.json", root / "config.json")
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    book = state["input_file_path"].replace("\\", "/")
    state["input_file_path"] = str(root.resolve() / book[book.index("/uploads/") + 1:])
    (root / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


class Project:
    """A copy of a finished project with its app, and what was done to it."""

    def __init__(self, check, results, books, work, book):
        root = work / "data" / f"book{book}"
        shutil.rmtree(root, ignore_errors=True)
        copy_project(books / f"book{book}" / "alexandria", root)
        self.check, self.results, self.book = check, results, book
        self.app = App(root, None)
        lines = self.lines()
        self.orphans = clips(self.app) - named(self.app)
        states = Counter((line.get("check") or {}).get("state") for line in lines if line["has_word"])
        self.note("the copy", lines=len(lines), states=dict(states), clips_no_line_names=len(self.orphans))

    def note(self, what, **facts):
        self.results.append({"book": self.book, "operation": what, **facts})
        print(f"  book {self.book}, {what}: {facts}", flush=True)

    def lines(self):
        return self.app.lines()

    def wait(self, job_id):
        deadline = time.time() + JOB_SECONDS
        while time.time() < deadline:
            job = self.app.get(f"/api/jobs/{job_id}")
            if job["state"] not in ("queued", "running"):
                return job
            time.sleep(0.5)
        raise RuntimeError(f"the job {job_id} did not end within {JOB_SECONDS} s")

    def takes(self):
        return {uid: line.get("clip_version") for uid, line in disk_lines(self.app).items()}

    def judged(self, what, job, asked, before, began):
        """The counts and the end of a render job: every line asked for has a new take, no other line has another one,
        and none failed. A clip that the check calls uncertain is one for the user to hear: it is noted with what was
        heard."""
        out = counts(self.check, what, job, asked)
        lines = {line["uid"]: line for line in self.lines()}
        checks_ = {uid: lines[uid].get("check") or {} for uid in asked}
        self.check(f"{what}: the job, the lines done or uncertain, and those without a clip",
                   (job["state"], out["done"] + out["uncertain"], sorted(uid for uid in asked if lines[uid]["status"] != "done")),
                   ("succeeded", len(asked), []))
        after = self.takes()
        self.check(f"{what}: the lines with a new take are those asked for",
                   sorted(uid for uid in after if after[uid] != before.get(uid)), sorted(asked))
        self.note(what, lines=len(asked), seconds=round(time.time() - began), attempts=out["attempts"], outcome=outcome(out),
                  checks=dict(Counter(check.get("state") for check in checks_.values())),
                  uncertain={lines[uid]["id"] + 1: check.get("heard") for uid, check in checks_.items()
                             if check.get("state") == "uncertain"},
                  speakers=dict(Counter(lines[uid]["speaker"] for uid in asked)))

    def render(self, what, asked, fast=False):
        before, began = self.takes(), time.time()
        job_id, asked = batch(self.app, asked, fast)
        self.judged(what, self.wait(job_id), asked, before, began)

    def gen(self, what, uid):
        before, began = self.takes(), time.time()
        job_id = self.app.post(f"/api/chunks/{uid}/generate", {"voice_revision": self.app.lists()["voice_revision"]})["job_id"]
        self.judged(what, self.wait(job_id), [uid], before, began)

    def pending(self):
        return [line["uid"] for line in self.lines()
                if line["has_word"] and (line["status"] != "done" or (line.get("check") or {}).get("state") == "failed")]

    def lose(self, what, uids):
        """Delete the clips of these lines: they are pending then, and Render Pending takes exactly them."""
        for line in self.lines():
            if line["uid"] in uids:
                os.remove(self.app.path(line["audio_path"]))
        self.check(f"{what}: the lines that Render Pending takes after their clips are gone", sorted(self.pending()), sorted(uids))

    def short_lines(self, speaker=None, n=1, skip=()):
        """The uids of the n shortest lines of 4 words or more, of the speaker."""
        lines = [line for line in self.lines() if len(line["text"].split()) >= 4 and line["uid"] not in skip
                 and speaker in (None, line["speaker"])]
        return [line["uid"] for line in sorted(lines, key=lambda line: len(line["text"]))[:n]]

    def kill_and_resume(self, what, asked):
        """Render Pending in parallel; the app killed when some lines are recorded and the others are not."""
        self.lose(what, asked)
        job_id, _ = batch(self.app, asked)
        until(f"{what}: two lines recorded", lambda: sum(disk_lines(self.app)[uid]["status"] == "done" for uid in asked) >= 2,
              JOB_SECONDS)
        state = self.app.get(f"/api/jobs/{job_id}")["state"]
        self.app.kill()
        kept = {uid: line["audio_path"] for uid, line in disk_lines(self.app).items() if uid in asked and line["status"] == "done"}
        self.check(f"{what}: the moment (the job ran, some of its lines were recorded and some not)",
                   (state, 0 < len(kept) < len(asked)), ("running", True))
        began = time.time()
        self.app.start()
        lines = {line["uid"]: line for line in self.lines()}
        self.check(f"{what}: after the start the recorded clips are kept, the other lines are pending, none is generating",
                   (all(lines[uid]["status"] == "done" and lines[uid]["audio_path"] == path for uid, path in kept.items()),
                    sorted(self.pending()), Counter(line["status"] for line in lines.values())["generating"]),
                   (True, sorted(set(asked) - set(kept)), 0))
        self.note(f"{what}: killed", recorded=len(kept), of=len(asked), start_seconds=round(time.time() - began))
        self.render(f"{what}: resumed with Render Pending", self.pending(), fast=True)

    def end(self):
        stages = self.app.get("/api/runtime")["stages"]
        self.note("runtime", **{stage: ((stages[stage]["device"] or {}).get("name"), stages[stage]["precision"])
                                for stage in ("tts", "whisper", "drama3")})
        end_check(self.check, f"book {self.book}", self.app, self.orphans)
        self.app.kill()


def every_way(project, kill_lines=8):
    """Gen, Render Pending, one speaker again, a fast and a parallel batch, and a kill with resume."""
    name = f"book {project.book}"
    project.gen(f"{name}: Gen of one line", project.short_lines()[0])
    lost = project.short_lines(n=3, skip=project.short_lines())
    project.lose(f"{name}: 3 clips deleted", lost)
    project.render(f"{name}: Render Pending", project.pending(), fast=True)
    by_speaker = Counter(line["speaker"] for line in project.lines() if line["has_word"])
    speaker = min((s for s in by_speaker if by_speaker[s] >= 2), key=by_speaker.get)
    project.render(f"{name}: one speaker again ({speaker})",
                   [line["uid"] for line in project.lines() if line["speaker"] == speaker and line["has_word"]], fast=True)
    six = project.short_lines(n=6)
    project.render(f"{name}: a fast batch", six[:3], fast=True)
    project.render(f"{name}: a parallel batch", six[3:])
    project.kill_and_resume(f"{name}: kill during a render", project.short_lines(n=kill_lines, skip=six))


def drama3(check, results, books, work):
    project = Project(check, results, books, work, 1)
    every_way(project)
    project.end()


def qwen(check, results, books, work):
    project = Project(check, results, books, work, 2)
    routes = {speaker: route.get("engine", route.get("error")) for speaker, route in project.app.get("/api/routes").items()}
    voices = project.app.json("voice_config.json")
    check("book 2: the engine of each speaker, and the folder of its reference",
          {speaker: (routes[speaker], voices[speaker]["ref_audio"].split("/")[0]) for speaker in voices},
          {speaker: ("qwen_base", "clone_voices" if speaker == "DELLA" else "designed_voices") for speaker in voices})
    mixed = [uid for speaker, n in (("DELLA", 2), ("JIM", 2), ("MADAME", 1), ("NARRATOR", 1))
             for uid in project.short_lines(speaker, n)]
    project.render("book 2: the mixed cast in one fast batch (supplied voice and personas)", mixed, fast=True)
    every_way(project)
    project.end()
    for book in (3, 4):
        project = Project(check, results, books, work, book)
        one, two = project.short_lines(), project.short_lines(n=2, skip=project.short_lines())
        project.gen(f"book {book}: Gen of one line", one[0])
        project.lose(f"book {book}: 2 clips deleted", two)
        project.render(f"book {book}: Render Pending", project.pending(), fast=True)
        project.end()


def gpu():
    return subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader"],
                          capture_output=True, text=True).stdout.strip()


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--real", type=Path, metavar="WORK", required=True)
    parser.add_argument("--books", type=Path, required=True)
    parser.add_argument("--kernel", required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--part", choices=("drama3", "qwen"), nargs="*", default=["drama3", "qwen"])
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    work = args.real.resolve()
    work.mkdir(parents=True, exist_ok=True)

    def notebook(*arguments):
        return subprocess.run([args.kernel, "-B", HERE / "notebook_run.py", *map(str, arguments)]).returncode

    if not (work / "alexandria").exists() and notebook("prepare", work, "--models", args.models, "--venv",
                                                       Path(sys.executable).parent.parent):
        return 1
    os.environ.update(HF_HOME=str(args.models.resolve() / "huggingface"), HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
    check, results, began = Check(), [], time.time()
    for part in args.part:
        results.append({"part": part, "gpu_before": gpu()})
        print(f"\n==== {part}: GPU {results[-1]['gpu_before']}", flush=True)
        try:
            if part == "drama3" and notebook("run", work, HERE / "choices" / "book1.json", "Step 1", "Step 3", "py:start_tts()"):
                raise RuntimeError("the Drama 3 server did not start")
            {"drama3": drama3, "qwen": qwen}[part](check, results, args.books.resolve(), work)
        except Exception:
            check.bad += 1
            print("    BAD  the part stopped:\n" + traceback.format_exc(), flush=True)
        finally:
            while harness._running:     # an app that a part which stopped left, with its model on the card
                if record := server_process.identity(harness._running.pop().pid):
                    server_process.stop(record)
            if part == "drama3":
                notebook("stop", work)
    (work / "g5_real.json").write_text(json.dumps(
        {"checks_ok": check.good, "checks_bad": check.bad, "operations": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{check.good} checks ok, {check.bad} bad, {time.time() - began:.0f} s")
    return 1 if check.bad else 0
