"""Complete project revisions: projects/<name>/ in the data root.

A revision holds everything the working project needs to continue: copies of its JSON
files, persona references, the voices' reference clips, the book and config.json, and
hard links to its rendered clips and exports, which take no space of their own.

CLAUDE CODE: A hard link is the same file under a second name, so writing into a clip or
an export would change the saved revisions too. Every writer of CLIPS_DIR and
EXPORTS_DIR must write a new file.
"""
import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import unicodedata
import uuid
from datetime import datetime, timedelta

import clip_check
import exports
import script_stages
import utils
import voice_assets

FORMAT = 1
REVISIONS_DIR = "projects"
AUTO_PREFIX = "auto-"
AUTO_KEPT = 10
# CLAUDE CODE: In the data root while a revision is being opened, or the book is being replaced by another: the working
# project is incomplete.
OPEN_JOURNAL = ".project_open.json"

TEXT_CHECK = "text_check.json"
PERSONA_FILES = ("persona_lines.json", "persona_progress.json")
COPIED_FILES = ("annotated_script.json", "chunks.json", "voice_config.json", script_stages.SCRIPT_SOURCES,
                "character_guide.json", "script_progress.json", "review_progress.json",
                script_stages.REVIEW_RESULT, *PERSONA_FILES, TEXT_CHECK, clip_check.CONFIRMED_FILE, exports.LIST_FILE,
                "m4b_cover.jpg")
COPIED_DIRS = ("persona_refs",)
CLIPS_DIR = "voicelines"

STATE_FILE = "state.json"
MANIFEST = "manifest.json"
CONFIG_COPY = "config.json"

# CLAUDE CODE: The files that must parse for a project to be usable, and what each holds.
_PARSED = {STATE_FILE: dict, "annotated_script.json": list, "chunks.json": list, "voice_config.json": dict,
           TEXT_CHECK: dict, clip_check.CONFIRMED_FILE: dict, exports.LIST_FILE: dict, **dict.fromkeys(PERSONA_FILES, dict)}
# CLAUDE CODE: Those that the app makes again or that only keep the user's word. A damaged one is left out of a
# revision, which then opens without it; all that is lost is what nobody can read any more (text_check.json: the
# approvals, recognition_variants.json: the confirmed hearings, exports.json: which of the exports is which).
_REMADE = (TEXT_CHECK, clip_check.CONFIRMED_FILE, exports.LIST_FILE, *PERSONA_FILES)
_MANIFEST_FIELDS = {"name": str, "kind": str, "reason": str, "saved_at": str,
                    "state": (dict, type(None)), "source": (dict, type(None)), "lines": int, "clips": int,
                    "missing_clips": list, "outside": list, "damaged": list, "files": dict, "config": bool}

_AUTO_FORMAT = AUTO_PREFIX + "%Y%m%d-%H%M%S-%f"
_AUTO_NAME = re.compile(re.escape(AUTO_PREFIX) + r"\d{8}-\d{6}-\d{6}")
# CLAUDE CODE: Folders in projects/ that exist only during a save, an overwrite and a
# deletion. A killed process leaves them for recover_interrupted_saves.
_NEW_PREFIX, _OLD_PREFIX, _DELETED_PREFIX = ".tmp-", ".old-", ".deleted-"
# CLAUDE CODE: A replaced revision's folder has the name it had in its own: the name in its
# manifest is another one when the user renamed the folder.
_REPLACED = re.compile(re.escape(_OLD_PREFIX) + r"[0-9a-f]{8}-([^.].*)")
# Bounded backup folder name used when adding `_OLD_PREFIX + <8hex>-` would exceed _NAME_MAX_BYTES.
_REPLACED_SHORT = re.compile(re.escape(_OLD_PREFIX) + r"[0-9a-f]{8}\.([0-9a-f]{8})")
_LINK_TEMP = re.compile(r"(.+)\.tmp-[0-9a-f]{32}")
_EXPORT_LINK_TEMP = re.compile(
    rf"{re.escape(exports.EXPORTS_DIR)}/(?:{'|'.join(exports.KINDS)})/link\.tmp-[0-9a-f]{{32}}"
)
# Characters illegal in a single folder name across Linux, macOS, and Windows (including ':' drive/ADS prefix).
_UNSAFE_FOLDER_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_ROOT_JSON = re.compile(r"\w+\.json")
# CLAUDE CODE: Tries of a rename while a player or a virus scanner holds a file (about 6 s).
_RETRIES = 8
# Longest single path component on Linux/macOS (UTF-8 bytes) and Windows (UTF-16 code units).
_NAME_MAX_BYTES = 255
_WINDOWS_NAME_MAX = 255


def _utf16_len(name: str) -> int:
    return len(name.encode("utf-16-le", "surrogatepass")) // 2


def _fits_name_limit(name: str) -> bool:
    return len(name.encode("utf-8", "surrogatepass")) <= _NAME_MAX_BYTES and _utf16_len(name) <= _WINDOWS_NAME_MAX


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    return text.encode("utf-8", "ignore")[:max_bytes].decode("utf-8", "ignore")


def _is_windows_reserved(name: str) -> bool:
    return name.split(".", 1)[0].rstrip(" ").upper() in exports._RESERVED_NAMES


class RevisionError(Exception):
    """A project cannot be saved, or a revision cannot be opened. `problems` lists what is
    wrong with the revision, one "<file>: <what>" each."""

    def __init__(self, message: str, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = list(problems or [])


# --- Names and paths ---------------------------------------------------------

def sanitize_name(name: str) -> str:
    """The folder name for a project called `name`; "" when nothing usable is left."""
    name = re.sub(r"[^\w\- ]", "", name).strip()
    return re.sub(r"\s+", "_", name).lower()


def book_name_problem(data_dir: str, name: str) -> str | None:
    """Why a book file called `name` cannot be kept, else None.
    CLAUDE CODE: Tried where a backup would have the file, its longest path: with a name that fits
    only in uploads/, the project could not be backed up, so nothing could replace it."""
    revision = os.path.join(data_dir, REVISIONS_DIR, f"{_NEW_PREFIX}{uuid.uuid4().hex}")
    folder = os.path.join(revision, "files", "uploads", "0" * 16)
    os.makedirs(folder)
    try:
        open(os.path.join(folder, name), "x").close()
        kept = [unicodedata.normalize("NFC", entry) for entry in os.listdir(folder)]
    except OSError as e:
        # CLAUDE CODE: The folder exists, so ENOENT is Windows' answer to a path that is too long. With long paths
        # turned on it answers EINVAL to a name that is too long, as to one with a character that no name can have.
        too_long = e.errno in (errno.ENAMETOOLONG, errno.ENOENT) or (
            os.name == "nt" and e.errno == errno.EINVAL
            and len(name.encode("utf-16-le", "surrogatepass")) // 2 > _WINDOWS_NAME_MAX)
        return "it is too long" if too_long else str(e.strerror)
    except ValueError as e:
        return str(e)
    finally:
        shutil.rmtree(revision, ignore_errors=True)
    return None if kept == [unicodedata.normalize("NFC", name)] else "the file system would not keep it as it is"


def _project_rel(data_dir, path):
    """`path` (absolute, or relative to the data root) as a relative path with forward
    slashes; None when a project file cannot be there: outside the data root, reached
    through "..", or in the revisions folder."""
    path = path.replace("\\", "/")
    root = os.path.abspath(data_dir)
    try:
        rel = os.path.relpath(os.path.join(root, path), root).replace(os.sep, "/")
    except ValueError:
        # CLAUDE CODE: The path is on another drive.
        return None
    parts = rel.split("/")
    # CLAUDE CODE: Windows drops trailing dots and spaces of a name, so ".. " may be read as "..".
    if ".." in path.split("/") or not all(part.strip(" .") for part in parts):
        return None
    return None if parts[0].lower() in (REVISIONS_DIR, OPEN_JOURNAL) else rel


def _path(folder, rel):
    return os.path.join(folder, *rel.split("/"))


def _is_linked(rel):
    """True for the files whose writers only ever replace them. Any other file, such as a
    voice's reference clip, may be written in place and is copied."""
    return _is_export(rel) or rel.startswith(CLIPS_DIR + "/")


def _is_export(rel):
    return exports.made_as(rel) in exports.KINDS


def _revision_names(data_dir):
    try:
        with os.scandir(os.path.join(data_dir, REVISIONS_DIR)) as entries:
            return [e.name for e in entries if e.is_dir() and not e.name.startswith(".")]
    except FileNotFoundError:
        return []


def _revision_folder(data_dir, name):
    # CLAUDE CODE: Only a name the folder listing returns is accepted, so no name can
    # lead out of projects/.
    if name not in _revision_names(data_dir):
        raise FileNotFoundError(f'There is no project "{name}".')
    return os.path.join(data_dir, REVISIONS_DIR, name)


def _working_clips(data_dir):
    """Every WAV in voicelines/: Open deletes those the revision lacks, so a backup must
    hold them all."""
    folder = os.path.join(data_dir, CLIPS_DIR)
    return [f"{CLIPS_DIR}/{name}" for name in (os.listdir(folder) if os.path.isdir(folder) else [])
            if name.lower().endswith(".wav") and os.path.isfile(os.path.join(folder, name))]


def _parse(rel, data):
    """The content of the _PARSED file `rel`; raises ProjectFileError when it is unusable."""
    can_delete = rel != "voice_config.json"
    try:
        value = json.loads(data.decode("utf-8"))
    except ValueError as e:
        raise utils.ProjectFileError(rel, str(e), can_delete) from e
    if not isinstance(value, _PARSED[rel]):
        raise utils.ProjectFileError(rel, "not a list" if _PARSED[rel] is list else "not an object", can_delete)
    if rel == exports.LIST_FILE and not exports.usable(value):
        raise utils.ProjectFileError(rel, "not a list of exports", can_delete)
    if isinstance(value, list):
        utils.usable_entries(rel, value)
    if rel == "voice_config.json":
        utils.usable_voices(rel, value)
    return utils.usable_lines(rel, value) if rel == "chunks.json" else value


# --- Save --------------------------------------------------------------------

def has_work(data_dir: str) -> bool:
    """True when the data root holds any project file, which opening a revision may delete."""
    return (any(os.path.exists(os.path.join(data_dir, name))
                for name in (STATE_FILE, *COPIED_FILES))
            or any(_files_under(data_dir, name) for name in COPIED_DIRS)
            or bool(_working_clips(data_dir)) or bool(exports.finished_files(data_dir)))


class _Writer:
    """Puts working files into a revision's folder and collects their manifest entries."""

    def __init__(self, data_dir, folder):
        self.data_dir = data_dir
        self.folder = os.path.join(folder, "files")
        self.files = {}
        self.left_out = set()   # working files that `add` ignores

    def add(self, rel, data=None, link=False):
        """Add the working file `rel` as a copy (of `data`, its bytes, when they were
        read already) or as a hard link. A file that is there already stays as it is."""
        source, target = _path(self.data_dir, rel), _path(self.folder, rel)
        if rel in self.left_out or os.path.exists(target):
            return
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if link:
                os.link(source, target)
            elif data is None:
                shutil.copy2(source, target)
            else:
                with open(target, "wb") as f:
                    f.write(data)
                shutil.copystat(source, target)
            entry = {"size": os.path.getsize(target), "link": link}
            if not link:
                entry["sha256"] = utils.file_sha256(target)
        except OSError as e:
            hint = (" Clips are saved as hard links: the whole data folder must be on one drive whose file "
                    "system has them (NTFS, ext4, APFS)." if link else "")
            raise RevisionError(f"{rel} could not be saved with the project: {e}.{hint}") from e
        self.files[rel] = entry


def _replaced_by_open(data_dir, name, saved):
    """The working files, except those in `saved`, that opening the revision `name` would
    replace with other content; none when its manifest is unusable.
    CLAUDE CODE: The revision is not validated: a file of it in use for a moment would make
    it look damaged now and not when it is opened."""
    try:
        folder = _revision_folder(data_dir, name)
        files = _read_manifest(folder)["files"]
    except (RevisionError, FileNotFoundError):
        return []

    def differs(rel):
        try:
            return utils.file_sha256(_path(data_dir, rel)) != utils.file_sha256(
                _path(os.path.join(folder, "files"), rel))
        except OSError:
            return True

    # CLAUDE CODE: state.json is in the manifest; only a damaged one is among the files.
    return [rel for rel in files if rel not in saved and rel != STATE_FILE and _project_rel(data_dir, rel) == rel
            and os.path.isfile(_path(data_dir, rel)) and differs(rel)]


def _save_files(data_dir, config_file, folder, allow_damaged, opening):
    """Fill `folder` with the working project, and with the files that opening the revision
    `opening` would replace; returns the manifest fields that describe it."""
    writer = _Writer(data_dir, folder)
    parsed, damaged, outside = {}, [], []

    def project_rel(path, what):
        """`path` relative to the data root, or None for a file a backup leaves out."""
        rel = _project_rel(data_dir, path)
        if rel is None:
            if not allow_damaged:
                raise RevisionError(f"{what} is {path}, which cannot be saved with the project: "
                                    f"it must be in the data folder ({data_dir}), outside {REVISIONS_DIR}/.")
            if path not in outside:
                outside.append(path)
        return rel

    for rel in _PARSED:
        try:
            with open(os.path.join(data_dir, rel), "rb") as f:
                data = f.read()
        except FileNotFoundError:
            continue
        except OSError as e:
            raise RevisionError(f"{rel} could not be read: {e}") from e
        try:
            parsed[rel] = _parse(rel, data)
        except utils.ProjectFileError as e:
            if rel in _REMADE:
                writer.left_out.add(rel)
                continue
            if not allow_damaged:
                raise RevisionError(str(e)) from e
            damaged.append(rel)
        # CLAUDE CODE: A usable state.json is kept in the manifest, with the book's path relative.
        if rel != STATE_FILE or rel in damaged:
            writer.add(rel, data)

    for rel in COPIED_FILES:
        if os.path.isfile(os.path.join(data_dir, rel)):
            writer.add(rel)
    for name in COPIED_DIRS:
        for rel in _files_under(data_dir, name):
            writer.add(rel)

    # CLAUDE CODE: References come before the clips, so that a rendered clip used as a
    # reference is a copy: see _is_linked. A reference that is gone is not an error: the
    # revision holds the project as it is, and its lines and clips are worth saving.
    for speaker, voice in parsed.get("voice_config.json", {}).items():
        for path in voice_assets.voice_files(voice):
            rel = project_rel(path, f'The reference clip of voice "{speaker}"')
            if rel and os.path.isfile(_path(data_dir, rel)):
                writer.add(rel)

    state, source = parsed.get(STATE_FILE), None
    book = (state or {}).get("input_file_path")
    if book:
        rel = project_rel(str(book), "The book")
        state = {**state, "input_file_path": rel or str(book)}
        if rel and os.path.isfile(_path(data_dir, rel)):
            writer.add(rel)
            source = {"name": os.path.basename(rel), "source_id": utils.source_id(_path(writer.folder, rel)),
                      "path": rel}

    chunks = parsed.get("chunks.json", [])
    clips = [project_rel(str(chunk["audio_path"]), f"The clip of line #{n}")
             for n, chunk in enumerate(chunks, 1) if isinstance(chunk, dict) and chunk.get("audio_path")]
    clips = list(dict.fromkeys(rel for rel in clips if rel))
    missing = []
    for rel in clips:
        if os.path.isfile(_path(data_dir, rel)):
            writer.add(rel, link=_is_linked(rel))
        else:
            missing.append(rel)
    for rel in exports.listed_files(parsed.get(exports.LIST_FILE, {})):
        if os.path.isfile(_path(data_dir, rel)):
            writer.add(rel, link=True)
    if allow_damaged:
        for rel in [*_working_clips(data_dir), *exports.finished_files(data_dir)]:
            writer.add(rel, link=True)

    if opening:
        for rel in _replaced_by_open(data_dir, opening, writer.files):
            writer.add(rel, link=_is_linked(rel))

    has_config = os.path.isfile(config_file)
    if has_config:
        copy = os.path.join(folder, CONFIG_COPY)
        try:
            shutil.copy2(config_file, copy)
            utils.read_config(copy)
        except OSError as e:
            raise RevisionError(f"{os.path.basename(config_file)} could not be saved with the project: {e}") from e
        except utils.ProjectFileError as e:
            if not allow_damaged:
                raise RevisionError(str(e)) from e
            damaged.append(CONFIG_COPY)

    return {"state": state, "source": source,
            "lines": len(chunks or parsed.get("annotated_script.json", [])),
            "clips": len(clips) - len(missing), "missing_clips": missing,
            "outside": outside, "damaged": damaged, "left_out": sorted(writer.left_out),
            "files": writer.files, "config": has_config}


def _files_under(data_dir, name):
    """Every file under the data root's folder `name`, as relative paths."""
    return [os.path.relpath(os.path.join(folder, file), data_dir).replace(os.sep, "/")
            for folder, _, files in os.walk(os.path.join(data_dir, name)) for file in files]


def save_revision(data_dir: str, config_file: str, name: str, kind: str = "manual", reason: str = "",
                  overwrite: bool = False, allow_damaged: bool = False) -> dict:
    """Save the working project as projects/<sanitized name>/ and return its manifest.

    Raises FileExistsError when the name is taken and not `overwrite`, and RevisionError
    when the project cannot be saved completely; only a damaged file that can be made again (_REMADE) is left out
    without an error and listed in "left_out", exports.json with the exports. `allow_damaged` saves what there is: a
    project file or config that does not parse is kept as it is and listed in the manifest's
    "damaged", a book, reference or clip outside the data root is left out and its path
    listed in "outside", and every WAV in voicelines/ and every export is saved, also one that nothing names
    ("clips" counts only those the lines name). The revision appears only when it is
    finished; after an error there is no new one and the old one is intact."""
    return _save_revision(data_dir, config_file, name, kind, reason, overwrite, allow_damaged)


def _staging_folder_name(safe_name: str) -> str:
    """Staging folder name in projects/ padded up to `safe_name`'s UTF-16 length within _NAME_MAX_BYTES."""
    pad_len = min(_utf16_len(safe_name), _NAME_MAX_BYTES)
    return f"{_NEW_PREFIX}{uuid.uuid4().hex}".ljust(pad_len, "_")


def _old_revision_name(target_name: str, *, short: bool = False) -> str:
    """Backup folder name in projects/ while overwriting `target_name`, bounded to _NAME_MAX_BYTES."""
    tag = uuid.uuid4().hex[:8]
    if not short:
        candidate = f"{_OLD_PREFIX}{tag}-{target_name}"
        if _fits_name_limit(candidate):
            return candidate
    digest = hashlib.sha256(target_name.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return f"{_OLD_PREFIX}{tag}.{digest}"


def _recorded_replaced_name(entry: str, folder: str) -> str:
    """Original folder name of a `.old-...` backup in projects/, or "" when it cannot be verified."""
    if recorded := _REPLACED.fullmatch(entry):
        return recorded[1]
    if short := _REPLACED_SHORT.fullmatch(entry):
        try:
            candidate = _read_manifest(folder)["name"]
            candidate_bytes = candidate.encode("utf-8")
        except (RevisionError, UnicodeEncodeError):
            return ""
        if (candidate and not candidate.startswith(".")
                and not _UNSAFE_FOLDER_CHARS.search(candidate)
                and candidate.strip(" .") and candidate.rstrip(" .") == candidate
                and not _is_windows_reserved(candidate)
                and _fits_name_limit(candidate)
                and hashlib.sha256(candidate_bytes).hexdigest()[:8] == short[1]):
            return candidate
    return ""


def _save_revision(data_dir, config_file, name, kind, reason, overwrite, allow_damaged, opening=None):
    """save_revision; `opening` is the revision that is opened next (see _save_files)."""
    safe_name = sanitize_name(name)
    if not safe_name:
        raise RevisionError("Give the project a name with letters or digits.")
    if kind == "manual" and safe_name.startswith(AUTO_PREFIX):
        raise RevisionError(f'Names starting with "{AUTO_PREFIX}" are used for automatic backups.')
    if _is_windows_reserved(safe_name):
        raise RevisionError(f'The project name "{safe_name}" is reserved on Windows.')
    if not _fits_name_limit(safe_name):
        raise RevisionError("The project name is too long.")
    if not has_work(data_dir):
        raise RevisionError("There is no project to save yet: no book, script, voices or audio.")
    revisions = os.path.join(data_dir, REVISIONS_DIR)
    target = os.path.join(revisions, safe_name)
    if not overwrite and os.path.lexists(target):
        raise FileExistsError(f'There is already a project "{safe_name}".')

    os.makedirs(revisions, exist_ok=True)
    # CLAUDE CODE: At least as long as the final name: a path too long for Windows then
    # fails here, not in the finished revision.
    folder = os.path.join(revisions, _staging_folder_name(safe_name))
    try:
        os.makedirs(folder)
        manifest = {"format": FORMAT, "name": safe_name, "kind": kind, "reason": reason,
                    "saved_at": datetime.now().isoformat(timespec="microseconds"),
                    **_save_files(data_dir, config_file, folder, allow_damaged, opening)}
        utils.atomic_json_write(manifest, os.path.join(folder, MANIFEST))
        _put_in_place(folder, target, overwrite)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return manifest


def _put_in_place(folder, target, overwrite):
    """Rename the finished `folder` to `target`, replacing the revision there if `overwrite`."""
    old = None
    if overwrite and os.path.lexists(target):
        parent, target_name = os.path.dirname(target), os.path.basename(target)
        old_name = _old_revision_name(target_name)
        old = os.path.join(parent, old_name)
        try:
            utils.replace_with_retries(target, old, _RETRIES)
        except OSError as e:
            too_long = e.errno == errno.ENAMETOOLONG or (
                os.name == "nt" and e.errno in (errno.ENOENT, errno.EINVAL) and os.path.lexists(target))
            if not too_long or _REPLACED_SHORT.fullmatch(old_name):
                raise
            old = os.path.join(parent, _old_revision_name(target_name, short=True))
            utils.replace_with_retries(target, old, _RETRIES)
    try:
        utils.replace_with_retries(folder, target, _RETRIES)
    except BaseException:
        if old:
            utils.replace_with_retries(old, target, _RETRIES)
        raise
    if old:
        with contextlib.suppress(OSError):
            _discard(old)


def _discard(folder):
    """Delete a folder in projects/, and what earlier deletions left there.
    CLAUDE CODE: The rename makes the deletion all or nothing: a file in use cannot leave
    half a revision in the list, or half an old one to be brought back."""
    revisions = os.path.dirname(folder)
    utils.replace_with_retries(folder, os.path.join(revisions, _DELETED_PREFIX + uuid.uuid4().hex[:8]), _RETRIES)
    for entry in os.listdir(revisions):
        if entry.startswith(_DELETED_PREFIX):
            shutil.rmtree(os.path.join(revisions, entry), ignore_errors=True)


def recover_interrupted_saves(data_dir: str) -> list[str]:
    """Undo or finish what a killed process left half done; returns the names of the
    projects brought back. Call it once at startup, before anything can save or open: it
    takes every temporary file for a leftover. What is in use stays for the next time.

    An overwrite killed between its two renames gets its old revision back. A replaced
    revision is deleted only when the one in its place is as new or newer; when that is not
    certain, it comes back as "recovered-<id>", because nothing else may hold its clips."""
    revisions = os.path.join(data_dir, REVISIONS_DIR)
    entries = os.listdir(revisions) if os.path.isdir(revisions) else []
    replaced = sorted(((_saved_at(os.path.join(revisions, entry)), entry) for entry in entries
                       if entry.startswith(_OLD_PREFIX)), reverse=True)
    restored = []
    for saved_at, entry in replaced:
        folder = os.path.join(revisions, entry)
        name = _recorded_replaced_name(entry, folder)
        with contextlib.suppress(OSError):
            if not name or os.path.lexists(os.path.join(revisions, name)):
                if name and saved_at and saved_at <= _saved_at(os.path.join(revisions, name)):
                    _discard(folder)
                    continue
                name = f"recovered-{uuid.uuid4().hex[:8]}"
            utils.replace_with_retries(folder, os.path.join(revisions, name), _RETRIES)
            restored.append(name)
    for entry in entries:
        if entry.startswith((_NEW_PREFIX, _DELETED_PREFIX)):
            shutil.rmtree(os.path.join(revisions, entry), ignore_errors=True)

    clips_dir = os.path.join(data_dir, CLIPS_DIR)
    clips = os.listdir(clips_dir) if os.path.isdir(clips_dir) else []
    for rel in [*(f"{CLIPS_DIR}/{name}" for name in clips if _LINK_TEMP.fullmatch(name)),
                *(rel for rel in _files_under(data_dir, exports.EXPORTS_DIR)
                  if exports.made_as(rel) == exports.TEMP or _EXPORT_LINK_TEMP.fullmatch(rel))]:
        with contextlib.suppress(OSError):
            os.remove(_path(data_dir, rel))
    return restored


def remove_write_leftovers(data_dir: str, config_file: str) -> None:
    """Delete the temporary files that killed writes left beside the files of the working project, and what killed
    uploads left of the files they received. Call it at startup, while no process of the app writes there."""
    folders = [data_dir, os.path.dirname(config_file)]
    for name in (exports.EXPORTS_DIR, voice_assets.DESIGNED, voice_assets.UPLOADED, *COPIED_DIRS, "uploads"):
        folders += [folder for folder, _, _ in os.walk(os.path.join(data_dir, name))]
    for folder in folders:
        utils.remove_write_leftovers(folder)
    shutil.rmtree(os.path.join(data_dir, "uploads", ".incoming"), ignore_errors=True)


def _saved_at(folder):
    """When a revision was saved; "" (older than any) when its manifest is unusable."""
    try:
        return _read_manifest(folder)["saved_at"]
    except RevisionError:
        return ""


def save_auto_revision(data_dir: str, config_file: str, reason: str, protect: str | None = None) -> str:
    """Save the working project, damaged or not, as an automatic backup; returns its name.
    Older automatic backups than the AUTO_KEPT newest are deleted.

    `protect` is the revision that is about to be opened: it is not deleted, and the backup
    also holds the working files it would replace that the project does not name, such as
    another clip under the name of one of its references. So the backup has everything that
    opening `protect` deletes or overwrites."""
    now = datetime.now()
    # CLAUDE CODE: Two backups can be made within one tick of the clock.
    while os.path.lexists(os.path.join(data_dir, REVISIONS_DIR, now.strftime(_AUTO_FORMAT))):
        now += timedelta(microseconds=1)
    name = now.strftime(_AUTO_FORMAT)
    _save_revision(data_dir, config_file, name, "auto", reason, overwrite=False, allow_damaged=True, opening=protect)
    # CLAUDE CODE: The new backup is protected by name: after the clock went back it is not
    # among the newest.
    _prune(data_dir, AUTO_KEPT, {name, protect})
    return name


# --- List and delete ---------------------------------------------------------

def _read_manifest(folder):
    """The manifest of a revision; raises RevisionError when it cannot be used."""
    try:
        manifest = utils.read_json(os.path.join(folder, MANIFEST))
        if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                or not all(isinstance(manifest.get(key), kind) for key, kind in _MANIFEST_FIELDS.items())):
            problem = f"{MANIFEST}: not a project of format {FORMAT}"
        else:
            # CLAUDE CODE: A JSON file in the root that is none of the project's (another version
            # saved it) is ignored: Open neither checks it nor writes it to the data root. The
            # project's count in any case of their names, as Windows finds them.
            known = (*COPIED_FILES, STATE_FILE)
            manifest["files"] = {rel.lower() if rel.lower() in known else rel: entry
                                 for rel, entry in manifest["files"].items()
                                 if rel.lower() in known or not _ROOT_JSON.fullmatch(rel)}
            return manifest
    except FileNotFoundError:
        problem = f"{MANIFEST}: missing"
    except ValueError:
        problem = f"{MANIFEST}: not valid JSON"
    except OSError as e:
        problem = f"{MANIFEST}: cannot be read ({e})"
    raise RevisionError(problem, [problem])


def list_revisions(data_dir: str) -> list[dict]:
    """The saved projects, newest first; those with an unusable manifest last, as
    {"name", "damaged": why}."""
    listed, damaged = [], []
    for name in _revision_names(data_dir):
        try:
            manifest = _read_manifest(os.path.join(data_dir, REVISIONS_DIR, name))
        except RevisionError as e:
            damaged.append({"name": name, "damaged": str(e)})
            continue
        listed.append({"name": name, **{key: manifest[key] for key in ("kind", "reason", "saved_at")},
                       "source_name": (manifest["source"] or {}).get("name"),
                       "lines": manifest["lines"], "clips": manifest["clips"]})
    return (sorted(listed, key=lambda r: (r["saved_at"], r["name"]), reverse=True)
            + sorted(damaged, key=lambda r: r["name"], reverse=True))


def delete_revision(data_dir: str, name: str) -> None:
    """Delete a saved project; raises FileNotFoundError when there is none of that name."""
    _discard(_revision_folder(data_dir, name))


def prune_auto_revisions(data_dir: str, keep: int = AUTO_KEPT) -> list[str]:
    """Delete the automatic backups except the `keep` newest; returns the deleted names."""
    return _prune(data_dir, keep, set())


def _prune(data_dir, keep, protected):
    """prune_auto_revisions that also keeps the `protected` names and the two revisions an
    interrupted open needs. A backup that cannot be deleted now is left for the next time,
    and so are all of them while it is unknown which ones that open needs."""
    try:
        journal = interrupted_open(data_dir) or {}
    except OSError:
        return []
    if journal and not journal["revision"]:
        return []
    protected = protected | {journal.get("revision"), journal.get("backup")}
    names = sorted((n for n in _revision_names(data_dir) if _AUTO_NAME.fullmatch(n)), reverse=True)
    deleted = []
    for name in names[keep:]:
        if name not in protected:
            with contextlib.suppress(OSError):
                delete_revision(data_dir, name)
                deleted.append(name)
    return deleted


# --- Validate and open -------------------------------------------------------

_NOT_A_PROJECT_PATH = "not a path of a project file"
_OTHER_SIZE = "size differs"


def validate_revision(data_dir: str, name: str) -> dict:
    """The manifest of a revision that can be opened. Raises FileNotFoundError when there is
    none of that name, and RevisionError listing every problem. A missing or changed export
    is not a problem: it can be made again from the clips. Nor is a clip of another size:
    its line can be rendered again. Nor is a config that was
    damaged when it was saved: the lines and clips are good work without it."""
    return _validate(data_dir, name)[0]


def _validate(data_dir, name):
    """(validate_revision's manifest, its exports that cannot be used, its clips that
    were changed after they were saved)."""
    folder = _revision_folder(data_dir, name)
    manifest = _read_manifest(folder)
    problems = [f"{rel}: saved damaged" for rel in manifest["damaged"] if rel != CONFIG_COPY]
    unusable_outputs, changed_clips = [], []
    for rel, entry in manifest["files"].items():
        problem = _file_problem(data_dir, folder, rel, entry, rel in manifest["damaged"])
        if problem and _is_export(rel) and problem != _NOT_A_PROJECT_PATH:
            unusable_outputs.append(rel)
        elif problem == _OTHER_SIZE and entry["link"]:
            # CLAUDE CODE: A program that wrote into the working clip wrote into this one too: it is the same file.
            changed_clips.append(rel)
        elif problem:
            problems.append(f"{rel}: {problem}")
    book = (manifest["state"] or {}).get("input_file_path")
    if book and (not isinstance(book, str)
                 or (_project_rel(data_dir, book) != book and book not in manifest["outside"])):
        problems.append(f"{STATE_FILE}: {book} is not a path in the data folder")
    if manifest["config"] and CONFIG_COPY not in manifest["damaged"]:
        problem = _config_problem(os.path.join(folder, CONFIG_COPY))
        if problem:
            problems.append(f"{CONFIG_COPY}: {problem}")
    if problems:
        more = f" and {len(problems) - 5} more" if len(problems) > 5 else ""
        raise RevisionError(f'Project "{name}" is damaged: {"; ".join(problems[:5])}{more}.', problems)
    return manifest, unusable_outputs, changed_clips


def _config_problem(path):
    """What is wrong with a revision's copy of config.json, or None."""
    if not os.path.isfile(path):
        return "missing"
    try:
        utils.read_config(path)
    except utils.ProjectFileError:
        return "not valid JSON"
    except OSError as e:
        return f"cannot be read ({e})"
    return None


def _file_problem(data_dir, folder, rel, entry, saved_damaged):
    """What is wrong with a saved file, or None."""
    # CLAUDE CODE: Opening writes to `rel` in the data root, so a manifest that was edited
    # or damaged must not name any other place.
    if (_project_rel(data_dir, rel) != rel or not isinstance(entry, dict)
            or not isinstance(entry.get("link"), bool) or (entry["link"] and not _is_linked(rel))):
        return _NOT_A_PROJECT_PATH
    path = _path(os.path.join(folder, "files"), rel)
    if not os.path.isfile(path):
        return "missing"
    try:
        if os.path.getsize(path) != entry.get("size"):
            return _OTHER_SIZE
        if entry["link"]:
            return None
        if utils.file_sha256(path) != entry.get("sha256"):
            return "content differs"
        if rel in _PARSED and not saved_damaged:
            with open(path, "rb") as f:
                _parse(rel, f.read())
    except utils.ProjectFileError:
        return "not valid JSON"
    except OSError as e:
        return f"cannot be read ({e})"
    return None


def _write_journal(data_dir, revision, backup, upload=None):
    utils.atomic_json_write({"revision": revision, "backup": backup, "upload": upload,
                             "started_at": datetime.now().isoformat(timespec="seconds")},
                            os.path.join(data_dir, OPEN_JOURNAL))


def begin_upload(data_dir: str, backup: str, name: str) -> bool:
    """Call before the first change of an upload of the book `name` that replaces the book of the working project by
    another one. Until end_upload the project then counts as incomplete (interrupted_open), and `backup`, which holds it
    as it was, is the one to open. False, with nothing written, when that backup cannot be opened because a project
    file was damaged when it was saved: the upload is then the way out of that damage."""
    if set(_read_manifest(_revision_folder(data_dir, backup))["damaged"]) - {CONFIG_COPY}:
        return False
    _write_journal(data_dir, backup, backup, name)
    return True


def end_upload(data_dir: str) -> None:
    """The upload that begin_upload announced has made its book the current one."""
    os.remove(os.path.join(data_dir, OPEN_JOURNAL))


def interrupted_open(data_dir: str) -> dict | None:
    """{"revision", "backup", "upload", "started_at"} of an open, or of an upload of another book, that did not finish,
    else None. The working project is then a mix of two: open one of the named revisions. "upload" is the name of the
    uploaded file, None for an open; "revision" and "backup" of an upload are both the backup of the project before it.
    "backup" may be None; all four are None when the journal's content is invalid. Raises OSError when the journal
    cannot be read."""
    try:
        journal = utils.read_json(os.path.join(data_dir, OPEN_JOURNAL))
    except FileNotFoundError:
        return None
    except ValueError:
        journal = None
    if not (isinstance(journal, dict) and isinstance(journal.get("revision"), str)
            and all(isinstance(journal.get(key), (str, type(None))) for key in ("backup", "upload"))):
        journal = {}
    return {key: journal.get(key) for key in ("revision", "backup", "upload", "started_at")}


def open_revision(data_dir: str, config_file: str, name: str, backup: str | None = None) -> dict:
    """Make the revision the working project and return its manifest, with "left_files":
    working clips and exports it does not have that could not be deleted, and exports that
    could not be replaced by its own, and "skipped_outputs": its exports that are
    missing or changed. Those are not restored, and the working files of that name go like
    others the revision lacks. "config_damaged" is True when its config was saved damaged:
    the working one then stays as it is. "changed_clips" is the number of its lines whose clip
    was changed after it was saved: they have to be rendered again.

    `backup` is the revision that holds the working project being replaced. Nothing changes
    when the revision is damaged (RevisionError) or unknown (FileNotFoundError). Any error
    after that leaves the journal (interrupted_open): the same call can be repeated."""
    manifest, skipped_outputs, changed = _validate(data_dir, name)
    saved = os.path.join(_revision_folder(data_dir, name), "files")
    files = {rel: entry for rel, entry in manifest["files"].items() if rel not in skipped_outputs}
    changed_clips = _lines_with(data_dir, changed, _path(saved, "chunks.json")) if changed and "chunks.json" in files else 0
    # CLAUDE CODE: After an interrupted open the working project is a mix, so its own
    # backup stays the one to go back to, whatever was saved since.
    backup = (interrupted_open(data_dir) or {}).get("backup") or backup
    _write_journal(data_dir, name, backup)

    for rel in (*COPIED_FILES, STATE_FILE):
        if rel not in files and (rel != STATE_FILE or manifest["state"] is None):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(data_dir, rel))
    for rel, entry in files.items():
        if not entry["link"]:
            os.makedirs(os.path.dirname(_path(data_dir, rel)), exist_ok=True)
            utils.atomic_copy(_path(saved, rel), _path(data_dir, rel))
    restored = _file_ids(data_dir, files)
    for folder in COPIED_DIRS:
        for rel in _files_under(data_dir, folder):
            if _file_id(_path(data_dir, rel)) not in restored:
                os.remove(_path(data_dir, rel))

    left_files = []
    for rel, entry in files.items():
        if entry["link"]:
            source, target = _path(saved, rel), _path(data_dir, rel)
            if not (os.path.exists(target) and os.path.samefile(source, target)):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                try:
                    _link_into_place(source, target)
                except OSError:
                    # CLAUDE CODE: A player or browser can hold an export for hours, and
                    # it can be made again from the clips, so it does not stop the open.
                    if not _is_export(rel):
                        raise
                    left_files.append(rel)
    left_files += _remove_other_audio(data_dir, files)

    if manifest["state"] is not None:
        state = dict(manifest["state"])
        book = state.get("input_file_path")
        # CLAUDE CODE: A book outside the data root (manifest "outside") keeps the path it had.
        if book and _project_rel(data_dir, book) == book:
            state["input_file_path"] = os.path.abspath(_path(data_dir, book))
        utils.atomic_json_write(state, os.path.join(data_dir, STATE_FILE))
    config_damaged = CONFIG_COPY in manifest["damaged"]
    if manifest["config"] and not config_damaged:
        utils.atomic_copy(os.path.join(os.path.dirname(saved), CONFIG_COPY), config_file)
    os.remove(os.path.join(data_dir, OPEN_JOURNAL))
    return {**manifest, "left_files": left_files, "skipped_outputs": skipped_outputs,
            "config_damaged": config_damaged, "changed_clips": changed_clips}


def _lines_with(data_dir, clips, chunks_path):
    """How many of the lines in this chunks.json have one of these clips."""
    keys = {os.path.normcase(rel) for rel in clips}
    chunks = utils.read_json_list(chunks_path)
    return sum(os.path.normcase(_project_rel(data_dir, str(chunk["audio_path"])) or "") in keys
               for chunk in chunks if isinstance(chunk, dict) and chunk.get("audio_path"))


def _link_temp_path(dest: str, *, short: bool = False) -> str:
    """Temporary sibling path for replacing `dest` by hard link, bounded to _NAME_MAX_BYTES."""
    suffix = f".tmp-{uuid.uuid4().hex}"
    parent, name = os.path.dirname(dest), os.path.basename(dest)
    if short:
        return os.path.join(parent, f"link{suffix}")
    candidate = f"{name}{suffix}"
    if _fits_name_limit(candidate):
        return os.path.join(parent, candidate)
    budget = _NAME_MAX_BYTES - len(suffix)
    prefix = _truncate_utf8(name, budget).rstrip(" .") or "link"
    if _is_windows_reserved(prefix):
        prefix = f"_{_truncate_utf8(prefix, budget - 1)}".rstrip(" .")
    return os.path.join(parent, f"{prefix}{suffix}")


def _link_into_place(src: str, dest: str) -> None:
    """Make `dest` a hard link to `src`, replacing the file there in one step."""
    temp = _link_temp_path(dest)
    try:
        os.link(src, temp)
    except OSError as e:
        too_long = e.errno == errno.ENAMETOOLONG or (
            os.name == "nt" and e.errno in (errno.ENOENT, errno.EINVAL) and os.path.exists(src))
        if not too_long:
            raise
        temp = _link_temp_path(dest, short=True)
        os.link(src, temp)
    try:
        utils.replace_with_retries(temp, dest, _RETRIES)
    finally:
        with contextlib.suppress(OSError):
            os.remove(temp)


def _file_id(path):
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino


def _file_ids(data_dir, files):
    """The identities of the working files named by `files`. CLAUDE CODE: Files are compared
    by identity, not by name: a name may be listed in another case or Unicode form than the
    project's files write it, and a restored clip must never be taken for a leftover."""
    paths = [_path(data_dir, rel) for rel in files]
    return {_file_id(path) for path in paths if os.path.exists(path)}


def _remove_other_audio(data_dir, files):
    """Delete the working clips and exports that are not in `files`; returns those in use."""
    kept = _file_ids(data_dir, files)
    left = []
    for rel in [*_working_clips(data_dir), *exports.finished_files(data_dir)]:
        path = _path(data_dir, rel)
        try:
            if os.path.isfile(path) and _file_id(path) not in kept:
                os.remove(path)
        except OSError:
            left.append(rel)
    return left
