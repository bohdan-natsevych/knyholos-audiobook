"""compare.py ROOT EXPECTED [--json FILE]: the lines of a data root against the expected file of its book.

ROOT is a data root; the lines are those that the app reads (chunks.json, else annotated_script.json), with the aliases of
voice_config.json followed. EXPECTED is [{"speaker", "text", "also": [speakers]}] in book order; "also" (optional) names the
speakers that count as right too where the book leaves the speaker open. Prints every word difference and every run of words
with another speaker, then the counts, and exits 1 on either.

A label of the script that is the name of an expected speaker (in any case) stands for that speaker only. Every other label
stands for the one expected speaker whose words it covers most among those that no such label has, each speaker for one label.
The narrator's label "NARRATOR" stands for the narrator only, unless the book has one speaker."""
import argparse
import json
import sys
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import routing  # noqa: E402
import script_check  # noqa: E402
import utils  # noqa: E402

NARRATOR = "NARRATOR"
_SHOWN = 90


def lines_of(root):
    """[(speaker, text, uid)] as utils.load_speaker_lines reads them, aliases followed. uid: None in annotated_script.json."""
    voices = utils.read_json_object(str(root / "voice_config.json"))
    for name, read in (("chunks.json", utils.read_lines), ("annotated_script.json", utils.read_json_list)):
        try:
            entries = read(str(root / name))
        except FileNotFoundError:
            continue
        if entries:
            break
    else:
        raise SystemExit(f"{root}: no lines in chunks.json or annotated_script.json")
    lines = []
    for entry in entries:
        speaker = utils.get_speaker(entry)
        try:
            speaker = routing.canonical_speaker(speaker, voices)
        except routing.RouteError:  # aliases in a circle: the label stays
            pass
        lines.append((speaker, str(entry.get("text") or ""), entry.get("uid")))
    return lines


def stands_for(votes, speakers):
    """{label: expected speaker} from {label: Counter of the expected speakers of its words}. First the labels that are the
    name of a speaker, then the pairs with the most words; a label without a speaker of its own has none."""
    named = named_speakers(votes, speakers)
    means, taken = {}, set()
    # Of two labels with one name in different cases, the one with more words of the speaker stands for it.
    for label in sorted(named, key=lambda label: (-votes[label][named[label]], label)):
        if named[label] not in taken:
            means[label] = named[label]
            taken.add(named[label])
    one_speaker = len(speakers) == 1
    for count, label, speaker in sorted(
            ((count, label, speaker) for label, found in votes.items() for speaker, count in found.items()),
            key=lambda vote: (-vote[0], vote[1], vote[2])):
        narrators = label.upper() == NARRATOR, speaker.upper() == NARRATOR
        if label not in named and label not in means and speaker not in taken and (one_speaker or narrators[0] == narrators[1]):
            means[label] = speaker
            taken.add(speaker)
    return means


def named_speakers(labels, speakers):
    """{label: expected speaker} of the labels that are a speaker's name."""
    names = {speaker.casefold(): speaker for speaker in speakers}
    return {label: names[label.casefold()] for label in labels if label.casefold() in names}


def compare(root, expected):
    book, truth, allowed = [], [], []
    for row in expected:
        words = script_check.words(row["text"])
        book += words
        truth += [row["speaker"]] * len(words)
        allowed += [{row["speaker"], *row.get("also", ())} if row.get("also") else set()] * len(words)
    lines = lines_of(Path(root))
    found, line_of = [], []
    for number, (_, text, _) in enumerate(lines):
        words = script_check.words(text)
        found += words
        line_of += [number] * len(words)

    def place(number):
        return {"line": number + 1, "uid": lines[number][2]}

    differences, matched = [], {}
    for tag, a1, a2, b1, b2 in SequenceMatcher(None, book, found, autojunk=False).get_opcodes():
        if tag == "equal":
            matched.update((a1 + k, line_of[b1 + k]) for k in range(a2 - a1))
        else:   # missing words are at the line of the word before them
            number = line_of[max(b1 - (b1 == b2), 0)] if line_of else 0
            differences.append({**place(number), "expected": " ".join(book[a1:a2]), "found": " ".join(found[b1:b2])})

    votes = defaultdict(Counter)
    for i, number in matched.items():
        votes[lines[number][0]][truth[i]] += 1
    means = stands_for(votes, set(truth))
    # What a label covers most, also a speaker that another label stands for: for the rows that the book leaves open.
    mostly = {label: count.most_common(1)[0][0] for label, count in votes.items()}
    mostly.update(named_speakers(votes, set(truth)))

    runs, previous = [], None
    for i in sorted(matched):
        number = matched[i]
        label = lines[number][0]
        if means.get(label) == truth[i] or allowed[i] & {label, means.get(label), mostly[label]}:
            previous = None
            continue
        key = (number, truth[i], label)
        if previous == (key, i - 1):
            runs[-1]["words"].append(book[i])
        else:
            runs.append({**place(number), "at": i, "expected": truth[i], "found": label, "words": [book[i]]})
        previous = (key, i)
    for run in runs:
        run["count"] = len(run["words"])
        run["words"] = " ".join(run["words"])[:_SHOWN]
    return {"words": len(book), "word_differences": differences, "speaker_runs": runs,
            "wrong_words": sum(run["count"] for run in runs), "wrong_runs": len(runs), "labels": means}


def report(result):
    for difference in result["word_differences"]:
        print(f"words   line {difference['line']} uid {difference['uid']}: expected \"{difference['expected'][:_SHOWN]}\", "
              f"found \"{difference['found'][:_SHOWN]}\"")
    for run in result["speaker_runs"]:
        print(f"speaker line {run['line']} uid {run['uid']}: expected {run['expected']}, found {run['found']}: {run['words']}")
    print(f"words {result['words']} | word differences {len(result['word_differences'])} | wrong words {result['wrong_words']} "
          f"| wrong runs {result['wrong_runs']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root")
    parser.add_argument("expected")
    parser.add_argument("--json", dest="json_file")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    result = compare(args.root, json.loads(Path(args.expected).read_text(encoding="utf-8")))
    report(result)
    if args.json_file:
        Path(args.json_file).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if result["word_differences"] or result["wrong_runs"] else 0


if __name__ == "__main__":
    sys.exit(main())
