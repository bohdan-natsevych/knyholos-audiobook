"""Runs the plan of stage_plan against a running app, by its API, for the local notebook.

The app is the only one that knows what is done: before every stage the runner asks it again and plans anew. The runner
keeps in a file which job it waits for, so that a kernel that was restarted goes on with that job and starts nothing
twice, and which stages a run that starts over has behind it.
Only the standard library: the notebook's kernel, another Python than the app's, imports it."""
import contextlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path

import stage_plan

STARTUP_WAIT = 180      # seconds in which the app has to answer (again)
QUIET_WAIT = 30 * 60    # seconds without a new line in the log of a job; the LLM can read a whole book for 15 minutes
POLL = 2
# How often a stage runs in one run. The second time asks the LLM only for the parts that failed.
TRIES = {"script": 2, "review": 2}
# Stages without whose result the next ones cannot work.
_NEEDED = {"import", "compile", "design", "voice"}
_JOB_TASKS = {"script": "script", "review": "review", "compile": "persona", "design": "persona", "render": "audio",
              "checks": "audio", "export": "audio"}
_SHOWN = 20     # differences between the book and the lines


class Stopped(Exception):
    """The run cannot go on without a person; the message says why and what to do."""


class Refused(RuntimeError):
    """A server refused a request: the message has its reason, `code` is the HTTP status and `reply` the JSON reply ({}
    without one)."""
    def __init__(self, message, code, reply):
        super().__init__(message)
        self.code, self.reply = code, reply


def _open(request, timeout):
    """(the JSON reply, its headers). Raises Refused, and an OSError without a usable answer."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), response.headers
    except urllib.error.HTTPError as e:
        reason, reply = e.read().decode("utf-8", "replace"), {}
        with contextlib.suppress(ValueError, KeyError, TypeError):      # else no reply of the app: shown as it is
            reply = json.loads(reason)
            reason = reply["detail"]
        raise Refused(f"{reason or e.reason} (HTTP {e.code}, {request.full_url})", e.code,
                      reply if isinstance(reply, dict) else {}) from None
    except (http.client.HTTPException, ValueError) as e:
        raise ConnectionError(f"{request.full_url}: {e or type(e).__name__}") from None


def http_json(url, payload=None, timeout=10):
    """The JSON reply of a server, to a GET or to a POST of `payload` (see _open for the errors)."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    return _open(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}), timeout)[0]


def http_upload(url, path, timeout=600):
    """The JSON reply to a POST of the file."""
    path, boundary = Path(path), uuid.uuid4().hex
    name = path.name.replace("\\", "\\\\").replace('"', '\\"')
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8") + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    return _open(urllib.request.Request(url, data=body, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}"}), timeout)[0]


def unseen(seen, logs):
    """The lines of a job's log that are not in `seen`, its previous copy: the log drops its oldest lines past 5000."""
    for k in range(len(seen) + 1):
        if logs[:len(seen) - k] == seen[k:]:
            return logs[len(seen) - k:]
    return logs


def job_end(job):
    """How a job ended, from its state, its error and, for a render, its count of the lines."""
    text = f"The task {job['state'] if job['state'] != 'cancelled' else 'was cancelled'}"
    text += f": {job['error'].rstrip('.')}." if job["error"] else "."
    lines = job["outputs"]
    if "requested" in lines:
        text += f" {lines['done']} of {lines['requested']} line(s) are done"
        text += "".join(f", {lines[key]} {name}" for key, name in (
            ("failed", "failed"), ("uncertain", "uncertain (listen to them in the Editor)"),
            ("cancelled", "not rendered"), ("skipped", "skipped"),
            ("invalidated", "changed meanwhile")) if lines[key]) + "."
    return text


def _wish(choice):
    """What a choice asks for, whether or not it goes on with what is there."""
    return {key: value for key, value in choice.items() if key != "resume"}


class Runner:
    """`url` of the app, `record`: the file that the runner keeps, `start` and `stop`: {service: function} for the
    services of stage_plan (all but "app models", which the app unloads itself), `download(name)`: get a download of the
    plan if it is missing."""

    def __init__(self, url, record, start=None, stop=None, download=lambda name: None):
        self.url, self.record_path = url, Path(record)
        self.start, self.download = start or {}, download
        self.stop = {"app models": self._unload_app_models, **(stop or {})}

    # --- The app -------------------------------------------------------------

    def get(self, path, timeout=60):
        return http_json(self.url + path, timeout=timeout)

    def post(self, path, body, timeout=600):
        """A request whose reply is its result."""
        return http_json(self.url + path, body, timeout)

    def _revision(self, path, header):
        return _open(urllib.request.Request(self.url + path), 60)[1][header]

    def _unload_app_models(self):
        self.post("/api/unload", {})

    def state(self, choice):
        """stage_plan.project_state of the project of the app."""
        config, status = self.get("/api/config"), self.get("/api/project/status")
        if status["interrupted_open"]:
            raise Stopped("opening a project was interrupted. In the browser, 2. Script: open one of the projects it names.")
        if status["error"]:
            raise Stopped(status["error"])
        multi = choice["narration"] == "multi" and status["narration"]["mode"] == "multi" and status["lines"]
        return stage_plan.project_state(
            config, status, self.get("/api/routes"),
            multi and self.get("/api/personas/status?new_only=true")["compile_current"], self.get("/api/exports"))

    # --- The record ----------------------------------------------------------

    def _read_record(self):
        try:
            return {"choice": None, "done": [], "job": None, **json.loads(self.record_path.read_text(encoding="utf-8"))}
        except (OSError, ValueError):
            return {"choice": None, "done": [], "job": None}

    def _write_record(self, **changes):
        self.record.update(changes)
        part = self.record_path.with_name(self.record_path.name + ".part")
        part.write_text(json.dumps(self.record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(part, self.record_path)

    # --- Jobs ----------------------------------------------------------------

    def follow(self, job_id):
        """Print the log of a job until it ends, and return the job; None when the app does not know it (any more).
        Raises Stopped, and leaves the job running, when the app stops answering or the job has been quiet for too long."""
        seen, silent_since = [], None
        while True:
            try:
                job = self.get(f"/api/jobs/{job_id}", timeout=10)
            except Refused as e:
                if e.code == 404:
                    return None
                raise
            except OSError as e:
                silent_since = silent_since or time.monotonic()
                if time.monotonic() - silent_since > STARTUP_WAIT:
                    raise Stopped(f"Alexandria has not answered for {STARTUP_WAIT} seconds ({e}). Look at its log "
                                  '(watch_log("app")), then run this cell again: it goes on with the same task.') from None
                time.sleep(POLL)
                continue
            silent_since = None
            for line in unseen(seen, job["logs"]):
                print(line, flush=True)
            seen = job["logs"]
            if job["state"] not in ("queued", "running"):
                return job
            if job["quiet_seconds"] > QUIET_WAIT:
                raise Stopped(f"The task has written nothing for {job['quiet_seconds'] / 60:.0f} minutes. It still runs: look "
                              "at the log of its server (the last cells of this notebook). Run this cell again to go on "
                              "waiting, or cancel the task in the browser.")
            time.sleep(POLL)

    def _running(self, task):
        """The id of the job of the task that runs now."""
        latest = self.get(f"/api/status/{task}")
        return latest["job_id"] if latest["running"] else None

    def _accepted(self, task, before, wait=0):
        """The id of the job of the task that was accepted after the job `before`, for a request whose reply was lost;
        None when there is none, also not in the next `wait` seconds."""
        deadline = time.monotonic() + wait
        while True:
            latest = None
            try:
                latest = self.get(f"/api/status/{task}")["job_id"]
            except OSError as e:
                if time.monotonic() > deadline:
                    raise Stopped(f"Alexandria does not answer ({e}), and nobody knows whether it took the last request. "
                                  "Look at its log, then run this cell again: it finds out.") from None
            if latest and latest != before:
                return latest
            if time.monotonic() > deadline:
                return None
            time.sleep(POLL)

    def submit(self, stage, path, body):
        """Start the job of a stage and return its id, or None after another job was in its way and has ended."""
        task = _JOB_TASKS[stage]
        before = self.get(f"/api/status/{task}")["job_id"]
        self._write_record(job={"stage": stage, "task": task, "before": before, "id": None})
        try:
            job_id = http_json(self.url + path, body, timeout=60)["job_id"]
        except Refused as e:
            self._write_record(job=None)
            other = e.reply.get("job")
            if other:
                print(f"{e}\nGoing on after it.")
                self.follow(other["id"])
                return None
            raise
        except OSError as e:
            print(f"No reply to the request ({e}): looking whether Alexandria took it.")
            job_id = self._accepted(task, before, STARTUP_WAIT)
            if job_id is None:
                self._write_record(job=None)
                raise Stopped("Alexandria did not take the request. Run this cell again.") from None
        self._write_record(job={**self.record["job"], "id": job_id})
        return job_id

    def take_up(self):
        """Wait for the work that runs already: the job of the record, and whatever the browser started."""
        job = self.record["job"]
        if job:
            job_id = job["id"] or self._accepted(job["task"], job["before"])
            if job_id:
                print(f"Going on with the {job['stage']} stage that was started before.")
                ended = self.follow(job_id)
                if ended is None and (running := self._running(job["task"])):   # the app was started again meanwhile
                    ended = self.follow(running)
                self._ended(job["stage"], ended)
            else:
                self._write_record(job=None)
        for task in ("script", "review", "persona", "audio", "line", "clip_check"):
            if job_id := self._running(task):
                print(f"Waiting for what runs in Alexandria already ({task}).")
                self.follow(job_id)

    def _ended(self, stage, job):
        """What the end of a stage's job means for the run. `job` None: the app was started again and its end is unknown."""
        done = self.record["done"]
        if job is None:
            # What the other stages did shows in the project; a script that is written again takes hours.
            lost = stage == "script" and self.record["choice"] is not None
            self._write_record(job=None, unknown="script" if lost else None)
            print(f"Alexandria was started again during the {stage} stage: its end is not known.")
            return
        print(job_end(job))
        written = stage in ("script", "review") and job["outputs"].get("script_written")
        if job["state"] == "succeeded" or written:
            done = [*done, stage]
        self._write_record(job=None, done=done)
        if job["state"] == "cancelled":
            raise Stopped(f"The {stage} stage was cancelled. Run this cell again to go on with it.")
        if job["state"] == "failed" and not written and not job["outputs"].get("done"):
            raise Stopped(f"The {stage} stage failed: {job['error']}")

    # --- The run -------------------------------------------------------------

    def run(self, choice, wanted=None):
        """Do what the plan of the choice says until the final MP3 is made. Returns False when it stopped before, having
        printed why and what to do; the same call goes on from there. `wanted`: the settings that the app must have."""
        return self._until_stopped(self._run, choice, wanted or {})

    def plan(self, choice):
        """What run would do now, for a person to read. Raises Stopped when it could not begin."""
        self.record = self._read_record()
        problems = stage_plan.choice_problems(choice)
        if problems:
            raise Stopped("; ".join(problems))
        state, done = self.state(choice), self._behind(choice)
        self._require_same_book(choice, state, done)
        return stage_plan.plan_stages(choice, state, done)

    def _behind(self, choice):
        """The stages that a run which starts over has behind it."""
        return self.record["done"] if not choice["resume"] and self.record["choice"] == _wish(choice) else []

    def _require_same_book(self, choice, state, done):
        """Stop when the choice goes on with lines that are not its own."""
        replaces = not choice["resume"] and "script" not in done
        if not replaces and (why := stage_plan.conflict(choice, state)):
            raise Stopped(f"{why}. Open the project that you mean (2. Script in the browser), change the choice, or start over "
                          "with RESUME = False" + ("" if choice["resume"] else f" after deleting {self.record_path}") + ".")

    def run_stage(self, choice, name):
        """Do one stage of the choice, with its servers, whatever the project lacks. Returns as run does."""
        return self._until_stopped(self._run_stage, choice, name)

    def _until_stopped(self, work, *args):
        try:
            work(*args)
            return True
        except (Stopped, Refused) as e:
            print(f"\nSTOPPED: {e}")
        except OSError as e:
            print(f"\nSTOPPED: Alexandria does not answer ({e}). Run this cell again.")
        except KeyboardInterrupt:
            print("\nStopped watching. What runs in Alexandria goes on: run this cell again to go on with it.")
        return False

    def _take_part(self, choice):
        """What every run begins with."""
        problems = stage_plan.choice_problems(choice)
        if problems:
            raise Stopped("; ".join(problems))
        self.start["app"]()
        self.record = self._read_record()
        self.take_up()

    def _run_stage(self, choice, name):
        self._take_part(choice)
        state = self.state(choice)
        try:
            stage = stage_plan.one_stage(choice, state, name)
        except ValueError as e:
            raise Stopped(str(e)) from None
        self._require_details(choice, stage)
        self.make_ready(stage)
        self._do(stage, choice, state)

    def _run(self, choice, wanted):
        self._take_part(choice)
        self._require_settings(wanted)
        self._begin(choice)
        runs, first = Counter(), True
        while True:
            for task in ("clip_check", "line"):     # its clips are part of what is judged next
                if job_id := self._running(task):
                    self.follow(job_id)
            state = self.state(choice)
            tried = {name for name, count in runs.items() if count >= TRIES.get(name, 1)}
            done = self.record["done"]
            plan = stage_plan.plan_stages(choice, state, done, tried)
            self._require_same_book(choice, state, done)
            unfinished = tried & _NEEDED & stage_plan.lacking_stages(choice, state)
            if unfinished:
                raise Stopped(f"The {sorted(unfinished)[0]} stage ended, but Alexandria says that its work is not complete: "
                              + self._voices_text(state))
            if first:
                self._say_what_it_does(choice, state, plan)
                first = False
            if not plan:
                break
            stage = plan[0]
            self._require_details(choice, stage)
            self._require_person(stage, state)
            print(f"\n=== {stage['name']} ({time.strftime('%H:%M')}) ===")
            self.make_ready(stage)
            if self._do(stage, choice, state):
                runs[stage["name"]] += 1
        final = self.get("/api/exports")["final"]["mp3"]
        print(f"\nDone ({time.strftime('%H:%M')}). The audiobook is {final['path']} in the Alexandria folder; "
              "5. Result in the browser downloads it and makes an M4B.")

    def make_ready(self, stage):
        """Free the GPU of what the stage does not use, get what is missing, and start its services: the one place that
        does it."""
        try:
            for name in stage["stops"]:
                self.stop[name]()
            for name in stage["downloads"]:
                self.download(name)
            for name in stage["services"]:
                self.start[name]()
        except (RuntimeError, OSError) as e:
            raise Stopped(str(e)) from None

    def _begin(self, choice):
        if choice["resume"]:
            self._write_record(choice=None, done=[], unknown=None)
        elif self.record["choice"] != _wish(choice):
            self._write_record(choice=_wish(choice), done=[], unknown=None)
        elif self.record.get("unknown"):
            raise Stopped("Nobody knows whether the new script was written before Alexandria was started again. Look at "
                          "4. Editor in the browser. If it has the new lines, set RESUME = True; if not, delete "
                          f"{self.record_path}. Then run this cell again.")
        elif self.record["done"]:
            print("Going on with the run that this choice has started over. To start over once more, delete "
                  f"{self.record_path}.")

    def _require_settings(self, wanted):
        try:
            current = self.get("/api/config")
        except Refused as e:
            raise Stopped(f"{e}. In the browser, 1. Setup: correct the settings and save them.") from None
        changes = stage_plan.settings_changes(current, wanted)
        if changes:
            raise Stopped("the settings of Alexandria are not those of the choice:\n"
                          + "\n".join(f"  {name}: {now!r}, the choice needs {new!r}" for name, now, new in changes)
                          + "\nSave those of the choice (Step 4: save_settings()), or change the choice.")

    def _say_what_it_does(self, choice, state, plan):
        names = [stage["name"] for stage in plan]
        print("Stages: " + (", ".join(names) or "nothing is left to do"))
        if "script" in names and state["lines"] and not plan[names.index("script")]["api"]["body"]["only_failed"]:
            status = self.get("/api/project/status")
            print(f"The new script replaces the {state['lines']} lines of {state['book']} with their edits and clips; "
                  "Alexandria saves the project as an automatic backup first (2. Script, Projects).")
            if status["retry_excluded"]:
                print(f"{status['retry_excluded']} of them lost their speakers in failed script chunks. The LLM could be asked "
                      "for these alone only with the settings and the character guide of that script.")
        if "script" in names or "import" in names:
            return
        if choice["narration"] == "single" and "voice" not in names and "design" not in names:
            print(f"{state['narrator']} keeps the voice that it has in 3. Voices: the choice only gives one to a narrator "
                  "without a voice.")
        if choice["narration"] == "multi" and choice["review"] != "none" and "review" not in names and state["review"] != "done":
            print("The script has no complete review, but a review would drop the edits and clips of the lines: "
                  "Step 7 reviews it if you want that.")

    def _require_details(self, choice, stage):
        if stage["name"] == "import" and not os.path.isfile(choice.get("book") or ""):
            raise Stopped(f"there is no book file {choice.get('book')!r}: set BOOK in the choice.")
        if stage["name"] in ("voice", "design"):
            missing = stage_plan.missing_details(choice)
            if missing:
                raise Stopped(f"voice_source {choice['voice_source']!r} needs {' and '.join(missing).upper()} in the choice.")
            if choice["voice_source"] == "manual_clone" and not os.path.isfile(choice["clip"]):
                raise Stopped(f"there is no clip {choice['clip']!r}: set CLIP in the choice.")

    def _require_person(self, stage, state):
        """Stop where only a person can decide. Nothing is approved or accepted here."""
        if stage["name"] in ("render", "export"):
            check = self.get("/api/text_check", timeout=600)
            if check["unresolved"] or check["fallback_lines"]:
                raise Stopped(f"{text_check_text(check)}\nIn the browser, 4. Editor: fix or approve each difference (Text check), "
                              "and give these lines their speakers or mark Speaker is fine. Then run this cell again.")
            nobody = state["routes"].get("(no speaker)")
            if nobody:
                raise Stopped(f"Some lines have no speaker ({nobody['error']}). Give them one in 4. Editor, then run this cell again.")

    @staticmethod
    def _voices_text(state):
        errors = [f"{speaker}: {route['error']}" for speaker, route in state["routes"].items() if "error" in route]
        return ("\n  ".join(["these speakers have no voice that can be used:", *errors[:_SHOWN]])
                + "\nGive them one in 3. Voices, then run this cell again." if errors else "look at the log above.")

    def _do(self, stage, choice, state):
        """Do one stage. Returns False when other work was in its way: the plan is made again."""
        name, path, body = stage["name"], stage["api"]["path"], dict(stage["api"]["body"])
        if name == "import":
            reply = http_upload(self.url + path, choice["book"])
            print(f"{reply['filename']} is the book" + (f"; the project before it is saved as {reply['backup']}." if reply["backup"] else "."))
        elif name == "voice" or (name == "design" and choice["narration"] == "single"):
            self._narrator_voice(name, choice, state)
        else:
            if name == "script":
                body["source_id"] = self.get("/api/config")["source_id"]
            elif name == "render":
                # The list first: it divides a new script into lines.
                version = self._revision("/api/chunks", "X-Chunks-Version")
                uids = self.get("/api/project/status")["stages"]["to_render"]
                if not uids:
                    return True
                body.update(uids=uids, chunks_version=version,
                            voice_revision=self._revision("/api/voices", "X-Voices-Revision"))
            job_id = self.submit(name, path, body)
            if job_id is None:
                return False
            job = self.follow(job_id)
            self._ended(name, job)
            if job is None:
                raise Stopped("Run this cell again.")
            return True
        self._write_record(done=[*self.record["done"], name])
        if name == "design":
            raise Stopped(f"the narrator's voice is designed. Listen to it in 3. Voices ({state['narrator'] or stage_plan.NARRATOR}). "
                          "If it is right, run this cell again: it goes on with this voice. If not, change DESCRIPTION or SAMPLE, "
                          "set RESUME = False and run it again, or choose another voice in 3. Voices.")
        return True

    def _narrator_voice(self, name, choice, state):
        """Give the narrator the voice of the choice."""
        narrator = state["narrator"] or stage_plan.NARRATOR
        if choice["voice_source"] == "preset":
            voice = {"type": "custom", "voice": choice["preset_voice"]}
        elif choice["voice_source"] == "manual_clone":
            try:
                clip = http_upload(self.url + "/api/clone_voices/upload", choice["clip"])["filename"]
            except Refused as e:
                raise Stopped(f"The clip cannot be used: {e}") from None
            voice = {"type": "clone", "ref_audio": f"clone_voices/{clip}", "ref_text": choice["transcript"]}
        else:
            sample = {"description": choice["description"], "sample_text": choice["sample"], "language": choice["language"]}
            preview = self.post("/api/voice_design/preview", sample, timeout=1800)
            if preview.get("warning"):
                raise Stopped(preview["warning"])
            saved = self.post("/api/voice_design/save", {
                **sample, "name": f"{narrator} {time.strftime('%Y-%m-%d %H-%M-%S')}", "preview_file": preview["audio_url"].rsplit("/", 1)[-1]})
            clip = next(entry["filename"] for entry in self.get("/api/voice_design/list") if entry["id"] == saved["voice_id"])
            voice = {"type": "clone", "ref_audio": f"designed_voices/{clip}", "ref_text": choice["sample"],
                     "description": choice["description"]}
        self.post("/api/save_voice_config", {"revision": self._revision("/api/voices", "X-Voices-Revision"),
                                             "voices": {narrator: voice}})
        print(f"{narrator} has its voice.")


def text_check_text(check):
    """The unresolved part of a reply of GET /api/text_check."""
    found = [d for d in check["discrepancies"] if not d["approved"]]
    text = [f"Text check: {check['unresolved']} unresolved difference(s) between the book and the lines"]
    text += [f"  {d['kind']} | {' '.join(d['context'].split())}" for d in found[:_SHOWN]]
    if len(found) > _SHOWN:
        text.append(f"  and {len(found) - _SHOWN} more")
    if check["fallback_lines"]:
        text.append(f"  {check['fallback_lines']} line(s) lost their speakers in a failed script chunk")
    return "\n".join(text)
