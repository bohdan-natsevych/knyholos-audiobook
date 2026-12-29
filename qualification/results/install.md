# Fresh install, and a book made with it

Passed on 2026-12-29. App: `ec261a8` for the install and the short texts, `71f1b25` for the story. The PC of [README.md](README.md).

## Install

`notebook_run.py prepare` put the committed files into a clean folder; Steps 1 and 2 of the notebook made a new Python environment
there. The models were on the PC already and were only read, so their download was not tried.

| Check | Found |
|---|---|
| Step 2 | 516 s, "Installation complete.", CUDA available |
| Packages | those that the app names are the same; about 25 others are newer than on the PC until now (httpx 0.29.0, python-dateutil 4.0.0, scikit-learn 1.10.0) |
| Unit tests with it | 1,295 pass (those of the notebook on the committed one, not on the prepared copy) |
| `test_api.py` with it | 146 passed, 9 skipped (they need live models) |

Do not run the unit tests of a version before `68833e4` in a copy whose notebook names a models folder: they wrote dummy programs over
the servers in it. That happened in this run; the tests keep to their own folder now.

## A Russian story with several voices, stopped and resumed

«Хамелеон» by Chekhov (958 words, TXT, Wikisource), Drama 3, personas, contextual review, the notebook's Step 5.

| Check | Found |
|---|---|
| Text | the lines have every word of the book |
| Stop | the kernel was killed in the render, with 12 lines done; `stop_everything()` stopped the app and Drama 3; 352 MiB of the card in use after it |
| Resume | Steps 1, 3, 4 and 5 again: the 12 clips stayed, the other 61 lines were rendered |
| Clips | 72 of 73 passed; #65 `uncertain` («ихний приехали» heard as «их не приехали»), for the user to hear, so no final yet |
| Time | 33 minutes for 8.4 minutes of audio, the second start of the servers included |
| Speakers, read by hand | 5 of 73 lines wrong: #4 and #6 are Хрюкин's, not Очумелов's; #21 is Хрюкин's, not the narrator's; #37 belongs to somebody in the crowd, not to Хрюкин; in #31 the narrator also speaks the words of a voice from the crowd (likewise a few words of #52) |

## Drama 3 and Qwen with one narrator and a supplied voice

A Russian text of 6 chapters and an English one of 5, each with both engines; the headings are «Глава I», "CHAPTER II", "PART III" and
the like. All 44 lines were rendered and the four MP3s made.

| Engine | Number of the heading, by speech recognition |
|---|---|
| Drama 3 | right in 11 of 11 |
| Qwen Base | right in 8 of 11: «Глава I» is only «Глава», "Chapter XIX" is "Chapter Nine", "PART III" is "P.A. Tarty 3". The clip check does not hear lines of one or two words with Qwen |

Such headings are spoken as written; only a heading that is a numeral alone is put into words.
