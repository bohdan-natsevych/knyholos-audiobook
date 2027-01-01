import test_support  # noqa: F401  (first: points the data root at a temp folder)

import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

import speaker_names
from persona_stages import same_spelling_aliases
from speaker_names import NARRATOR_LABELS, label_text, name_matches, normalize_speaker_name, same_spelling, similar_speakers


class PersonaNameTests(unittest.TestCase):
    def test_cyrillic_surname_resolves_to_original_roster_label(self):
        surname = "\u041e\u0440\u043b\u043e\u0432"
        full_name = "\u0421\u0435\u0440\u0433\u0435\u0439 " + surname
        self.assertEqual(name_matches(surname.upper(), ["NARRATOR", full_name]), [full_name])

    def test_distinct_names_are_not_aliases_because_of_shared_letters(self):
        anna = "\u0410\u043d\u043d\u0430"
        zhanna = "\u0416\u0430\u043d\u043d\u0430"
        self.assertEqual(name_matches(anna, [zhanna]), [])

    def test_honorifics_keep_people_apart(self):
        for one, other in (("MR. HOLMES", "MRS. HOLMES"), ("MR. JOHN HOLMES", "MRS. JOHN HOLMES"),
                           ("ГОСПОДИН ПЕТРОВ", "ГОСПОЖА ПЕТРОВА"), ("ГРАФ ОРЛОВ", "КНЯЗЬ ОРЛОВ")):
            for roster in ([one, other], [other, one]):
                for name in roster:
                    with self.subTest(name, roster=roster):
                        self.assertEqual(name_matches(name.title(), ["NARRATOR", *roster]), [name])
            self.assertEqual(name_matches(one, [other]), [])
            self.assertEqual(name_matches(other, [one]), [])
        # A title is no spare word: the name with it is not the label without it, and the name without it
        # only may be the label with it.
        for name, label in (("Mrs. Holmes", "HOLMES"), ("Dr. John Watson", "JOHN WATSON"),
                            ("Капитан Орлов", "ОРЛОВ")):
            with self.subTest(name):
                self.assertEqual((same_spelling(name, [label]), same_spelling(label, [name])), ([], []))
                self.assertEqual((name_matches(name, [label]), name_matches(label, [name])), ([], [name]))

    def test_a_full_name_goes_before_a_longer_one(self):
        self.assertEqual(name_matches("ann", ["MARY ANN", "ANN LEE", "ANN"]), ["ANN"])
        self.assertEqual(name_matches("ДЖАЯ Д’АРК", ["ДЖАЯ Д'АРК", "ДЖАЯ Д’АРК"]), ["ДЖАЯ Д’АРК"])
        self.assertEqual(name_matches("Mr.Holmes", ["MRS. HOLMES", "MR. HOLMES"]), ["MR. HOLMES"])
        self.assertEqual(name_matches("Орлов Сергей", ["ИВАН ОРЛОВ", "СЕРГЕЙ ОРЛОВ"]), ["СЕРГЕЙ ОРЛОВ"])

    def test_yo_and_ye_are_one_letter(self):
        self.assertEqual(same_spelling("Артем", ["АННА", "АРТЁМ"]), ["АРТЁМ"])
        self.assertEqual(name_matches("Артем", ["АРТЁМ ЛАПИН"]), ["АРТЁМ ЛАПИН"])
        self.assertEqual(similar_speakers(["АРТЁМ", "АРТЕМ"]), {"АРТЁМ": ["АРТЕМ"], "АРТЕМ": ["АРТЁМ"]})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(same_spelling_aliases(["АРТЁМ", "АРТЕМ"], ["АРТЁМ", "АРТЕМ"]), {"АРТЁМ": "АРТЕМ"})

    def test_the_voices_tab_compares_names_quickly(self):
        names = [f"ГОСТЬ {n}" for n in range(300)]
        with mock.patch.object(speaker_names, "normalize_speaker_name", wraps=normalize_speaker_name) as normalize:
            self.assertEqual(similar_speakers(["ГОСТЬ", *names]), {"ГОСТЬ": names})
        self.assertEqual(normalize.call_count, 301)
        loaded = subprocess.run([sys.executable, "-c", "import speaker_names, character_guide, sys; print(*sys.modules)"],
                                cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True, text=True,
                                check=True).stdout.split()
        self.assertEqual({"openai", "torch", "soundfile", "generate_personas"} & set(loaded), set())

    def test_ambiguous_match_is_reported_not_merged(self):
        for names, label in ((["MR. HOLMES", "HOLMES", "MRS. HOLMES"], "HOLMES"),
                             (["СЕРГЕЙ ОРЛОВ", "ОРЛОВ", "ИВАН ОРЛОВ"], "ОРЛОВ")):
            one, _, other = names
            with self.subTest(label):
                self.assertEqual(name_matches(label, [one, other]), [one, other])
                self.assertEqual(similar_speakers(names), {label: [one, other]})
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(same_spelling_aliases(names, names), {})
                self.assertEqual(out.getvalue().count("Check:"), 1)
                self.assertIn(f"Check: {label} may be {one} or {other}", out.getvalue())

    def test_the_teller_of_a_book_is_only_themselves(self):
        names = ["I", "WILLIAM I", "Я", "МАДАМ Я", "NARRATOR", "NARRATOR (OLD)"]
        self.assertEqual(similar_speakers(names), {})
        for label in ("I", "Я"):
            self.assertEqual(name_matches(label.lower(), names), [label])
            self.assertEqual(name_matches(label, [n for n in names if n != label]), [])

    def test_every_label_has_a_normalized_name(self):
        names = ["ОРЛОВ", "Я", "ЁЖ", "I", "KRRJ-1211", "???", "!!!"]
        self.assertEqual(len({normalize_speaker_name(name) for name in names} - {""}), len(names))
        self.assertEqual(name_matches("???", names[-2:]), ["???"])

    def test_label_text_strips_invisible_characters(self):
        for ch in ("\u00ad", "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"):
            with self.subTest(char=f"U+{ord(ch):04X}"):
                self.assertEqual(label_text(f"ЕКАТЕ{ch}РИНА"), "ЕКАТЕРИНА")
                self.assertEqual(label_text(f"{ch}ЕКАТЕРИНА{ch}"), "ЕКАТЕРИНА")
                self.assertEqual(label_text(f"NARRATOR{ch}"), "NARRATOR")
                self.assertIn(label_text(f"NARRATOR{ch}"), NARRATOR_LABELS)
                self.assertEqual(label_text(ch), "")
        self.assertEqual(label_text("  **ЕКАТЕ\u00adРИ\u200bНА**\ufeff  "), "ЕКАТЕРИНА")
        self.assertEqual(label_text("OLD\u2060_\u200bMAN"), "OLD MAN")
        self.assertEqual(label_text("\u00ad\u200b\u200c\u200d\u2060\ufeff"), "")
        self.assertEqual(label_text("***\u200b\ufeff***"), "")
        self.assertEqual(label_text(None), "")

    def test_invisible_characters_do_not_hide_narrator_or_punctuation_labels(self):
        names = ["NARRATOR\ufeff", "NARR\u00adATOR", "NARRATION\u200b", "NARRATIVE\u2060", "NARRATOR (OLD)"]
        self.assertEqual(similar_speakers(names), {})
        self.assertEqual(normalize_speaker_name("???\ufeff"), "???")
        self.assertEqual(same_spelling("???", ["???\ufeff"]), ["???\ufeff"])
        self.assertEqual(normalize_speaker_name("\u200b\ufeff"), "")
