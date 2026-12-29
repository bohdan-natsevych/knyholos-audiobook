"""correct_speakers.py URL ROOT EXPECTED: gives the words that compare.py finds with another speaker their expected one, through
the endpoints of the Editor, as a person would: a line that is wrong as a whole gets the speaker, one that is wrong in part
is split first. URL is the app that works on the data root ROOT. The label is the one that the script has for this speaker,
else the expected name. Prints every correction and their number; the lines must have every word of the book."""
import json
import sys
from pathlib import Path

import requests

import compare
import script_check     # of the app: compare.py makes it importable


def parts_of(text, targets):
    """[(target, text)]: `text` cut where the target of its words changes, at the first space behind the last word of the
    part. `targets` has one entry for each word; text without words stays with the part before it."""
    spans, cuts = script_check.word_spans(text), [0]
    for k in range(1, len(targets)):
        if targets[k] != targets[k - 1]:
            end, start = spans[k - 1][1], spans[k][0]
            space = next((at for at in range(end, start) if text[at].isspace()), start)
            cuts.append(space)
    changes = [0] + [k for k in range(1, len(targets)) if targets[k] != targets[k - 1]]
    return [(targets[k], text[a:b].strip()) for k, a, b in zip(changes, cuts, cuts[1:] + [len(text)])]


def corrections(chunks, result):
    """[(chunk, [(new label or None, text)])] of the lines that have words with another speaker."""
    label_of = {speaker: label for label, speaker in result["labels"].items()}
    wanted = {}
    for run in result["speaker_runs"]:
        wanted.update(dict.fromkeys(range(run["at"], run["at"] + run["count"]),
                                    label_of.get(run["expected"], run["expected"])))
    found, at = [], 0
    for chunk in chunks:
        count = len(script_check.words(chunk["text"]))
        targets = [wanted.get(i) for i in range(at, at + count)]
        at += count
        if any(targets):
            found.append((chunk, parts_of(chunk["text"], targets)))
    return found


def main(url, root, expected):
    sys.stdout.reconfigure(encoding="utf-8")

    def ask(method, path, **body):
        reply = requests.request(method, url + path, timeout=60, **({"json": body} if body else {}))
        reply.raise_for_status()
        return reply.json()
    chunks = ask("GET", "/api/chunks")
    result = compare.compare(root, json.loads(Path(expected).read_text(encoding="utf-8")))
    if result["word_differences"]:
        raise SystemExit("The lines do not have the words of the book: nothing is changed.")
    relabels = splits = 0
    for chunk, parts in corrections(chunks, result):
        uid, speaker = chunk["uid"], chunk["speaker"]
        for number, (label, text) in enumerate(parts):
            if number:
                ask("POST", f"/api/chunks/{uid}/insert")
                rows = ask("GET", "/api/chunks")
                uid = rows[[row["uid"] for row in rows].index(uid) + 1]["uid"]
                splits += 1
            ask("POST", f"/api/chunks/{uid}", speaker=label or speaker, text=text, instruct=chunk.get("instruct") or "")
            if label:
                relabels += 1
                print(f"line {chunk['id'] + 1}: {speaker} -> {label}: {text[:100]}")
    print(f"{relabels} speakers corrected, {splits} splits")


if __name__ == "__main__":
    main(*sys.argv[1:4])
