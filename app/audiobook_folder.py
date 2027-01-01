"""The audiobook folder, where a copy of each finished export goes (exports.py has the files of the project): where it
is, the names of the copies, putting them there, and opening the folder. The user may write into the copies and keep
files of their own there, so a file is replaced only while it is the copy that the app put there."""
import contextlib
import itertools
import os
import re
import shutil
import subprocess
import sys
import uuid

import exports
import utils

DEFAULT_FOLDER = "audiobooks"       # in the data root, while files.audiobook_folder is empty
TITLE_CHARS = 120
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ENDINGS = {"mp3": ("", "mp3"), "m4b": ("", "m4b"), "audacity": (" (Audacity)", "zip")}


def folder(config: dict, root: str) -> str:
    return config["files"]["audiobook_folder"] or os.path.join(root, DEFAULT_FOLDER)


def file_name(title: str, kind: str, role: str) -> str:
    """The name of the copy of the `role` export of a kind (exports.KINDS) of a book with this title."""
    name = " ".join(_FORBIDDEN.sub(" ", title).split())[:TITLE_CHARS].rstrip(". ")
    if name.split(".")[0].rstrip().upper() in exports.RESERVED_NAMES:
        name = f"_{name}"
    addition, ext = _ENDINGS[kind]
    preview = " (preview)" if role == "preview" else ""
    return f"{name or 'Audiobook'}{addition}{preview}.{ext}"


def put(source: str, into: str, name: str, old: dict | None) -> str:
    """Copy the file `source` into the folder `into` under `name` and return the full path of the copy. The folder is
    made when its parent exists. The copy of before is replaced only while `old`, the entry of the export that this one
    takes the place of, names it ("saved_as") and it has the size of that copy ("copy_size"); a name that another file
    has gets " (2)" and so on. Raises OSError."""
    into = os.path.abspath(into)
    if not os.path.isdir(into):
        os.mkdir(into)
    target = _place(into, name, old or {})
    temp = os.path.join(into, f".knyholos-{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(source, temp)
        utils.replace_with_retries(temp, target, max_retries=5)
    finally:
        with contextlib.suppress(OSError):
            os.remove(temp)
    return target


def _place(into, name, old):
    stem, ext = os.path.splitext(name)
    saved = old.get("saved_as")
    if (saved and os.path.normcase(os.path.dirname(saved)) == os.path.normcase(into)
            and re.fullmatch(rf"{re.escape(stem)}( \(\d+\))?{re.escape(ext)}", os.path.basename(saved))):
        with contextlib.suppress(OSError):
            if os.path.getsize(saved) == old.get("copy_size"):
                return saved
    for n in itertools.count(1):
        path = os.path.join(into, name if n == 1 else f"{stem} ({n}){ext}")
        if not os.path.lexists(path):
            return path


def can_open(host: str | None) -> bool:
    """Whether the sender of a request from `host` can be shown a folder: it is this PC, and its system can do it."""
    return host in ("127.0.0.1", "::1") and (
        hasattr(os, "startfile") or sys.platform == "darwin" or shutil.which("xdg-open") is not None)


def open_folder(path: str) -> None:
    if hasattr(os, "startfile"):
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
