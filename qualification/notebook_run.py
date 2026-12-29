"""Runs the cells of the local notebook without VS Code, on a copy of the committed tree. Start it with the Python of the
notebook's kernel.

  notebook_run.py prepare WORK [--models DIR] [--venv DIR]
      A fresh copy of HEAD in WORK/alexandria, whose Step 1 uses this models folder and app venv.
  notebook_run.py run WORK CHOICE.json STEP...
      The steps, in one namespace, as a fresh kernel runs them. CHOICE.json {name: value} replaces the values of the choice
      cell of Step 3 (BOOK and CLIP relative to WORK/alexandria). A STEP is "Step 5" (the code cells of that step), code
      after "py:", or a .py file, which gets its own __file__. Step 1 and Step 3 are needed before Step 4 and Step 5.
      A name of CHOICE.json is one that the choice cell assigns, or NARRATOR_NAME or SUPPLIED_* of the step files.
      A runner().run_stage(...) step goes through only when the job of its stage ended "succeeded", or it needed none.
  notebook_run.py stop WORK
      Stops the servers that the runs in WORK started (the notebook's stop_everything).

Exit code: 0 every step went through (a run cell said that it is done), 2 a run stopped and said why, 1 a step failed or
the command line is wrong. Output also goes to WORK/logs/. The webbrowser stays closed, and nothing is downloaded.
The notebook writes into WORK; a step file may write elsewhere (steps/make_voices.py writes into the folder beside it)."""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import traceback
import webbrowser
from pathlib import Path

NOTEBOOK = "alexandria_local_steps_run.ipynb"
DONE, FAILED, STOPPED = 0, 1, 2
# The names of a choice file that the step files read and the choice cell does not assign.
STEP_NAMES = {"NARRATOR_NAME", "SUPPLIED_SPEAKER", "SUPPLIED_VOICE"}


def prepare(work, models, venv):
    copy = work / "alexandria"
    if copy.exists():
        raise SystemExit(f"{copy} exists already: give another WORK, or stop its runs and delete it.")
    repo = Path(__file__).resolve().parent.parent
    archive = subprocess.run(["git", "-C", str(repo), "archive", "HEAD"], capture_output=True, check=True).stdout
    copy.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(copy, filter="data")
    notebook = copy / NOTEBOOK
    content = json.loads(notebook.read_text(encoding="utf-8"))
    cell = step_cells(content, "Step 1")[0]
    source = "".join(cell["source"])
    for old, folder, new in (('MODELS_DIR = ""  ', models, "MODELS_DIR = {!r}  "),
                             ('VENV_DIR = APP_DIR / "env"', venv, "VENV_DIR = Path({!r})")):
        if folder:
            assert source.count(old) == 1, f"the notebook has no single {old!r}"
            source = source.replace(old, new.format(str(folder.resolve())))
    cell["source"] = source.splitlines(keepends=True)
    notebook.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Prepared {copy}")


def step_cells(notebook, step):
    """The code cells under the heading "## <step>." of the notebook."""
    cells, inside = [], False
    for cell in notebook["cells"]:
        if cell["cell_type"] == "markdown":
            inside = re.search(rf"^## {re.escape(step)}\.", "".join(cell["source"]), re.MULTILINE) is not None
        elif inside and cell["cell_type"] == "code":
            cells.append(cell)
    if not cells:
        raise SystemExit(f"the notebook has no {step!r} with code")
    return cells


def check_choice(notebook, choice):
    """Stop when the choice cannot be put into the choice cell, or has a name that nothing reads."""
    cell = next((source for source in ("".join(cell["source"]) for cell in step_cells(notebook, "Step 3"))
                 if "CHOICE = {" in source), None)
    if cell is None:
        raise SystemExit('the notebook has no "CHOICE = {" under "Step 3", where the values of a choice file go')
    unknown = set(choice) - set(re.findall(r"^(\w+) *=", cell, re.MULTILINE)) - STEP_NAMES
    if unknown:
        raise SystemExit(f"the choice file has names that the choice cell does not assign: {', '.join(sorted(unknown))}")


def sources(notebook, step, choice, caller):
    """[(name, source, file or None)] of a STEP."""
    if step.startswith("py:"):
        return [(step, step[3:], None)]
    if step.endswith(".py"):
        path = (caller / step).resolve()
        return [(path.name, path.read_text(encoding="utf-8"), str(path))]
    found = []
    for cell in step_cells(notebook, step):
        source = "".join(cell["source"])
        if choice and "CHOICE = {" in source:
            at = source.index("CHOICE = {")
            source = source[:at] + "".join(f"{name} = {value!r}\n" for name, value in choice.items()) + source[at:]
        found.append((step, source, None))
    return found


class Tee:
    """What is printed, also to the log."""

    def __init__(self, stream, log):
        self.stream, self.log = stream, log

    def write(self, text):
        self.stream.write(text)
        self.log.write(text)
        self.flush()
        return len(text)

    def flush(self):
        self.stream.flush()
        self.log.flush()


def judge_stage_steps(stage_runner):
    """Make Runner.run_stage stop, as for every other stop, when its stage was not done: the runner itself goes on after
    another job that was in the way and after a job that failed with something made."""
    runner = stage_runner.Runner
    run_stage, do, ended = runner._run_stage, runner._do, runner._ended

    def noted_end(self, stage, job):
        self.stage_job = job
        return ended(self, stage, job)

    def noted_do(self, stage, choice, state):
        self.stage_job = None       # an upload and a saved voice have no job
        went_through = do(self, stage, choice, state)
        job = self.stage_job
        if not went_through:
            self.missed = "another task was in its way, so its job was not started. Run the step again."
        elif job and job["state"] != "succeeded":
            self.missed = stage_runner.job_end(job)
        return went_through

    def judged_run_stage(self, choice, name):
        self.missed = None
        run_stage(self, choice, name)
        if self.missed:
            raise stage_runner.Stopped(f"The {name} stage did not go through: {self.missed}")

    runner._run_stage, runner._do, runner._ended = judged_run_stage, noted_do, noted_end


def guard(namespace, stopped):
    """After a cell: note a run that stops (Step 1 loads stage_runner anew), and download nothing."""
    if "download" in namespace:
        def download(url, dest, attempts=5):
            raise RuntimeError(f"{dest} is missing, and a qualification run downloads nothing")
        namespace["download"] = download
    runner = getattr(namespace.get("stage_runner"), "Runner", None)
    if runner and not getattr(runner._until_stopped, "noted", False):
        original = runner._until_stopped

        def until_stopped(self, work, *args):
            went_through = original(self, work, *args)
            if not went_through:
                stopped.append(True)
            return went_through
        until_stopped.noted = True
        runner._until_stopped = until_stopped
        judge_stage_steps(namespace["stage_runner"])


def run(work, choice_file, steps, log_name):
    caller = Path.cwd()
    choice = json.loads(Path(choice_file).read_text(encoding="utf-8")) if choice_file else {}
    copy = work.resolve() / "alexandria"
    notebook = json.loads((copy / NOTEBOOK).read_text(encoding="utf-8"))
    if choice:
        check_choice(notebook, choice)
    plan = [part for step in steps for part in sources(notebook, step, choice, caller)]

    logs = work.resolve() / "logs"
    logs.mkdir(exist_ok=True)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    log = open(logs / f"{time.strftime('%Y%m%d-%H%M%S')}-{log_name}.log", "a", encoding="utf-8")
    sys.stdout, sys.stderr = Tee(sys.stdout, log), Tee(sys.stderr, log)

    os.chdir(copy)
    # The app and its stages take the environment of this process: no downloads of models, no .pyc beside the venv.
    os.environ.update(HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
    sys.dont_write_bytecode = True
    for name in ("ALEXANDRIA_DATA_DIR", "ALEXANDRIA_CONFIG_PATH"):     # the app of a run writes into WORK only
        os.environ.pop(name, None)
    webbrowser.open = lambda *args, **kwargs: print("(no browser)", *args)
    namespace, stopped = {"__name__": "__main__"}, []
    for name, source, file in plan:
        began = time.time()
        print(f"\n######## {name[:80]} | {time.strftime('%H:%M:%S')}")
        namespace.pop("__file__", None)
        if file:
            namespace["__file__"] = file
        code = DONE
        try:
            exec(compile(source, file or name[:40], "exec"), namespace)
            guard(namespace, stopped)
        except BaseException:
            traceback.print_exc(file=sys.stdout)
            code = FAILED
        if code == DONE and stopped:
            code = STOPPED
        print(f"######## {name[:80]} ended {time.strftime('%H:%M:%S')} after {time.time() - began:.0f} s, exit code {code}")
        if code != DONE:
            return code
    return DONE


class Parser(argparse.ArgumentParser):
    """A wrong command line ends as a failed step does: argparse's 2 means a stopped run here."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(FAILED, f"{self.prog}: error: {message}\n")


def main():
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("prepare")
    one.add_argument("work", type=Path)
    one.add_argument("--models", type=Path)
    one.add_argument("--venv", type=Path)
    one = commands.add_parser("run")
    one.add_argument("work", type=Path)
    one.add_argument("choice")
    one.add_argument("steps", nargs="+")
    one = commands.add_parser("stop")
    one.add_argument("work", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.work, args.models, args.venv)
        return DONE
    if args.command == "stop":
        return run(args.work, None, ["Step 1", "py:stop_everything()"], "stop")
    return run(args.work, args.choice, args.steps, Path(args.choice).stem)


if __name__ == "__main__":
    sys.exit(main())
