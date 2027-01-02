"""CLAUDE CODE: The merged files of the book: exports/ in the data root with their list, exports.json.

A final holds the whole verified book, a preview what of it has a usable clip; each kind has one of both at most. An export
is a new file under a new name and is never written into, so neither a player that holds the old file nor a run that
stops half way can damage one. The list is written after the file is in its place, and what it names no more is deleted
after that. The user can keep files of their own in the folder: only made_as says which ones are the app's."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import unicodedata
import uuid
from datetime import datetime

import utils

EXPORTS_DIR = "exports"
LIST_FILE = f"{EXPORTS_DIR}/exports.json"
# CLAUDE CODE: {kind: the extension of its files}.
KINDS = {"mp3": "mp3", "m4b": "m4b", "audacity": "zip"}
ROLES = ("final", "preview")
TEMP = "temp"
_TEMP_NAME = r"\.tmp-[0-9a-f]{32}"
_FILES = {kind: re.compile(rf"{EXPORTS_DIR}/{kind}/[0-9a-f]{{32}}-[0-9a-f]{{8}}\.{ext}({_TEMP_NAME})?")
          for kind, ext in KINDS.items()}
_ENTRY_FIELDS = {"path": str, "timeline": str, "complete": bool, "created_at": str, "duration_s": (int, float),
                 "format": str, "size": int}
# Where the copy of an export in the audiobook folder is and how large it is; with "folder_problem", why there is none,
# these two are of the last copy of an export before it, if there is one (note_copy).
_COPY_FIELDS = {"saved_as": str, "copy_size": int, "folder_problem": str}
# CLAUDE CODE: How many of the book's lines with words the file holds, and how many there are; not in older lists.
_COUNT_FIELDS = {"lines": int, "total": int}


def made_as(rel: str) -> str | None:
    """What the app made under this path of the data root, by the exact form of the names that it gives: the kind of a
    finished export, TEMP for a file or folder that only a killed run leaves, None for anything else. Whatever deletes
    in exports/ must ask it."""
    for kind, form in _FILES.items():
        if name := form.fullmatch(rel):
            return TEMP if name[1] else kind
    return TEMP if re.fullmatch(f"{EXPORTS_DIR}/{_TEMP_NAME}", rel) else None


def finished_files(data_dir: str) -> list[str]:
    """The finished exports in the data root, also those that the list does not name."""
    folders = {kind: os.path.join(data_dir, EXPORTS_DIR, kind) for kind in KINDS}
    return [rel for kind, folder in folders.items() for name in (os.listdir(folder) if os.path.isdir(folder) else [])
            if made_as(rel := f"{EXPORTS_DIR}/{kind}/{name}") == kind]


def timeline_digest(chunks: list[dict], pauses: list[int]) -> str:
    """Which audio, of whom, in which order: a digest of each row's uid, take, render signature and speaker (the name
    of its track), and of the pauses in ms between the rows, one less than there are rows."""
    rows = [[c["uid"], c.get("clip_version"), c.get("render_sig"), c["speaker"]] for c in chunks]
    return hashlib.sha256(json.dumps([rows, list(pauses)]).encode("ascii")).hexdigest()[:32]


RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"{port}{n}" for port in ("COM", "LPT") for n in "123456789¹²³")}


def track_names(speakers) -> dict[str, str]:
    """{speaker: name of its track, without the extension}: names that every file system keeps and tells apart, also
    one that ignores case. Of speakers that would get the same name the second gets _2 and so on."""
    def key(name):
        return name.upper().casefold()
    names, first = {}, {}
    for speaker in speakers:
        # CLAUDE CODE: 60 characters: at most 240 bytes in UTF-8 (Linux keeps 255), with room for the folder (Windows).
        name = re.sub(r"[^\w-]+", "_", unicodedata.normalize("NFC", speaker)).strip("_")[:60].strip("_") or "speaker"
        name = f"_{name}" if name.upper() in RESERVED_NAMES else name
        base = first.setdefault(key(name), name)
        taken, n = {key(other) for other in names.values()}, 2
        while key(name) in taken:
            name, n = f"{base}_{n}", n + 1
        names[speaker] = name
    return names


def listed_files(listed) -> list[str]:
    """The files that the content of exports.json names."""
    return [entry["path"] for role in ROLES for entry in listed.get(role, {}).values()]


def usable(listed) -> bool:
    """Whether `listed`, an object, can be the content of exports.json."""
    def is_entry(kind, entry):
        return (kind in KINDS and isinstance(entry, dict)
                and all(isinstance(entry.get(key), what) for key, what in _ENTRY_FIELDS.items())
                and all(isinstance(entry[key], what) for key, what in {**_COPY_FIELDS, **_COUNT_FIELDS}.items()
                        if key in entry)
                and made_as(entry["path"]) == kind)
    return set(listed) <= set(ROLES) and all(
        isinstance(entries, dict) and all(is_entry(*item) for item in entries.items()) for entries in listed.values())


class Exports:
    """The exports of the project in a data root. One object for all jobs: MP3, M4B and Audacity exports may end at
    the same time, and `lock` keeps one from replacing the list, or deleting the new file, of another."""

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.folder = os.path.join(data_dir, EXPORTS_DIR)
        self.list_path = self._path(LIST_FILE)
        self.lock = threading.RLock()

    def _path(self, rel):
        return os.path.join(self.data_dir, *rel.split("/"))

    def path(self, entry: dict) -> str:
        return self._path(entry["path"])

    def read(self) -> dict:
        """{"final": {kind: entry}, "preview": {kind: entry}}; an entry is {"path", "timeline" (timeline_digest),
        "complete": it holds every line with text, "created_at", "duration_s", "format", "size", "lines", "total"}. Raises
        ProjectFileError for a damaged list."""
        listed = utils.read_json_object(self.list_path)
        if not usable(listed):
            raise utils.ProjectFileError(self.list_path, "not a list of exports")
        return {role: listed.get(role, {}) for role in ROLES}

    def is_there(self, entry: dict) -> bool:
        """Whether the file of an entry is still the one that was exported."""
        try:
            return os.path.getsize(self.path(entry)) == entry["size"]
        except OSError:
            return False

    @contextlib.contextmanager
    def temp_folder(self):
        """A folder for a file that is being made; a run that is killed leaves it for remove_leftovers."""
        folder = os.path.join(self.folder, f".tmp-{uuid.uuid4().hex}")
        os.makedirs(folder)
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def publish(self, made: str, role: str, kind: str, timeline: str, complete: bool, duration_s: float,
                current, lines: int | None = None, total: int | None = None) -> tuple[dict | None, str | None]:
        """Make the finished and checked file `made` the `role` of its kind. current() is the timeline of the lines
        as they are now, asked for at the last moment. The file of lines that have changed since takes the place of an
        older one too, but never of one that is current. Returns (its entry, None when it is not kept; that timeline)."""
        with self.lock:
            now = current()
            listed = self.read()
            old = listed[role].get(kind)
            if timeline != now and old and old["timeline"] == now and self.is_there(old):
                return None, now
            if not os.path.exists(self.list_path):
                self._give_away()
            rel = f"{EXPORTS_DIR}/{kind}/{timeline}-{uuid.uuid4().hex[:8]}.{KINDS[kind]}"
            entry = {"path": rel, "timeline": timeline, "complete": complete,
                     "created_at": datetime.now().isoformat(timespec="seconds"), "duration_s": round(duration_s, 3),
                     "format": KINDS[kind], "size": os.path.getsize(made)}
            if lines is not None:
                entry.update(lines=lines, total=total)
            target = self.path(entry)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            utils.replace_with_retries(made, target, max_retries=5)
            listed[role] = {**listed[role], kind: entry}
            try:
                utils.atomic_json_write(listed, self.list_path)
            except BaseException:
                _remove_unless_in_use(target)
                raise
            self._remove_unlisted(listed)
            return entry, now

    def note_copy(self, role: str, kind: str, path: str, saved_as: str | None, size: int | None, problem: str | None):
        """Write into the entry of `role` and `kind`, while it is still the export at `path`, where its copy in the
        audiobook folder is and how large it is ("saved_as", "copy_size"), and why there is none of this export
        ("folder_problem"): the other two are then those of the last copy of an export before it."""
        with self.lock:
            listed = self.read()
            entry = listed[role].get(kind)
            if not entry or entry["path"] != path:
                return
            entry = {key: value for key, value in entry.items() if key not in _COPY_FIELDS}
            noted = {"saved_as": saved_as, "copy_size": size, "folder_problem": problem}
            entry.update({key: value for key, value in noted.items() if value is not None})
            listed[role] = {**listed[role], kind: entry}
            utils.atomic_json_write(listed, self.list_path)

    def _remove_unlisted(self, listed):
        """Delete the exports that the list does not name; one that is in use stays for the next time."""
        for rel in set(finished_files(self.data_dir)) - set(listed_files(listed)):
            _remove_unless_in_use(self._path(rel))

    def _give_away(self):
        """Without a list nobody knows what the finished exports are, and the next list would make them old ones: they
        get names that are not the app's, so it never deletes them."""
        for rel in finished_files(self.data_dir):
            folder, name = os.path.split(self._path(rel))
            with contextlib.suppress(OSError):
                utils.replace_with_retries(os.path.join(folder, name), os.path.join(folder, f"unlisted-{name}"), 5)

    def remove_leftovers(self):
        """Delete what a killed run left: its temporary folder, and a file that never got into the list or whose
        deletion was still to come. Call it while no export runs. Without a list that can be read no finished file is
        deleted: nobody knows which ones it named."""
        with self.lock:
            for name in os.listdir(self.folder) if os.path.isdir(self.folder) else []:
                if made_as(f"{EXPORTS_DIR}/{name}") == TEMP:
                    shutil.rmtree(os.path.join(self.folder, name), ignore_errors=True)
            if os.path.exists(self.list_path):
                self._remove_unlisted(self.read())

    def forget(self):
        """Drop the exports of a book that another one replaces. Call it only after the backup."""
        with self.lock:
            if os.path.isdir(self.folder):
                utils.atomic_json_write({}, self.list_path)
                self._remove_unlisted({})


def _remove_unless_in_use(path):
    with contextlib.suppress(OSError):
        os.remove(path)
