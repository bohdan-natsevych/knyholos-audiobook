"""Tests of correct_speakers.py: which part of a line gets which speaker."""
import unittest

import correct_speakers


class PartsTests(unittest.TestCase):
    def test_a_line_is_cut_behind_the_punctuation_of_each_part(self):
        self.assertEqual(correct_speakers.parts_of("— Как? что? — закричали гости.", ["ГОСТИ", "ГОСТИ", None, None]),
                         [("ГОСТИ", "— Как? что?"), (None, "— закричали гости.")])
        self.assertEqual(correct_speakers.parts_of('"I see," he said. "What now?"', ["JIM", "JIM", None, None, "JIM", "JIM"]),
                         [("JIM", '"I see,"'), (None, "he said."), ("JIM", '"What now?"')])

    def test_words_without_a_space_between_them(self):
        self.assertEqual(correct_speakers.parts_of("yes—no", ["JIM", None]), [("JIM", "yes—"), (None, "no")])

    def test_only_lines_with_wrong_words_and_the_labels_of_the_script(self):
        chunks = [{"text": "I"}, {"text": "«Да», — сказал он"}, {"text": "— Нет"}]
        result = {"labels": {"ПАВЕЛ": "ТОМСКИЙ"}, "speaker_runs": [{"at": 1, "count": 1, "expected": "ТОМСКИЙ"},
                                                                  {"at": 4, "count": 1, "expected": "ГОСТИ"}]}
        self.assertEqual(correct_speakers.corrections(chunks, result), [
            (chunks[1], [("ПАВЕЛ", "«Да»,"), (None, "— сказал он")]), (chunks[2], [("ГОСТИ", "— Нет")])])


if __name__ == "__main__":
    unittest.main()
