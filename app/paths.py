"""Where the app and its stage scripts read and write.

The data root holds every runtime file (state, script, chunks, voices, audio,
uploads, logs). The prompt files and icon.png are shipped files and stay in
REPO_DIR.
"""
import os

APP_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(APP_DIR)
DATA_DIR_ENV = "KNYHOLOS_DATA_DIR"
CONFIG_PATH_ENV = "KNYHOLOS_CONFIG_PATH"
# CLAUDE CODE: A data root with this file is a test root: test_api.py runs only against a server on one.
TEST_MARKER = ".knyholos-test-data"
MODELS_DIR_ENV = "KNYHOLOS_MODELS_DIR"
RUN_DIR_ENV = "KNYHOLOS_RUN_DIR"


def data_dir() -> str:
    """The data root: $KNYHOLOS_DATA_DIR, else the repository."""
    value = os.environ.get(DATA_DIR_ENV)
    if not value:
        return REPO_DIR
    path = os.path.abspath(value)
    if not os.path.isdir(path):
        raise RuntimeError(f"{DATA_DIR_ENV} is not a folder: {path}")
    return path


def models_dir() -> str:
    """Where the programs and model files of the model servers are: $KNYHOLOS_MODELS_DIR, else
    knyholos_local_models next to the repository. It need not exist."""
    return os.path.abspath(os.environ.get(MODELS_DIR_ENV) or os.path.join(os.path.dirname(REPO_DIR), "knyholos_local_models"))


def run_dir() -> str:
    """Where the model servers that this PC runs have their records and logs: $KNYHOLOS_RUN_DIR, else .local_run of
    the repository."""
    return os.path.abspath(os.environ.get(RUN_DIR_ENV) or os.path.join(REPO_DIR, ".local_run"))


def data_path(*parts: str) -> str:
    return os.path.join(data_dir(), *parts)


def config_path() -> str:
    """$KNYHOLOS_CONFIG_PATH, else app/config.json."""
    value = os.environ.get(CONFIG_PATH_ENV)
    return os.path.abspath(value) if value else os.path.join(APP_DIR, "config.json")


def child_env() -> dict[str, str]:
    """The environment for a child script: the same data root and config, whatever its cwd."""
    return {**os.environ, DATA_DIR_ENV: data_dir(), CONFIG_PATH_ENV: config_path(),
            "PYTHONIOENCODING": "utf-8"}
