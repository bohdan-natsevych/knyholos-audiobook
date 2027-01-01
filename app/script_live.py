"""The script while it is made, as GET /api/script/live gives it: what the script run has written so far of the
character guide (character_guide.json) and of the lines (script_progress.json) of the project's book. Reads only."""
import hashlib
import json
import os

import failed_parts
from utils import ProjectFileError, project_book, read_json_object

ROWS_PER_REPLY = 400

_kept = {}      # path -> ((size, time), content)


def _read(path: str) -> dict:
    """The object in the file at `path`, {} without the file. Kept until its size or time changes; a file that is being
    replaced, or is damaged, gives what it had last."""
    known, content = _kept.get(path, (None, {}))
    try:
        stat = os.stat(path)
        key = stat.st_size, stat.st_mtime_ns
        if key != known:
            content = read_json_object(path)
            _kept[path] = key, content
    except FileNotFoundError:
        _kept.pop(path, None)
        return {}
    except (OSError, ProjectFileError):
        pass
    return content


def _digest(rows: list) -> str:
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def read(root: str, job, run: str, since: int) -> dict:
    """The reply of GET /api/script/live. `job`: the script job that runs, else None. The caller has the first `since`
    rows, which it knows as `run`: it gets the rows behind them, or all from the first one when those are others now."""
    book = project_book(root)
    source_id = book[1] if book else None

    def of_this_book(name):
        content = _read(os.path.join(root, name))
        return content if source_id and content.get("source_id") == source_id else {}

    guide = of_this_book("character_guide.json")
    progress = of_this_book(failed_parts.CHECKPOINT)
    if progress.get("script_written"):      # it only holds what a retry of failed parts needs
        progress = {}
    rows = [{key: entry.get(key) or "" for key in ("speaker", "text", "instruct")}
            for entry in progress.get("entries") or [] if isinstance(entry, dict) and entry.get("text")]
    if not (0 <= since <= len(rows) and run == _digest(rows[:since])):
        since = 0
    sent = rows[since:since + ROWS_PER_REPLY]

    stage, passage = None, None
    if job:
        reported = job.progress or {}
        stage = reported["step"] if reported.get("step") in ("guide", "lines") else "guide"
        passage = reported.get("book")
    return {
        "stage": stage,
        "book": passage,
        "guide": {"done": guide.get("sections_done", 0), "total": guide.get("total_sections", 0),
                  "characters": [entry["label"] for entry in guide.get("guide") or []
                                 if isinstance(entry, dict) and entry.get("label")]},
        "parts": {"done": progress.get("completed_items", 0), "total": progress.get("total_items", 0)},
        "lines": {"run": _digest(rows[:since + len(sent)]), "since": since, "total": len(rows), "rows": sent},
    }
