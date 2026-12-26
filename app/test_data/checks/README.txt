Real clips for the clip check tests (test_pipeline_checks.py, ClipSampleTests).

Rendered by Fish Audio Drama 3 (audio.cpp server, seed 5) on 2026-12-25 from sentences written for the tests,
not taken from a book; saved here as 16 kHz 16-bit mono (resampled from 44.1 kHz).
The *_cut clips are the first 60% of the same clip, so their line ends early.

en_full.wav  "We reached the river after sunset and spent a long time looking for the boat."
en_cut.wav   the same clip cut after "...and spent a long time"
ru_full.wav  "Мы вышли к реке, когда солнце уже село, и долго искали лодку."
ru_cut.wav   the same clip cut after "Мы вышли к реке, когда солнце уже село,"

What whisper-large-v3-turbo (CPU, digits suppressed) hears in each, whole clip and last 20 s alike:
en_full  We reached the river after sunset and spent a long time looking for the boat.
en_cut   We reached the river after sunset and spent a long time
ru_full  Мы вышли к реке, когда солнце уже село, и долго искали лодку.
ru_cut   Мы вышли к реке, когда солнце уже село,
