"""Where the app and its stage scripts read and write.

The data root holds every runtime file (state, script, chunks, voices, audio,
uploads, logs). The prompt files and icon.png are shipped files and stay in
REPO_DIR.
"""
import os

APP_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(APP_DIR)
DATA_DIR_ENV = "ALEXANDRIA_DATA_DIR"
CONFIG_PATH_ENV = "ALEXANDRIA_CONFIG_PATH"
# CLAUDE CODE: A data root with this file is a test root: test_api.py runs only against a server on one.
TEST_MARKER = ".alexandria-test-data"


def data_dir() -> str:
    """The data root: $ALEXANDRIA_DATA_DIR, else the repository."""
    value = os.environ.get(DATA_DIR_ENV)
    if not value:
        return REPO_DIR
    path = os.path.abspath(value)
    if not os.path.isdir(path):
        raise RuntimeError(f"{DATA_DIR_ENV} is not a folder: {path}")
    return path


def data_path(*parts: str) -> str:
    return os.path.join(data_dir(), *parts)


def config_path() -> str:
    """$ALEXANDRIA_CONFIG_PATH, else app/config.json."""
    value = os.environ.get(CONFIG_PATH_ENV)
    return os.path.abspath(value) if value else os.path.join(APP_DIR, "config.json")


def child_env() -> dict[str, str]:
    """The environment for a child script: the same data root and config, whatever its cwd."""
    return {**os.environ, DATA_DIR_ENV: data_dir(), CONFIG_PATH_ENV: config_path(),
            "PYTHONIOENCODING": "utf-8"}
