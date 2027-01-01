"""Which lines the last speaker check gave another speaker (GET /api/script/review_changes)."""
import collections

from script_check import words
from speaker_checks import _align
from utils import get_speaker


def changed_speakers(before: list[dict], after: list[dict], now: list[dict]) -> dict[str, str]:
    """{uid: the label before} of the lines `now` (the rows of chunks.json) that the check gave another speaker and
    that still have it. `before` are the lines that the check started from, `after` the script that it wrote. A line
    had before and after the check the label of most of its words: the words of the three are aligned, since the check
    and the Editor split and join lines."""
    owners, line_words = [], []
    for index, row in enumerate(now):
        for word in words(row.get("text")):
            owners.append(index)
            line_words.append(word)

    def labels(lines):
        book_words, speakers = [], []
        for line in lines:
            for word in words(line.get("text")):
                book_words.append(word)
                speakers.append(get_speaker(line))
        counts = collections.defaultdict(collections.Counter)
        for i, j in _align(book_words, line_words).items():
            counts[owners[i]][speakers[j]] += 1
        return {index: found.most_common(1)[0][0] for index, found in counts.items()}

    was, became = labels(before), labels(after)
    return {row["uid"]: was[index] for index, row in enumerate(now)
            if index in was and index in became and was[index] != became[index] and get_speaker(row) == became[index]}
