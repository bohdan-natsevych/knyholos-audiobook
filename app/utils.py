import contextlib
import hashlib
import http.client
import os
import json
import re
import shutil
import sys
import time
import tempfile
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit, urlunsplit

import paths


_URL_IN_TEXT_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>()]+")


def validate_http_url(value: str) -> str:
    """Return `value` stripped of outer spaces if it is an http/https URL with a host, else raise ValueError."""
    if not isinstance(value, str):
        raise ValueError("must be an http:// or https:// URL with a host")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("URL must not contain control characters")
    url = value.strip(" ")
    if not url or any(ch.isspace() for ch in url):
        raise ValueError("must be an http:// or https:// URL with a host")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError as e:
        raise ValueError("must be a valid http:// or https:// URL") from e
    if parts.scheme not in ("http", "https") or not host or port == 0 or "\\" in parts.netloc:
        raise ValueError("must be an http:// or https:// URL with a host")
    return url


def safe_http_url(url: str) -> str:
    """`url` without userinfo, query or fragment, preserving scheme, host (with IPv6 brackets), port and path."""
    try:
        parts = urlsplit(str(url).strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return "<invalid URL>"
    if parts.scheme not in ("http", "https") or not host or port == 0 or "\\" in parts.netloc:
        return "<invalid URL>"
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority = f"{authority}:{port}"
    return urlunsplit((parts.scheme, authority, parts.path, "", ""))


def safe_url_error(error, raw_url: str = "") -> str:
    """Exception reason/text with any embedded URL credentials, query or fragment stripped."""
    text = str(getattr(error, "reason", error))
    if raw_url:
        try:
            parts = urlsplit(raw_url)
        except ValueError:
            parts = None
        if parts is not None:
            if "@" in parts.netloc:
                userinfo = parts.netloc.rpartition("@")[0]
                for token in sorted({userinfo, unquote(userinfo)}, key=len, reverse=True):
                    if token:
                        text = text.replace(f"{token}@", "")
            for prefix, segment in (("?", parts.query), ("#", parts.fragment)):
                if segment:
                    for token in sorted({segment, unquote(segment)}, key=len, reverse=True):
                        if token:
                            text = text.replace(f"{prefix}{token}", "")
    return _URL_IN_TEXT_RE.sub(lambda match: safe_http_url(match.group(0)), text)


def _url_origin(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or port == 0 or "\\" in parts.netloc or "@" in parts.netloc:
        return None
    return parts.scheme, host, port if port is not None else (443 if parts.scheme == "https" else 80)


class _SafeHttpRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow only valid http/https redirects and strip Authorization on cross-origin redirects."""

    def http_error_302(self, req, fp, code, msg, headers):
        if "location" in headers:
            target = headers["location"]
        elif "uri" in headers:
            target = headers["uri"]
        else:
            target = None
        if target is not None:
            try:
                urlsplit(target)
            except ValueError:
                raise urllib.error.HTTPError(
                    target, code, f"{msg} - Redirection to invalid URL is not allowed", headers, fp
                ) from None
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_302
    if hasattr(urllib.request.HTTPRedirectHandler, "http_error_308"):
        http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        normalized = newurl.replace(" ", "%20")
        try:
            validate_http_url(normalized)
        except ValueError:
            raise urllib.error.HTTPError(
                newurl, code, f"{msg} - Redirection to invalid or non-HTTP URL is not allowed", headers, fp
            ) from None
        new_req = super().redirect_request(req, fp, code, msg, headers, normalized)
        if new_req is not None:
            origin, target = _url_origin(req.full_url), _url_origin(new_req.full_url)
            if origin is None or target is None or origin != target:
                for header_map in (new_req.headers, new_req.unredirected_hdrs):
                    for key in list(header_map):
                        if key.lower() == "authorization":
                            del header_map[key]
        return new_req


def http_opener() -> urllib.request.OpenerDirector:
    """Opener supporting only http/https (no file://, ftp://, data: handlers) with safe redirects."""
    opener = urllib.request.OpenerDirector()
    proxies = {
        scheme.lower(): target
        for scheme, target in urllib.request.getproxies().items()
        if scheme.lower() in ("http", "https")
    }
    handlers = [
        urllib.request.ProxyHandler(proxies),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        _SafeHttpRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ]
    if hasattr(http.client, "HTTPSConnection"):
        handlers.append(urllib.request.HTTPSHandler())
    for handler in handlers:
        opener.add_handler(handler)
    return opener


def is_gemini_model(model_name):
    # CLAUDE CODE: Gemini's OpenAI-compatible API rejects non-OpenAI sampling
    # fields (top_k, min_p, banned_tokens) in extra_body, even when zero.
    return "gemini" in str(model_name or "").lower()


def chat_request(client, **request):
    """The arguments of client.chat.completions.create for this request, without what the client's server rejects.
    OpenAI and Gemini know only the sampling fields of OpenAI's API; any other server gets the request as it is."""
    host = urlsplit(str(client.base_url)).hostname or ""
    openai = host == "api.openai.com" or host.endswith(".api.openai.com")     # the second: a region's, as eu.
    if "extra_body" in request and (openai or is_gemini_model(request["model"])):
        request["extra_body"] = {name: value for name, value in request["extra_body"].items()
                                 if name not in ("top_k", "min_p", "banned_tokens")}
    if openai:
        request["max_completion_tokens"] = request.pop("max_tokens")
        # CLAUDE CODE: The reasoning models (o1, o3-mini, gpt-5, gpt-5-mini...) take no sampling settings.
        if re.match(r"o\d|gpt-[5-9]", request["model"].lower()):
            for name in ("temperature", "top_p", "presence_penalty"):
                request.pop(name, None)
    return request


def file_sha256(path: str) -> str:
    """Hex SHA-256 of the file's bytes."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def source_id(path: str) -> str:
    """CLAUDE CODE: The id of a book source: equal files have equal ids, so it names a text, not a file name."""
    return file_sha256(path)[:16]


def project_book(root_dir: str) -> tuple[str, str] | None:
    """(absolute path, source_id) of the project's book; None without one (no readable
    state.json, or the book it names is gone)."""
    try:
        path = os.path.abspath(read_json(os.path.join(root_dir, "state.json"))["input_file_path"])
        return path, source_id(path)
    except (OSError, ValueError, TypeError, KeyError):
        return None


# CLAUDE CODE: UTF-8 punctuation that was read as CP1252 and saved again.
_MOJIBAKE = {
    "\u00e2\u20ac\u2122": "\u2019",   # right single quote
    "\u00e2\u20ac\u02dc": "\u2018",   # left single quote
    "\u00e2\u20ac\u0153": "\u201c",   # left double quote
    "\u00e2\u20ac\x9d": "\u201d",     # right double quote
    "\u00e2\u20ac?": "\u201d",         # the same, its last byte lost
    "\u00e2\u20ac\u201d": "\u2014",   # em dash
    "\u00e2\u20ac\u201c": "\u2013",   # en dash
    '\u00e2\u20ac"': "\u2013",         # a dash whose last byte became a plain quote
    "\u00e2\u20ac\u00a6": "\u2026",   # ellipsis
}


def without_thinking(text):
    """The reply `text` of an LLM without the thinking that some models write before the answer."""
    # GLM, DeepSeek, Qwen, etc. use different tags; one that is not closed goes up to the end.
    text = re.sub(r'<(think|thinking|reflection|reasoning)>[\s\S]*?</\1>', '', text)
    return re.sub(r'<think(?:ing)?>[\s\S]*$', '', text)


def read_book(path: str) -> str:
    """The text of a book as the script is made from it, its letters composed ("й" is one
    character, as the LLM writes it). Whatever is compared with the book must read it here."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for garbled, meant in _MOJIBAKE.items():
        text = text.replace(garbled, meant)
    return unicodedata.normalize("NFC", text)


def read_prompt_file(name: str, language: str, count: int) -> tuple[str, ...]:
    """The `count` prompts of prompts/<language>/<name>.txt, which '---SEPARATOR---' divides. Read on every
    call, so an edit of the file needs no restart."""
    path = os.path.join(paths.REPO_DIR, "prompts", language, f"{name}.txt")
    try:
        with open(path, encoding="utf-8") as f:
            prompts = tuple(part.strip() for part in f.read().split("---SEPARATOR---"))
    except (OSError, ValueError) as e:
        raise PromptFileError(path, f"The {language} prompts cannot be read from {path}: {e}") from e
    if len(prompts) != count:
        raise PromptFileError(
            path, f"{path} must have {count} prompts divided by '---SEPARATOR---', and has {len(prompts)}")
    return prompts


# CLAUDE CODE: What is lost with a damaged project file that the user deletes and the app makes again.
_LOST_WITH_FILE = {"text_check.json": "the approvals of text differences",
                   "exports.json": "the list of the exports, whose files stay in exports/ and can be made again",
                   "recognition_variants.json": "the hearings of identifiers confirmed for the book",
                   "character_guide.json": "the character guide, which the next script run builds again",
                   "persona_lines.json": "the compiled personas, which the next persona run makes again",
                   "persona_progress.json": "the compiled personas, which the next persona run makes again"}


class ProjectFileError(Exception):
    """A project file exists but its content cannot be used. `can_delete` is False for a file
    whose loss would cost the user more than its repair."""

    def __init__(self, path: str, reason: str, can_delete: bool = True):
        name = os.path.basename(path)
        lost = _LOST_WITH_FILE.get(name)
        super().__init__(f"{name} is unreadable ({reason}). It was left as it is: "
                         f"open a saved project, or fix {'or delete ' if can_delete or lost else ''}the file"
                         f"{f' (deleting it loses only {lost})' if lost else ''}.")
        self.path, self.reason = path, reason


class MissingBookError(ProjectFileError):
    """The project names no book, or one that is gone. `path` is state.json."""

    def __init__(self, path: str):
        Exception.__init__(self, "the book of this project is missing: upload it again")
        self.path = path


class PromptFileError(ProjectFileError):
    """A shipped prompt file is missing or its content cannot be used."""

    def __init__(self, path: str, message: str):
        Exception.__init__(self, message)
        self.path = path


def wait_while_in_use(read):
    """What read() returns. On Windows another process may hold a file for a moment, so a
    PermissionError is raised only when it lasts."""
    for wait in (0.05, 0.1, 0.2, 0.4, None):
        try:
            return read()
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def read_json(path):
    """The JSON in `path` (wait_while_in_use)."""
    def read():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return wait_while_in_use(read)


def read_json_list(path):
    """The list of objects a project file holds. Raises ProjectFileError when the file does not parse
    or holds something else, and OSError (missing, locked) as read_json does."""
    try:
        data = read_json(path)
    except ValueError as e:
        raise ProjectFileError(path, str(e)) from e
    if not isinstance(data, list):
        raise ProjectFileError(path, "not a list")
    return usable_entries(path, data)


def usable_entries(path, entries):
    """`entries`, the list that the project file at `path` holds. Raises ProjectFileError when one is no object."""
    for n, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ProjectFileError(path, f"entry {n} is not an object")
    return entries


def _of_the_wrong_kind(settings, names):
    """The first of these settings that has a value and no text, else None."""
    return next((name for name in names if not isinstance(settings.get(name), (str, type(None)))), None)


def usable_lines(path, lines):
    """`lines`, the objects that chunks.json at `path` holds. Raises ProjectFileError when a text of one is none, or
    its clip check is none that project.new_check makes: nobody can tell then whether its clip was verified."""
    for n, line in enumerate(lines, 1):
        if wrong := _of_the_wrong_kind(line, ("text", "instruct", "audio_path")):
            raise ProjectFileError(path, f'"{wrong}" of line {n} is not a text')
        check = line.get("check")
        if check and not (isinstance(check, dict) and {"take", "state"} <= check.keys()):
            raise ProjectFileError(path, f"unknown clip check data in line {n}")
    return lines


def read_lines(path):
    """The lines of chunks.json at `path`, raising as read_json_list and usable_lines do."""
    return usable_lines(path, read_json_list(path))


def read_json_object(path):
    """The object that a settings file (config.json, voice_config.json) holds; {} when there
    is no file. Raises ProjectFileError when it does not parse or holds something else, and
    OSError (locked) as read_json does.
    CLAUDE CODE: Nothing may be computed or saved from a damaged file as if it were empty:
    without the settings and voices every rendered line looks out of date, and a save would
    replace what can still be repaired."""
    try:
        data = read_json(path)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise ProjectFileError(path, str(e), can_delete=False) from e
    if not isinstance(data, dict):
        raise ProjectFileError(path, "not an object", can_delete=False)
    return data


def usable_voices(path, voices):
    """`voices`, the object that voice_config.json at `path` holds. Raises ProjectFileError when a voice is no object, or
    a setting of it that has to be a text is none."""
    for speaker, voice in voices.items():
        if not isinstance(voice, (dict, type(None))):
            raise ProjectFileError(path, f"the voice of {speaker} is not an object", can_delete=False)
        if wrong := _of_the_wrong_kind(voice or {}, ("type", "voice", "ref_audio", "ref_text", "character_style", "alias_of")):
            raise ProjectFileError(path, f'"{wrong}" of the voice of {speaker} is not a text', can_delete=False)
    return voices


def read_voices(path):
    """The voices of voice_config.json at `path`, raising as read_json_object and usable_voices do."""
    return usable_voices(path, read_json_object(path))


def read_config(path):
    """The content of config.json as read_json_object returns it. Each section it has is an
    object, or the file is damaged; the optional ones that were saved without a value (null)
    are left out."""
    config = read_json_object(path)
    for section in ("generation", "prompts"):
        if section in config and config[section] is None:
            del config[section]
    for section in ("llm", "tts", "generation", "prompts"):
        if not isinstance(config.get(section, {}), dict):
            raise ProjectFileError(path, f'"{section}" is not an object', can_delete=False)
    return config


# What a project without "narration" in state.json is.
MULTI_VOICE = {"mode": "multi", "narrator": "NARRATOR"}
ONE_NARRATOR = "This book has one narrator: convert it to a multi-voice book first."


def read_narration(root_dir):
    """How the project's script was made: {"mode": "single" (one narrator reads the whole book)
    or "multi", "narrator": the label of the narration in the script}, and for the lines of one narrator:
    "relabelled": the label that the Editor's lines have instead, "unreviewed": True from the conversion
    to a multi-voice book until a review has been through the whole script.
    Raises as read_json_object does."""
    path = os.path.join(root_dir, "state.json")
    narration = read_json_object(path).get("narration", MULTI_VOICE)
    if not (isinstance(narration, dict) and narration.get("mode") in ("single", "multi")
            and isinstance(narration.get("narrator"), str) and isinstance(narration.get("relabelled", ""), str)):
        raise ProjectFileError(path, '"narration" is not a narration mode with its narrator', can_delete=False)
    return dict(narration)


def save_narration(root_dir, mode, narrator, **more):
    """`more`: "relabelled" and "unreviewed" of read_narration."""
    path = os.path.join(root_dir, "state.json")
    atomic_json_write({**read_json_object(path), "narration": {"mode": mode, "narrator": narrator, **more}}, path)


def read_or_exit(read, *args):
    """read(*args) for a stage script: a file that cannot be used ends the script with exit code 1."""
    try:
        return read(*args)
    except (ProjectFileError, OSError) as e:
        print(f"Error: {e}")
        sys.exit(1)


def multi_voice_or_exit(root_dir):
    """read_narration for a stage script that is for books with several voices: it ends when the
    project has one narrator."""
    narration = read_or_exit(read_narration, root_dir)
    if narration["mode"] == "single":
        print(f"Error: {ONE_NARRATOR}")
        sys.exit(1)
    return narration


_WRITE_TEMP = re.compile(r"\.tmp_[a-z0-9_]{8}(\.\w+)?")      # of atomic_json_write and atomic_copy


def remove_write_leftovers(folder):
    """Delete the temporary files in `folder` that killed processes left. Call it while nothing writes there."""
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        if _WRITE_TEMP.fullmatch(name):
            _remove_quietly(os.path.join(folder, name))


def atomic_json_write(data, target_path, max_retries=5):
    """Atomically write JSON data using a temp file and os.replace.

    Includes retry logic with exponential backoff for Windows file locking
    (Access is denied / file in use errors).
    """
    directory = os.path.dirname(target_path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        replace_with_retries(tmp_path, target_path, max_retries)
    finally:
        _remove_quietly(tmp_path)


def atomic_copy(src_path, target_path, max_retries=5):
    """Copy src_path over target_path through a temp file and os.replace, so a
    reader of target_path never sees a partly written file."""
    directory = os.path.dirname(target_path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=os.path.splitext(target_path)[1], dir=directory)
    os.close(fd)
    try:
        shutil.copy2(src_path, tmp_path)
        replace_with_retries(tmp_path, target_path, max_retries)
    finally:
        _remove_quietly(tmp_path)


@contextlib.contextmanager
def file_lock(path, timeout=10):
    """Only one holder at a time, of all processes and threads, for a file that several of them read, change and
    write back. Raises TimeoutError. Not reentrant. The lock is a file in the temporary folder, and the system
    frees it when its process ends."""
    name = hashlib.sha256(os.path.normcase(os.path.realpath(path)).encode("utf-8")).hexdigest()[:16]
    with open(os.path.join(tempfile.gettempdir(), f"knyholos-{name}.lock"), "ab") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)    # the byte that is locked and unlocked

            def set_lock(on):
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def set_lock(on):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB if on else fcntl.LOCK_UN)
        deadline = time.monotonic() + timeout
        while True:
            try:
                set_lock(True)
                break
            except OSError as e:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{path} is in use by another process") from e
                time.sleep(0.02)
        try:
            yield
        finally:
            set_lock(False)


def lines_lock(chunks_path):
    """file_lock for who replaces or reads and writes the project's lines (chunks.json): the app
    (ProjectManager._chunks_lock) and the script and review processes at their end."""
    return file_lock(chunks_path, timeout=30)


def replace_with_retries(tmp_path, target_path, max_retries):
    """os.replace with exponential backoff for Windows file locks (Access is denied / file in use)."""
    _retry_while_in_use(lambda: os.replace(tmp_path, target_path), max_retries)


def remove_with_retries(path, max_retries=5):
    """os.remove as replace_with_retries does it: another program may read the file for a moment. A file that is not
    there is no error."""
    with contextlib.suppress(FileNotFoundError):
        _retry_while_in_use(lambda: os.remove(path), max_retries)


def clear_lines_or_exit(chunks_path):
    """Delete chunks.json, so that the Editor makes its lines from the new script: for a script or review process at its
    end, under lines_lock and before it writes anything. While another program keeps the file open, the process ends
    with exit code 1 and the old script keeps its lines."""
    if not os.path.exists(chunks_path):
        return
    try:
        remove_with_retries(chunks_path)
    except OSError as e:
        print(f"Error: chunks.json is in use by another program, so the new script is not written ({e}). "
              "Close what uses it and run again: a run with an LLM goes on from its checkpoint.")
        sys.exit(1)
    print("Cleared old chunks.json")


def _retry_while_in_use(action, max_retries):
    for attempt in range(max_retries):
        try:
            action()
            return
        except OSError as e:
            # CLAUDE CODE: The message is in the language of Windows; the codes are not.
            if attempt < max_retries - 1 and (
                e.errno == 5
                or getattr(e, "winerror", None) in (5, 32)
                or "Access is denied" in str(e)
                or "being used by another process" in str(e)
            ):
                time.sleep(0.05 * (2 ** attempt))
                continue
            raise


def _remove_quietly(path):
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


# CLAUDE CODE: On Russian books the LLM sometimes types a Cyrillic letter inside
# a Latin label (or the reverse), e.g. NARRATOR typed with a Cyrillic first
# letter. Such a label looks right but is a separate speaker with its own voice.
# A slipped letter can be a look-alike (Cyrillic Er for Latin P) or a same-sound
# one (Cyrillic En for Latin N), so both readings are tried against known labels.
# The Cyrillic strings are upper-case letters, position-matched to the Latin ones.
_CYR_LOOKALIKE = "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425\u0423"
_LAT_LOOKALIKE = "ABEKMHOPCTXY"
_CYR_SOUND = ("\u0410\u0411\u0412\u0413\u0414\u0415\u0417\u0418\u041a\u041b"
              "\u041c\u041d\u041e\u041f\u0420\u0421\u0422\u0423\u0424")
_LAT_SOUND = "ABVGDEZIKLMNOPRSTUF"
_MIXED_SCRIPT_CANDIDATES = {
    "latin": (str.maketrans(_CYR_SOUND, _LAT_SOUND), str.maketrans(_CYR_LOOKALIKE, _LAT_LOOKALIKE)),
    "cyrillic": (str.maketrans(_LAT_LOOKALIKE, _CYR_LOOKALIKE), str.maketrans(_LAT_SOUND, _CYR_SOUND)),
}


def _letter_scripts(label):
    latin = sum(1 for ch in label if "A" <= ch.upper() <= "Z")
    cyrillic = sum(1 for ch in label if "\u0400" <= ch <= "\u04ff")
    return latin, cyrillic


def is_mixed_script_label(label):
    latin, cyrillic = _letter_scripts(label or "")
    return bool(latin and cyrillic)


def fix_mixed_script_label(label, known_labels):
    """Return the known single-script label that `label` was meant to be.

    `label` is returned unchanged when it is not mixed-script or when no
    reading of it matches a label in `known_labels`.
    """
    latin, cyrillic = _letter_scripts(label or "")
    if not (latin and cyrillic):
        return label
    majority = "latin" if latin >= cyrillic else "cyrillic"
    for table in _MIXED_SCRIPT_CANDIDATES[majority]:
        candidate = label.upper().translate(table)
        if candidate in known_labels:
            return candidate
    return label


def fix_mixed_script_speakers(entries, extra_known_labels=()):
    """Rename mixed-script speaker labels in script entries in place.

    Known labels are NARRATOR, `extra_known_labels` and every single-script
    speaker already in `entries`. Returns {old_label: new_label} for the renames.
    """
    known = {"NARRATOR"} | set(extra_known_labels)
    known.update(e.get("speaker") for e in entries
                 if e.get("speaker") and not is_mixed_script_label(e.get("speaker")))
    renamed = {}
    for entry in entries:
        speaker = entry.get("speaker")
        if speaker and is_mixed_script_label(speaker):
            fixed = fix_mixed_script_label(speaker, known)
            if fixed != speaker:
                entry["speaker"] = fixed
                renamed[speaker] = fixed
    return renamed


def get_speaker(entry):
    """The speaker label of a script entry or an Editor row: its text without outer spaces, "" for none."""
    return str(entry.get("speaker") or entry.get("type") or "").strip()


def load_speaker_lines(root_dir):
    """[{"speaker", "text"}] of every script line: from chunks.json (the Editor's
    lines, with its relabels and edits) when it has lines, else from
    annotated_script.json; [] when neither does. Raises as read_lines does for
    a file that is there but cannot be read.

    Script generation and review delete chunks.json, so it is never older than
    annotated_script.json. Only speaker and text are returned, so a value derived
    from the lines stays the same while clips render.
    """
    for name, read in (("chunks.json", read_lines), ("annotated_script.json", read_json_list)):
        try:
            entries = read(os.path.join(root_dir, name))
        except FileNotFoundError:
            continue
        if entries:
            return [{"speaker": get_speaker(e), "text": str(e.get("text") or "")}
                    for e in entries if isinstance(e, dict)]
    return []


def audio_duration_seconds(path):
    import soundfile as sf
    return sf.info(path).duration
