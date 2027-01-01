"""The files behind the voices: reference clips, the takes of an open text check, the persona
reference files, and the two libraries that list the designed and the uploaded clips.

Voices and library entries can share a file. So a new clip always gets a name of its own, and an old one
is deleted only through delete_if_unused, after the voice and the entry that replace it were saved: a stop
in between leaves a file too many, never a voice without its file. Loads no engine and no torch.
"""
import contextlib
import hashlib
import json
import os
import threading
import uuid

import routing
from paths import data_path
from ref_check import reference_problems
from utils import ProjectFileError, atomic_copy, atomic_json_write, project_book, read_json_list, read_voices

DESIGNED = "designed_voices"
UPLOADED = "clone_voices"
PERSONA_REFS = "persona_refs"
# The folders whose files the app made itself and may delete.
_OWNED = (DESIGNED, UPLOADED, PERSONA_REFS)
_LIBRARY = "manifest.json"
_LABELS = {DESIGNED: "designer", UPLOADED: "clone"}
# CLAUDE CODE: A backup holds the clip under a longer path: with a name that fits only in the library,
# the project could not be backed up any more.
_MAX_NAME = 40
_library_lock = threading.Lock()


class LibraryError(ProjectFileError):
    """The list of a voice library exists but cannot be used. `path` is the list."""

    def __init__(self, path: str, reason: str):
        folder = os.path.basename(os.path.dirname(path))
        Exception.__init__(self, f"{folder}/{_LIBRARY} is unreadable ({reason}). It was left as it is: fix the file. "
                                 "Deleting it empties this voice library, and the clips stay in the folder.")
        self.path = path


def voices_revision(voices: dict) -> str:
    """The name of exactly these voices (the content of voice_config.json). Whoever read them sends it back with a
    save or a render, which is refused when they are others by then."""
    return hashlib.sha256(json.dumps(voices, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def clip_key(data_dir: str, path: str) -> str:
    """The one spelling of a file's path, to compare paths: relative to the data root (absolute for a file
    outside of it), with forward slashes, in lower case where the system ignores case."""
    root = os.path.abspath(data_dir)
    full = os.path.abspath(os.path.join(root, path.replace("\\", "/")))
    try:
        rel = os.path.relpath(full, root)
    except ValueError:
        rel = full      # on another drive
    return os.path.normcase(full if rel.split(os.sep)[0] == os.pardir else rel).replace("\\", "/")


def library_clip(folder: str, entry: dict) -> str:
    """The path of a library entry's clip, relative to the data root."""
    return f"{folder}/{entry['filename']}"


def read_library(data_dir: str, folder: str) -> list[dict]:
    """The entries of the library `folder` (DESIGNED or UPLOADED), [] without a list. Raises LibraryError
    when the list cannot be used, and OSError (locked) as utils.read_json does."""
    path = os.path.join(data_dir, folder, _LIBRARY)
    try:
        entries = read_json_list(path)
    except FileNotFoundError:
        return []
    except ProjectFileError as e:
        raise LibraryError(path, e.reason) from e
    if not all(isinstance(entry.get("id"), str) and isinstance(entry.get("filename"), str)
               for entry in entries):
        raise LibraryError(path, "an entry has no id or no file name")
    return entries


@contextlib.contextmanager
def changed_library(data_dir: str, folder: str):
    """The entries of a library, to be changed in place; saved at the end, unless the block raises.
    CLAUDE CODE: The lock holds within this process. The persona process writes the library of designed
    voices too, so the app does not write that one while a persona run works."""
    with _library_lock:
        entries = read_library(data_dir, folder)
        yield entries
        os.makedirs(os.path.join(data_dir, folder), exist_ok=True)
        atomic_json_write(entries, os.path.join(data_dir, folder, _LIBRARY))


def add_clip(data_dir: str, folder: str, name: str, source: str) -> str:
    """Copy the audio file `source` into `folder` under a new name that starts with `name`, which must be fit
    for a file name. Returns its path relative to the data root, as voice_config.json names it."""
    rel = f"{folder}/{name[:_MAX_NAME]}_{uuid.uuid4().hex[:8]}{os.path.splitext(source)[1]}"
    os.makedirs(os.path.join(data_dir, folder), exist_ok=True)
    atomic_copy(source, os.path.join(data_dir, rel))
    return rel


def library_entry(clip: str, **fields) -> dict:
    """The library entry of a new clip (its path from add_clip)."""
    filename = os.path.basename(clip)
    return {**fields, "id": os.path.splitext(filename)[0], "filename": filename}


def persona_mark(data_dir: str, speaker: str) -> dict:
    """The fields that mark the library entry of a clip which persona generation made for this speaker of the
    project's book; {} without a book, so that nothing ever takes the entry for one of these."""
    book = project_book(data_dir)
    return {"persona": speaker, "source_id": book[1]} if book else {}


def has_mark(entry: dict, mark: dict) -> bool:
    return bool(mark) and all(entry.get(key) == value for key, value in mark.items())


def add_voice(data_dir: str, folder: str, clip_name: str, source: str, **fields) -> dict:
    """Copy the audio file `source` into the library as a new voice and return its entry. A failure leaves nothing."""
    clip = add_clip(data_dir, folder, clip_name, source)
    entry = library_entry(clip, **fields)
    try:
        with changed_library(data_dir, folder) as library:
            library.append(entry)
    except BaseException:
        os.remove(os.path.join(data_dir, clip))
        raise
    return entry


def clip_problems(speaker: str, voice_config: dict, config: dict) -> list[str]:
    """Why the reference clip of `speaker`'s own clone voice cannot be used (ref_check.reference_problems); []
    when it can, and for a voice without a clip."""
    voice = voice_config.get(speaker) or {}
    if voice.get("type") != "clone" or not voice.get("ref_audio"):
        return []
    return reference_problems(data_path(voice["ref_audio"]), voice.get("ref_text") or "", routing.clone_route(config))


def voice_problems(speaker: str, voice_config: dict, config: dict) -> list[str]:
    """Why nothing renders the lines of `speaker` with these voices, [] when its voice, or that of its alias, can
    be used."""
    try:
        routing.resolve(speaker, voice_config, config)
        return clip_problems(routing.canonical_speaker(speaker, voice_config), voice_config, config)
    except routing.RouteError as e:
        return [e.reason]


def forget_design(voice: dict) -> None:
    """Call it when the user gives a voice another clip: persona generation makes only its own clips again."""
    for key in ("ref_designer", "ref_design", "text_digest"):
        voice.pop(key, None)


def voice_files(voice: dict | None) -> list[str]:
    """The reference clip of a voice and the files of its open text check, and those of the version that waits beside
    it, as its settings name them. A backup copies these files, and delete_if_unused keeps them. Settings of the wrong
    kind name no file."""
    def of_kind(kind, value):
        return value if isinstance(value, kind) else kind()

    voice = of_kind(dict, voice)
    files = []
    for clip in (voice, of_kind(dict, voice.get("version"))):
        check = of_kind(dict, clip.get("ref_check"))
        takes = [of_kind(dict, take).get("audio") for take in of_kind(list, check.get("takes"))]
        files += [clip.get("ref_audio"), check.get("ref_audio"), *takes]
    return [path for path in files if path and isinstance(path, str)]


def references(data_dir: str) -> dict[str, list[str]]:
    """{clip_key of a file: its users} for every file that the voices and the libraries of the working
    project name: "voice:<speaker>" (reference clip, persona file), "ref_check:<speaker>" (open text check),
    "version:<speaker>" (the version beside the voice), "alias:<speaker>" (beside the clip of the voice it leads to),
    "designer:<id>" and "clone:<id>" (library entries). Saved projects have copies and are no users. Raises ProjectFileError or OSError when one of the
    lists cannot be used: the users are unknown then."""
    voices_path = os.path.join(data_dir, "voice_config.json")
    voices = read_voices(voices_path)
    used = {}

    def use(path, user):
        if path:
            used.setdefault(clip_key(data_dir, path), []).append(user)

    try:
        for speaker, voice in voices.items():
            voice = voice or {}
            use(voice.get("ref_audio"), f"voice:{speaker}")
            use(voice.get("persona_ref"), f"voice:{speaker}")
            for path in voice_files({"ref_check": voice.get("ref_check")}):
                use(path, f"ref_check:{speaker}")
            for path in voice_files(voice.get("version")):
                use(path, f"version:{speaker}")
            try:
                owner = routing.canonical_speaker(speaker, voices)
            except routing.RouteError:
                continue
            if owner != speaker.strip():
                use((voices.get(owner) or {}).get("ref_audio"), f"alias:{speaker}")
    except (AttributeError, TypeError) as e:
        raise ProjectFileError(voices_path, f"a voice has settings of the wrong kind: {e}", can_delete=False) from e
    for folder, label in _LABELS.items():
        for entry in read_library(data_dir, folder):
            use(library_clip(folder, entry), f"{label}:{entry['id']}")
    return used


def delete_if_unused(data_dir: str, rel: str) -> bool:
    """Delete a file of the voices unless something still uses it (references) or that is not known. Never
    deletes outside the folders of the voices. True when the file was deleted."""
    parts = clip_key(data_dir, rel).split("/")
    if len(parts) < 2 or parts[0] not in _OWNED or parts[-1] == _LIBRARY:
        return False
    path = os.path.join(data_dir, *parts)
    try:
        used = references(data_dir)
        if "/".join(parts) in used:
            return False
        # The same file can have a path that clip_key does not know: a link or a short Windows name.
        for other in used:
            other_path = os.path.join(data_dir, other)
            if os.path.exists(other_path) and os.path.samefile(path, other_path):
                return False
        os.remove(path)
    except (ProjectFileError, OSError):
        return False
    return True
