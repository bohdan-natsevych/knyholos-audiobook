"""How far the script of the working project got: which language it was made for, whether it was reviewed and whether
the lines of chunks.json still say what it says. The script and review runs write what this reads. Loads nothing heavy: they
import it."""
import hashlib
import json
import os

from utils import ProjectFileError, get_speaker, read_json_object

SCRIPT_SOURCES = "script_sources.json"
# CLAUDE CODE: What the last review that wrote the script did not review: {"script_sha": script_digest of the script it
# wrote, "settings_sha", "ranges": [[start, end], ...] of its entries, none after a complete review}.
REVIEW_RESULT = "review_result.json"


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def script_digest(entries: list[dict]) -> str:
    return digest([{**entry, "speaker": get_speaker(entry)} for entry in entries])


def _read(root: str, name: str) -> dict:
    """The file, {} when there is none or it cannot be used: a run says so, or makes it again."""
    try:
        return read_json_object(os.path.join(root, name))
    except ProjectFileError:
        return {}


def script_source(root: str) -> tuple[str | None, str | None]:
    """The `language` setting that the script was made with and the source_id of its book, None where nobody knows."""
    sources = _read(root, SCRIPT_SOURCES)
    return sources.get("language"), sources.get("source_id")


def review_state(root: str, entries: list[dict]) -> str:
    """What the last review did with the script `entries`: "done", "partial" (parts of it were not reviewed) or "none",
    also when the script was changed since."""
    result = _read(root, REVIEW_RESULT)
    if not entries or result.get("script_sha") != script_digest(entries):
        return "none"
    return "partial" if result["ranges"] else "done"


def edited(rows: list[dict], grouped: list[dict]) -> bool:
    """Whether the `rows` of chunks.json say something else than `grouped`, the script's entries as lines: other words, speaker,
    direction or pause, or a speaker marked as fine. The same however the speech is divided into lines, which depends
    on settings and voices."""
    def spoken(lines):
        runs = []
        for line in lines:
            key = line["speaker"], line.get("instruct") or "", bool(line.get("heading"))
            if not runs or runs[-1][0] != key or runs[-1][2] is not None:
                runs.append([key, "", None])
            runs[-1][1] += "".join((line.get("text") or "").split())
            runs[-1][2] = line.get("pause_after")
        return [run for run in runs if run[1]]
    return any(row.get("speaker_ok") for row in rows) or spoken(rows) != spoken(grouped)
