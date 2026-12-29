"""make_books.py --pikovaya DIR --magi FILE: writes books/ and expected/ from their sources (books/README.md).

DIR holds pikovaya_dama.txt and answer_key.json (production/evidence/n05_llm_selection/pikovaya_dama), FILE is the plain
text of Project Gutenberg ebook 7256. The same sources give the same bytes. Every expected file is checked to have the words
of its book."""
import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "app"))
import script_check  # noqa: E402
import utils  # noqa: E402

N = "NARRATOR"

# Words of the whole «Пиковая дама» that the book leaves open (evidence score_pd.py, key_notes.md): the speakers that
# count as right, too.
GUESTS = ["НАРУМОВ", "ОДИН ИЗ ГОСТЕЙ", "ТРЕТИЙ ГОСТЬ", "ГОСТИ", "СУРИН"]
OPEN = [(114, 131, GUESTS), (131, 134, GUESTS), (142, 167, GUESTS), (240, 243, GUESTS), (729, 730, GUESTS)]

# The speakers of the quotations in «The Gift of the Magi», in their order; None: the narrator's (a card, a sign, a word).
MAGI_QUOTES = [None] * 5 + ["DELLA", "MADAME SOFRONIE", "MADAME SOFRONIE", "MADAME SOFRONIE", "DELLA", "DELLA", "DELLA",
                            "DELLA", "DELLA", "DELLA", "JIM", "DELLA", "DELLA", "JIM", "DELLA", "DELLA", "DELLA", "JIM",
                            "JIM", "DELLA", "DELLA", "DELLA", "JIM", "JIM"]
EPUB_NAME = "book2 The Gift of the Magi é.epub"
DOCUMENT = "text/chapter one é.xhtml"

MIXED_HEADING = """The Reading Room

The library closed at six, but the lamp in the back room stayed lit long after the doors were locked. Vera sat at the long
table with a box of old letters that nobody had opened in forty years. The paper smelled of dust and apples.

"You will miss the last tram," said the caretaker from the doorway.

"Then I will walk," she answered without looking up. "Come and see this. Somebody copied a chapter of a novel by hand."

He put down his keys and bent over the page. The first line was written larger than the rest, in careful blue ink.

Глава вторая. Письмо

"I can't read that," he said. "What does it say?"

"It says that this is the second chapter, and that it is about a letter."

"And where is the first one?"

Vera turned the box over. A button, two tram tickets and a pressed leaf fell out, but no more paper. She counted the sheets
again, slowly, and then once more from the end.

"Perhaps it was never written," she said.

The caretaker shook his head, switched on the second lamp and drew up a chair beside her. It was going to be a long night.
"""


def cut(lines, first, until):
    """The lines of the book from the heading line `first` to the line before the heading line `until`."""
    start, end = lines.index(first), lines.index(until)
    return "\n".join(lines[start:end]).strip() + "\n"


def paragraphs(text):
    return [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]


def narrator_rows(text):
    return [{"speaker": N, "text": block} for block in paragraphs(text)]


def chapter_one_rows(book, key, chapter):
    """The spans of the answer key that are in `chapter`, a part of `book`, with their words cut out of the book."""
    words = script_check.words(book)
    assert len(words) == key["words"]["count"], (len(words), key["words"]["count"])
    spans = script_check.word_spans(book)
    start = len(script_check.words(book[:book.index(chapter.strip())]))
    end = start + len(script_check.words(chapter))
    assert words[start:end] == script_check.words(chapter)
    open_speakers = {i: names for a, b, names in OPEN for i in range(a, b)}

    def boundary(word):
        """Where the text of the row that begins with the word begins: behind what closes the line before."""
        gap_start = spans[word - 1][1] if word else 0
        gap = book[gap_start:spans[word][0]]
        space = re.search(r"\s", gap)
        return gap_start + (space.start() if space else len(gap))

    rows = []
    for span in key["spans"]:
        a, b = max(span["start"], start), min(span["end"], end)
        if a >= b:
            continue
        first = spans[a][0] if a == start else boundary(a)
        last = boundary(b) if b < end else spans[b - 1][1] + 1
        row = {"speaker": span["speaker"], "text": book[first:last].strip()}
        names = [name for name in open_speakers.get(a, []) if name != span["speaker"]]
        if names:
            assert all(open_speakers.get(i) == open_speakers[a] for i in range(a, b)), (a, b)
            row["also"] = names
        rows.append(row)
    return rows


def magi_story(path):
    text = Path(path).read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    story = text[text.index("One dollar and eighty-seven cents."):text.index("*** END OF THE PROJECT GUTENBERG")]
    return story.strip() + "\n"


def magi_rows(story):
    rows, quotes = [], 0

    def add(speaker, text):
        text = text.strip()
        if not text:
            return
        if rows and rows[-1]["speaker"] == speaker == N:
            rows[-1]["text"] += " " + text
        elif script_check.words(text):
            rows.append({"speaker": speaker, "text": text})

    for block in paragraphs(story):
        block, done = " ".join(block.split()), 0
        for quoted in re.finditer(r"“[^”]*”", block):
            speaker = MAGI_QUOTES[quotes]
            quotes += 1
            if speaker:
                add(N, block[done:quoted.start()])
                add(speaker, quoted.group())
                done = quoted.end()
        add(N, block[done:])
    assert quotes == len(MAGI_QUOTES), (quotes, len(MAGI_QUOTES))
    return rows


def write_epub(path, story):
    """A one-chapter EPUB with the same bytes for the same story: fixed times, nothing compressed."""
    body = "\n".join(f"<p>{escape(' '.join(block.split()))}</p>" for block in paragraphs(story))
    href = quote(DOCUMENT)
    files = {
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": '<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" '
                                  'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                                  'full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>\n',
        "content.opf": '<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
                       'unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                       '<dc:identifier id="id">qualification-magi</dc:identifier><dc:title>The Gift of the Magi</dc:title>'
                       '<dc:language>en</dc:language><meta property="dcterms:modified">2000-01-01T00:00:00Z</meta></metadata>'
                       f'<manifest><item id="one" href="{href}" media-type="application/xhtml+xml"/></manifest>'
                       '<spine><itemref idref="one"/></spine></package>\n',
        DOCUMENT: '<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml">'
                  f'<head><title>The Gift of the Magi</title></head><body>\n{body}\n</body></html>\n',
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        for name, content in files.items():
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, content.encode("utf-8"))


def write(path, text):
    path.write_bytes(text.encode("utf-8"))


def write_expected(number, rows, book_text):
    assert script_check.words("\n".join(row["text"] for row in rows)) == script_check.words(book_text), number
    write(HERE / "expected" / f"book{number}.json", json.dumps(rows, ensure_ascii=False, indent=1) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pikovaya", required=True, type=Path)
    parser.add_argument("--magi", required=True, type=Path)
    args = parser.parse_args()
    for folder in ("books", "expected"):
        (HERE / folder).mkdir(exist_ok=True)
    books = HERE / "books"

    book = utils.read_book(str(args.pikovaya / "pikovaya_dama.txt"))
    key = json.loads((args.pikovaya / "answer_key.json").read_text(encoding="utf-8"))
    lines = [line.strip() for line in book.split("\n")]
    one = cut(lines, "I", "II")
    write(books / "book1_pikovaya_dama_ch1.txt", one)
    # The answer key counts the words of the whole book: cut the rows out of the stripped lines.
    write_expected(1, chapter_one_rows("\n".join(lines), key, one), one)

    three = "# " + cut(lines, "III", "IV")
    write(books / "book3_pikovaya_dama_ch3.md", three)
    write_expected(3, narrator_rows(three.removeprefix("# ")), three)

    story = magi_story(args.magi)
    write_epub(books / EPUB_NAME, story)
    write_expected(2, magi_rows(story), story)
    write(books / "book4_gift_of_the_magi.txt", story)
    write_expected(4, narrator_rows(story), story)
    write(books / "mixed_heading.txt", MIXED_HEADING)

    for path in sorted(books.iterdir()):
        if path.name != "README.md":
            print(hashlib.sha256(path.read_bytes()).hexdigest(), len(script_check.words(utils.read_book(str(path)))
                  if path.suffix != ".epub" else script_check.words(story)), path.name)


if __name__ == "__main__":
    main()
