"""Points the data root and config at a new temp folder, removed at exit.

Unit test modules import this before any app module, since app modules resolve
their data paths at import."""
import atexit
import os
import shutil
import tempfile

import paths

DATA_DIR = tempfile.mkdtemp(prefix="knyholos-unit-")
os.environ[paths.DATA_DIR_ENV] = DATA_DIR
os.environ[paths.CONFIG_PATH_ENV] = os.path.join(DATA_DIR, "config.json")
# CLAUDE CODE: No test may see the models of this PC or the records of its model servers.
os.environ[paths.MODELS_DIR_ENV] = os.path.join(DATA_DIR, "no-models")
os.environ[paths.RUN_DIR_ENV] = os.path.join(DATA_DIR, "run")
atexit.register(shutil.rmtree, DATA_DIR, ignore_errors=True)
