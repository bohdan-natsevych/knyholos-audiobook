"""notebook_run.py without the notebook and the app: what its run_stage steps count as done, and its command line."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "app")]

import notebook_run  # noqa: E402
import stage_runner  # noqa: E402


def job(state, **outputs):
    return {"state": state, "error": "it broke" if state == "failed" else None, "outputs": outputs}


class StageStepTests(unittest.TestCase):
    """run_stage as the driver leaves it, on a Runner whose app is made up and whose stages and ends are its own."""

    def run_stage(self, name, ends=(), submitted="j1", earlier=None, to_render=("u1",)):
        """(what run_stage returns, whether the driver notes a stop, what was printed). `ends`: what follow gives or raises."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ends = list(ends)

        class Runner(stage_runner.Runner):
            def _take_part(self, choice):
                self.record = dict(stage_runner._EMPTY_RECORD)
                if earlier:     # the job of the record, taken up as take_up does
                    self._ended("script", earlier)

            def state(self, choice, book_sha256=None):
                return {"voice": None, "narrator": None}

            def make_ready(self, stage):
                pass

            def _require_details(self, choice, stages):
                pass

            def _require_ready(self, features, installed_only=False):
                pass

            def get(self, path, timeout=60):
                return {"source_id": "s", "stages": {"to_render": list(to_render)}}

            def _revision(self, path, header):
                return "1"

            def submit(self, stage, path, body):
                if isinstance(submitted, Exception):
                    raise submitted
                return submitted

            def follow(self, job_id):
                end = ends.pop(0)
                if isinstance(end, Exception):
                    raise end
                return end

        namespace = {"stage_runner": types.SimpleNamespace(Runner=Runner, Stopped=stage_runner.Stopped,
                                                           job_end=stage_runner.job_end)}
        stopped = []
        notebook_run.guard(namespace, stopped)
        stage = {"name": name, "features": [], "api": {"path": "/api/x", "body": {}}}
        runner = Runner("http://nowhere", Path(folder.name) / "run.json")
        output = io.StringIO()
        with mock.patch.object(stage_runner.stage_plan, "one_stage", return_value=stage), \
                mock.patch.object(stage_runner, "http_upload", return_value={"filename": "b.txt", "backup": None}), \
                contextlib.redirect_stdout(output):
            returned = runner.run_stage({"narration": "multi", "book": "b.txt"}, name)
        return returned, bool(stopped), output.getvalue()

    def assert_done(self, result):
        self.assertEqual((True, False), result[:2], result[2])

    def assert_not_done(self, result, said):
        self.assertEqual((False, True), result[:2], result[2])
        self.assertEqual(1, result[2].count("STOPPED:"), result[2])
        self.assertIn(said, result[2].split("STOPPED:")[1].strip())

    def test_a_job_that_succeeded(self):
        self.assert_done(self.run_stage("script", [job("succeeded", script_written=True)]))

    def test_a_script_written_by_a_job_that_failed(self):
        self.assert_not_done(self.run_stage("script", [job("failed", script_written=True)]),
                             "The script stage did not go through: The task failed: it broke.")

    def test_a_render_that_failed_with_lines_done(self):
        end = job("failed", requested=2, done=1, failed=1, uncertain=0, cancelled=0, skipped=0, invalidated=0)
        self.assert_not_done(self.run_stage("render", [end]), "The render stage did not go through: The task failed")

    def test_a_job_that_failed_with_nothing(self):
        self.assert_not_done(self.run_stage("compile", [job("failed")]), "The compile stage failed: it broke")

    def test_a_job_that_was_cancelled(self):
        self.assert_not_done(self.run_stage("review", [job("cancelled")]), "cancelled")

    def test_a_request_that_another_job_was_in_the_way_of(self):
        self.assert_not_done(self.run_stage("script", submitted=None),
                             "The script stage did not go through: another task was in its way")

    def test_a_request_that_was_refused(self):
        refused = stage_runner.Refused("No script to review.", 400, {})
        self.assert_not_done(self.run_stage("review", submitted=refused), "No script to review.")

    def test_a_job_that_was_left(self):
        left = stage_runner.Stopped("The task has written nothing for 30 minutes.")
        self.assert_not_done(self.run_stage("design", [left]), "written nothing")

    def test_a_job_that_the_app_forgot(self):
        self.assert_not_done(self.run_stage("script", [None]), "Run this cell again.")

    def test_an_upload_has_no_job(self):
        self.assert_done(self.run_stage("import"))

    def test_nothing_to_render_has_no_job(self):
        self.assert_done(self.run_stage("render", to_render=()))

    def test_the_end_of_an_earlier_job_is_not_the_stage_s(self):
        self.assert_done(self.run_stage("import", earlier=job("failed", script_written=True)))


class CommandLineTests(unittest.TestCase):
    """The driver as a process, on a WORK whose notebook has a choice cell only."""

    def drive(self, *args, choice=None, cell='BOOK = "a"\nLANGUAGE = "Russian"\nCHOICE = {"book": BOOK}\n'):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        work = Path(folder.name)
        (work / "alexandria").mkdir()
        cells = [{"cell_type": "markdown", "source": ["## Step 3. Choose"]}, {"cell_type": "code", "source": [cell]}]
        (work / "alexandria" / notebook_run.NOTEBOOK).write_text(json.dumps({"cells": cells}), encoding="utf-8")
        (work / "choice.json").write_text(json.dumps(choice or {}), encoding="utf-8")
        args = [{"WORK": str(work), "CHOICE": str(work / "choice.json")}.get(arg, arg) for arg in args]
        env = {**os.environ, "ALEXANDRIA_DATA_DIR": str(work), "ALEXANDRIA_CONFIG_PATH": str(work / "c.json")}
        done = subprocess.run([sys.executable, "-B", str(HERE / "notebook_run.py"), *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=env)
        return done.returncode, done.stdout + done.stderr

    def test_the_choice_replaces_the_values_of_the_cell(self):
        code, output = self.drive("run", "WORK", "CHOICE", "Step 3", "py:assert CHOICE == {'book': 'b'}",
                                  choice={"BOOK": "b", "NARRATOR_NAME": "N", "SUPPLIED_SPEAKER": "S",
                                          "SUPPLIED_VOICE": "v"})
        self.assertEqual(0, code, output)

    def test_a_mistyped_key(self):
        code, output = self.drive("run", "WORK", "CHOICE", "Step 3", choice={"LANGUGE": "English"})
        self.assertEqual(1, code, output)
        self.assertIn("LANGUGE", output)

    def test_a_notebook_without_the_choice_cell(self):
        code, output = self.drive("run", "WORK", "CHOICE", "Step 3", choice={"BOOK": "b"}, cell='BOOK = "a"\n')
        self.assertEqual(1, code, output)
        self.assertIn("CHOICE = {", output)

    def test_the_caller_s_data_root_and_config_stay_outside(self):
        code, output = self.drive("run", "WORK", "CHOICE", "py:import os; assert not "
                                  "{'ALEXANDRIA_DATA_DIR', 'ALEXANDRIA_CONFIG_PATH'} & set(os.environ)")
        self.assertEqual(0, code, output)

    def test_a_wrong_command_line_is_not_a_stopped_run(self):
        for args in ((), ("run", "WORK"), ("walk",)):
            with self.subTest(args=args):
                code, output = self.drive(*args)
                self.assertEqual(1, code, output)
                self.assertIn("usage:", output)


if __name__ == "__main__":
    unittest.main()
