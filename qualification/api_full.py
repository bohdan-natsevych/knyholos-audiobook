"""app/test_api.py --full against the real models, one model server at a time: the LLM, Drama 3 and voice design do not fit on
the GPU together. Before each test that needs a model, the notebook's functions (notebook_run.py) stop the others and start
its server. test_api.py is not changed: it waits for each job and judges it by its state.

  <app's python> -B qualification/api_full.py WORK --kernel PYTHON

WORK is made by notebook_run.py prepare; PYTHON is that of the notebook's kernel. The settings of the tests are those of the
notebook for a Russian book and Drama 3. The results go to WORK/api_full.json, and the log of the test server to WORK/api_full_server.log.
Exit code: 0 when every test passed and none that needs a model was skipped."""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from harness import notebook

import test_api

# {test that needs a model: its server}. test_export_audacity exports the lines that the test before it rendered.
SERVER_OF = {"voice_design_preview": "design", "voice_design_save_and_delete": "design", "generate_script": "llm", "review_script": "llm",
             "generate_chunk": "drama3", "generate_batch": "drama3", "generate_batch_fast": "drama3", "export_audacity": None}
# start_designer asks the notebook's own app for its settings; the tests have an app of their own.
START = {"design": "py:stop_llm(); stop_tts(); start_app(); start_designer(); stop_process('app')",
         "llm": "py:stop_tts(); stop_designer(); start_llm()", "drama3": "py:stop_llm(); stop_designer(); start_tts()"}
# What the test server needs to know of this PC.
SETUP = """py:(ROOT.parent / 'api_full_setup.json').write_text(json.dumps({
    'config': notebook_settings({**CHOICE, 'clone_engine': 'drama3'}), 'HF_HOME': str(HF_HOME), 'ffmpeg': str(find_ffmpeg_dir())}), encoding='utf-8')"""


def judged(run_test, need, report):
    """run_test of test_api.py that has the server of a test started and notes how the test ended."""
    def run(name, func, requires_full=False):
        if not requires_full:
            return run_test(name, func)
        if name not in SERVER_OF:
            raise SystemExit(f"{name} is a new test of --full: say in SERVER_OF which server it needs")
        if SERVER_OF[name]:
            need(SERVER_OF[name])
        before, began = dict(test_api.results), time.time()
        run_test(name, func, True)
        ended = next(result for result, count in test_api.results.items() if count > before[result])
        report[name] = {"result": ended, "server": SERVER_OF[name], "seconds": round(time.time() - began)}
        print(f"           {ended} after {report[name]['seconds']} s", flush=True)
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work", type=Path)
    parser.add_argument("--kernel", required=True)
    args = parser.parse_args()
    work, running, report = args.work.resolve(), [], {}
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    def steps(*steps):
        if code := notebook(args.kernel, work, *steps):
            raise SystemExit(f"the notebook ended with {code}: {steps}")

    def need(server):
        if running != [server]:
            steps(START[server])
            running[:] = [server]

    steps(SETUP)
    setup = json.loads((work / "api_full_setup.json").read_text(encoding="utf-8"))
    os.environ.update(HF_HOME=setup["HF_HOME"], HF_HUB_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1",
                      PATH=os.pathsep.join([setup["ffmpeg"], os.environ["PATH"]]))
    config = work / "api_full_config.json"
    config.write_text(json.dumps(setup["config"]), encoding="utf-8")

    remove = test_api.remove_data_root

    def keep_log(data_dir):
        shutil.copyfile(Path(data_dir) / "server.log", work / "api_full_server.log")
        remove(data_dir)
    test_api.run_test, test_api.remove_data_root = judged(test_api.run_test, need, report), keep_log
    sys.argv = ["test_api.py", "--full", "--config", str(config)]
    code = None
    try:
        test_api.main()
    except SystemExit as e:
        code = e.code
    finally:
        not_passed = [name for name in SERVER_OF if report.get(name, {}).get("result") != "passed"]
        (work / "api_full.json").write_text(json.dumps({"exit code": code, "results": test_api.results, "full": report, "failures": test_api.failures},
                                                       ensure_ascii=False, indent=1), encoding="utf-8")
        steps("py:stop_everything()")
    print("The tests that need a model and did not pass: " + (", ".join(not_passed) or "none"))
    sys.exit(code or bool(not_passed))


if __name__ == "__main__":
    main()
