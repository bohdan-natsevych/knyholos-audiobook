"""The parts of a script that the LLM could not script (entries marked "fallback"): where they stand in the
script and in the lines of chunks.json, and how the answers of a retry get there.

A retry (generate_script) reads the script and the rows but writes only its checkpoint. The app, which writes
the rows as well, puts the answers into both (ProjectManager.put_retried_parts).
"""
import hashlib
import json
import math
import os
from collections import defaultdict
from typing import NamedTuple

from text_integrity import lost_its_speaker
from utils import get_speaker, read_json, read_json_list

# CLAUDE CODE: The script checkpoint. It has the "entries" of a script that is not finished. That of a finished
# script with failed parts has "fingerprint", "source_id", "stats" and "script_written": true, and while answers wait
#   "script": the digest of the script they are for,
#   "retried": [{"entries": [first, end], "chars": [start, end], "rows": [state of each row] or null,
#                "lines": [the entries that replace this Part]}].
CHECKPOINT = "script_progress.json"
QUOTED_CHARS = 60
# CLAUDE CODE: How much text on each side of a part tells it from another one with the same words, in characters.
REACH = 3000
EDITED = "edited since the script was written"
NOT_TOLD_APART = "the app cannot tell it from another part of the script with the same words"


class Part(NamedTuple):
    """Consecutive lines without their speaker: the characters `chars` (start, end) of the script's entries
    `entries` (first, end), all of them marked, and the `rows` of chunks.json (first, end), None without rows.
    Characters are counted without spaces, since rows join and split the entries' text at spaces."""
    entries: tuple[int, int]
    chars: tuple[int, int]
    rows: tuple[int, int] | None


def finished_checkpoint(path: str) -> dict | None:
    """The checkpoint of a finished script that had failed parts; None for any other and without one."""
    try:
        checkpoint = read_json(path)
    except (FileNotFoundError, ValueError):
        return None
    return checkpoint if isinstance(checkpoint, dict) and checkpoint.get("script_written") else None


def script_and_rows(root_dir: str) -> tuple[list[dict], list[dict]]:
    """The entries of the project's script and the rows of chunks.json, each [] without its file."""
    paths = (os.path.join(root_dir, name) for name in ("annotated_script.json", "chunks.json"))
    return tuple(read_json_list(path) if os.path.exists(path) else [] for path in paths)


def digest(script: list[dict]) -> str:
    return hashlib.sha256(json.dumps(script, sort_keys=True).encode("ascii")).hexdigest()


def _compact(line):
    return "".join((line.get("text") or "").split())


def groups(lines: list[dict], wanted, first: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    """(first, end) of each group of consecutive lines that are `wanted`; a scene break ends a group."""
    found = []
    for k in range(first, len(lines) if end is None else end):
        if wanted(lines[k]):
            if found and found[-1][1] == k and not lines[k - 1].get("scene_break_after"):
                found[-1] = (found[-1][0], k + 1)
            else:
                found.append((k, k + 1))
    return found


def _content(lines):
    """What marked entries and the rows made from them have in common; None for rows with one that was made
    from no entry (added by the user)."""
    sources, texts, pauses = set(), [], []
    for line in lines:
        source, instruct = line.get("src"), line.get("instruct") or ""
        if source is None:
            return None
        sources.update([source] if isinstance(source, int) else source)
        if texts and texts[-1][0] == instruct:
            texts[-1][1].append(_compact(line))
        else:
            texts.append((instruct, [_compact(line)]))
        if line.get("pause_after") is not None:
            pauses.append(line["pause_after"])
    return frozenset(sources), tuple((instruct, "".join(parts)) for instruct, parts in texts), tuple(pauses)


def _neighbours(lines, first, end):
    """The texts before and behind the lines from `first` to `end`, nearest first and those before written
    backwards, until they have more than REACH characters. A line break stands for the end of the lines."""
    sides = []
    for places, direction in ((range(first - 1, -1, -1), -1), (range(end, len(lines)), 1)):
        texts, length = [], 0
        for k in places:
            if length > REACH:
                break
            texts.append(_compact(lines[k])[::direction])
            length += len(texts[-1])
        else:
            texts.append("\n")
        sides.append([text for text in texts if text])
    return sides


def _shared(texts, others):
    """How many of the `texts` the text of the `others` starts with; both are a side of _neighbours."""
    joined, count, position = "".join(others), 0, 0
    for text in texts:
        if position + len(text) > REACH or not joined.startswith(text, position):
            break
        count, position = count + 1, position + len(text)
    return count


def _by_neighbours(script, entries, rows, same):
    """{run of `same`, rows with the same content: the one of `entries` with that content that they were made
    from}: the only one that has the most lines in common with them on each side. None without one, or when it
    is that of other rows too."""
    around = [_neighbours(script, *run) for run in entries]
    found = []
    for run in same:
        # CLAUDE CODE: Per side, how many lines each of the entries has in common with the run.
        before, behind = zip(*(map(_shared, _neighbours(rows, *run), sides) for sides in around))
        best = [k for k in range(len(entries)) if before[k] == max(before) and behind[k] == max(behind)]
        found.append(best[0] if len(best) == 1 else None)
    return {run: entries[k] if k is not None and found.count(k) == 1 else None for run, k in zip(same, found)}


def _paired(script, runs, rows):
    """({(first, end) of marked rows: that of the entries they were made from}, {(first, end) of other marked
    rows: why their entries are not known}); `runs` are those of all marked entries."""
    of_script, of_rows, pairs, unknown = defaultdict(list), defaultdict(list), {}, {}
    for run in runs:
        of_script[_content(script[slice(*run)])].append(run)
    for run in groups(rows, lambda row: row.get("fallback")):
        of_rows[_content(rows[slice(*run)])].append(run)
    for content, same in of_rows.items():
        entries = of_script.get(content, []) if content is not None else []
        if not entries:
            unknown.update(dict.fromkeys(same, EDITED))
        elif len(entries) == len(same):
            pairs.update(zip(same, entries))
        else:
            # CLAUDE CODE: One of the parts with these words was edited, so their order does not tell them apart.
            for run, found in _by_neighbours(script, entries, rows, same).items():
                if found:
                    pairs[run] = found
                else:
                    unknown[run] = NOT_TOLD_APART
    return pairs, unknown


def find(script: list[dict], rows: list[dict]) -> tuple[list[Part], list[tuple[int, int, str]]]:
    """(the parts that a retry may replace; (first, end, why) of the lost rows that it has to leave as they are:
    EDITED or NOT_TOLD_APART). `rows` are those of chunks.json, [] without any. A line that got a character or whose
    speaker the user kept is in neither."""
    runs = groups(script, lambda entry: entry.get("fallback"))
    lines, (pairs, unknown) = (rows, _paired(script, runs, rows)) if rows else (script, (dict(zip(runs, runs)), {}))
    parts, kept = [], []
    for first, end in sorted([*pairs, *unknown]):
        lost = groups(lines, lost_its_speaker, first, end)
        if (first, end) in unknown:
            kept += [(*run, unknown[first, end]) for run in lost]
            continue
        starts = [0]
        for line in lines[first:end]:
            starts.append(starts[-1] + len(_compact(line)))
        parts += [Part(pairs[first, end], (starts[a - first], starts[b - first]), (a, b) if rows else None)
                  for a, b in lost]
    return parts, kept


def cut(entries: list[dict], start: int, end: float = math.inf) -> list[dict]:
    """The characters from `start` to `end` of the entries (see Part.chars), as entries."""
    pieces, position = [], 0
    for entry in entries:
        text = entry.get("text", "")
        places = [k for k, char in enumerate(text) if not char.isspace()]
        first, last = max(start - position, 0), min(end - position, len(places))
        if first < last:
            pieces.append({**entry, "text": text[places[first]:places[last - 1] + 1]})
        position += len(places)
    return pieces


def row_state(row: dict) -> list:
    """The uid of a row and what a user can change in it."""
    return [row.get("uid"), get_speaker(row), row.get("text"), row.get("instruct"), row.get("pause_after"),
            bool(row.get("speaker_ok"))]


def result(part: Part, rows: list[dict], lines: list[dict]) -> dict:
    """What the checkpoint keeps of a part that `lines` replace."""
    return {"entries": list(part.entries), "chars": list(part.chars), "lines": lines,
            "rows": [row_state(row) for row in rows[slice(*part.rows)]] if part.rows else None}


def with_rows(results: list[dict], script: list[dict], rows: list[dict]) -> list[dict]:
    """The results of a retry that found no rows, with the `rows` that were built from `script` since."""
    parts = {(part.entries, part.chars): part for part in find(script, rows)[0]}
    places = [parts.get((tuple(r["entries"]), tuple(r["chars"]))) for r in results]
    return [result(part, rows, r["lines"]) if part else r for part, r in zip(places, results)]


def put_into_script(script: list[dict], results: list[dict]) -> list[dict]:
    """`script` with the lines of `results` in place of their parts."""
    by_entries = defaultdict(list)
    for r in results:
        by_entries[tuple(r["entries"])].append(r)
    script = list(script)
    for (first, end), same in sorted(by_entries.items(), reverse=True):
        old, new, position = script[first:end], [], 0
        for r in sorted(same, key=lambda r: r["chars"]):
            new += cut(old, position, r["chars"][0]) + r["lines"]
            position = r["chars"][1]
        script[first:end] = new + cut(old, position)
    return script


def quoted(lines: list[dict]) -> str:
    """How the text of the lines starts, for a message."""
    text = " ".join(" ".join(line.get("text") or "" for line in lines).split())
    return f"«{text if len(text) <= QUOTED_CHARS else text[:QUOTED_CHARS].rstrip() + '…'}»"


def place(rows: list[dict], first: int, end: int) -> str:
    """The rows from `first` to `end` for a message: their numbers on the page and how their text starts."""
    return f"{f'line {end}' if end - first == 1 else f'lines {first + 1}-{end}'} ({quoted(rows[first:end])})"
