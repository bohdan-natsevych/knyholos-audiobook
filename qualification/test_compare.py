"""compare.py on small scripts, and the committed books against their expected files."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "app")]

import compare  # noqa: E402

N = "NARRATOR"
STORY = [
    (N, "The door opened. "),
    ("JIM", "Where is your hair, Della? "),
    (N, "he asked. "),
    ("DELLA", "I sold it to buy you a chain for Christmas. "),
    (N, "She smiled."),
]


def rows(pairs, **extra):
    return [{"speaker": speaker, "text": text, **extra} for speaker, text in pairs]


class CompareTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, name, data):
        (self.root / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def run_compare(self, script, expected=None, voices=None, chunks=None):
        self.write("annotated_script.json", rows(script))
        if chunks is not None:
            self.write("chunks.json", [{"uid": f"u{i}", "speaker": s, "text": t} for i, (s, t) in enumerate(chunks)])
        if voices:
            self.write("voice_config.json", voices)
        expected = rows(STORY) if expected is None else expected
        self.write("expected.json", expected)
        out = self.root / "out.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = compare.main([str(self.root), str(self.root / "expected.json"), "--json", str(out)])
        return code, json.loads(out.read_text(encoding="utf-8"))

    def test_the_book_itself_passes(self):
        code, result = self.run_compare(STORY)
        self.assertEqual((0, [], 0, 0), (code, result["word_differences"], result["wrong_words"], result["wrong_runs"]))
        self.assertEqual(22, result["words"])

    def test_a_dropped_word(self):
        script = [*STORY]
        script[1] = ("JIM", "Where is your hair? ")
        code, result = self.run_compare(script)
        self.assertEqual(1, code)
        self.assertEqual([{"line": 2, "uid": None, "expected": "della", "found": ""}], result["word_differences"])
        self.assertEqual(0, result["wrong_words"])

    def test_a_changed_word_names_the_line_of_chunks_json(self):
        chunks = [*STORY]
        chunks[3] = ("DELLA", "I sold it to buy you a ring for Christmas. ")
        code, result = self.run_compare(STORY, chunks=chunks)
        self.assertEqual(1, code)
        self.assertEqual([{"line": 4, "uid": "u3", "expected": "chain", "found": "ring"}], result["word_differences"])

    def test_a_swapped_speaker(self):
        script = [*STORY]
        script[1] = ("DELLA", script[1][1])
        code, result = self.run_compare(script)
        self.assertEqual(1, code)
        self.assertEqual((5, 1), (result["wrong_words"], result["wrong_runs"]))
        self.assertEqual({"line": 2, "uid": None, "at": 3, "expected": "JIM", "found": "DELLA", "words": "where is your hair della",
                          "count": 5}, result["speaker_runs"][0])

    def test_a_label_by_another_name(self):
        script = [(s.replace("DELLA", "THE WIFE"), t) for s, t in STORY]
        code, result = self.run_compare(script)
        self.assertEqual(0, code)
        self.assertEqual("DELLA", result["labels"]["THE WIFE"])

    def test_an_alias_is_followed(self):
        script = [*STORY]
        script[3:4] = [("DELLA", "I sold it to buy you "), ("MRS YOUNG", "a chain for Christmas. ")]
        code, result = self.run_compare(script, voices={"MRS YOUNG": {"alias_of": "DELLA"}})
        self.assertEqual((0, 0), (code, result["wrong_words"]))

    def test_two_speakers_swapped_completely(self):
        other = {"JIM": "DELLA", "DELLA": "JIM"}
        code, result = self.run_compare([(other.get(s, s), t) for s, t in STORY])
        self.assertEqual((1, 15, 2), (code, result["wrong_words"], result["wrong_runs"]))
        self.assertEqual({"DELLA": "DELLA", "JIM": "JIM", N: N}, result["labels"])

    def test_a_name_of_a_speaker_stands_for_that_speaker_whatever_its_words(self):
        other = {"JIM": "Della", "DELLA": "THE WIFE"}
        code, result = self.run_compare([(other.get(s, s), t) for s, t in STORY])
        self.assertEqual((1, 15), (code, result["wrong_words"]))
        self.assertEqual({"Della": "DELLA", N: N}, result["labels"])

    def test_two_speakers_under_one_label(self):
        script = [(s.replace("JIM", "DELLA"), t) for s, t in STORY]
        code, result = self.run_compare(script)
        self.assertEqual(1, code)
        self.assertEqual((5, 1), (result["wrong_words"], result["wrong_runs"]))

    def test_one_speaker_under_two_labels(self):
        script = [*STORY]
        script[3:4] = [("DELLA", "I sold it to buy you "), ("DELL", "a chain for Christmas. ")]
        code, result = self.run_compare(script)
        self.assertEqual(1, code)
        self.assertEqual(("DELL", 4), (result["speaker_runs"][0]["found"], result["wrong_words"]))

    def test_narration_given_to_a_character(self):
        script = [*STORY]
        script[2] = ("JIM", script[2][1])
        code, result = self.run_compare(script)
        self.assertEqual((1, 2), (code, result["wrong_words"]))

    def test_the_narrator_label_stands_for_no_character(self):
        script = [(s.replace("JIM", N), t) for s, t in STORY]
        code, result = self.run_compare(script)
        self.assertEqual((1, 5), (code, result["wrong_words"]))

    def test_an_also_row(self):
        expected = rows(STORY)
        expected[1]["also"] = ["DELLA"]
        script = [*STORY]
        script[1] = ("DELLA", script[1][1])
        code, result = self.run_compare(script, expected=expected)
        self.assertEqual((0, 0), (code, result["wrong_words"]))
        script[1] = (N, script[1][1])    # no speaker that the row allows
        code, result = self.run_compare(script, expected=expected)
        self.assertEqual((1, 5), (code, result["wrong_words"]))

    def test_a_book_with_one_narrator(self):
        expected = [{"speaker": N, "text": "".join(t for _, t in STORY)}]
        code, result = self.run_compare([("Белкин", t) for _, t in STORY], expected=expected)
        self.assertEqual((0, 0), (code, result["wrong_words"]))
        script = [("Белкин", t) for _, t in STORY]
        script[1] = ("Other", script[1][1])
        code, result = self.run_compare(script, expected=expected)
        self.assertEqual((1, 5), (code, result["wrong_words"]))


class BookTests(unittest.TestCase):
    """Every committed expected file has the words of its book, each once."""

    def test_expected_files_are_the_books(self):
        import script_check
        import utils
        books = HERE / "books"
        for number in (1, 2, 3, 4):
            with self.subTest(book=number):
                expected = json.loads((HERE / "expected" / f"book{number}.json").read_text(encoding="utf-8"))
                found = next(path for path in books.iterdir() if path.name.startswith(f"book{number}"))
                if found.suffix == ".epub":
                    with tempfile.TemporaryDirectory() as data, mock.patch.dict(os.environ, {"ALEXANDRIA_DATA_DIR": data}):
                        import app
                        text = script_check.strip_markup("\n\n".join(t for _, t in app.epub_chapters(str(found))))
                else:
                    text = utils.read_book(str(found))
                self.assertEqual(script_check.words(text), script_check.words("\n".join(r["text"] for r in expected)))
                self.assertGreater(len(script_check.words(text)), 800)


if __name__ == "__main__":
    unittest.main()
