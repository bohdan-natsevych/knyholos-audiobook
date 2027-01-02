# Results of the qualification

2026-12-28 and 2026-12-29, one PC. The details of each check are in [G1](G1.md), [G2](G2.md), [G3](G3.md), [G4](G4.md),
[G5](G5.md), [G6](G6.md), [install](install.md) and [russian_stories](russian_stories.md); how to run them is in
[../README.md](../README.md). "Passed" is what the automatic checks found.
Of the books only the uncertain lines were heard by a person ([G3](G3.md), [G4](G4.md)).

## Options that passed

Books: 1 «Пиковая дама» chapter I (Russian, TXT), 2 "The Gift of the Magi" (English, EPUB), 3 «Пиковая дама» chapter III
(Russian, Markdown, one narrator), 4 "The Gift of the Magi" (English, TXT, one narrator).

| Option | Run with the real models | Checks |
|---|---|---|
| Russian; English | books 1, 3; books 2, 4 | G3, G4 |
| One narrator; a voice for each character | books 3, 4; books 1, 2 | G3, G4 |
| Drama 3 | book 1, three more Russian stories, a short Russian and a short English text with one narrator | G2, G4, G5, [install](install.md), [russian_stories](russian_stories.md) |
| Qwen3-TTS Base | books 2, 3 and one English line | G2, G3, G4, G5 |
| Voices from personas | books 1, 2, three more Russian stories | G4, [russian_stories](russian_stories.md) |
| A supplied reference clip | one speaker of book 2 (Qwen); a line in G2 with each engine | G2, G4 |
| A voice designed once | book 3 (Qwen) | G3 |
| A Qwen preset, all 9 | one sentence each in both languages; book 4 (Aiden) | G3 |
| Review: none | books 3, 4 (one narrator has no review); multi-voice with fake servers | G3, G5 |
| Review: ordinary; contextual | book 2; book 1 | G4 |
| TXT; Markdown; EPUB | books 1, 4; book 3; book 2 | G3, G4 |
| MP3, M4B | all four books | G6 |
| Audacity zip | all four books, compared with the lines; not opened in Audacity | G6 |
| Fresh install from a clean folder | a Russian story with several voices, stopped and resumed | [install](install.md) |
| State, settings, cancel, kill and resume | fake servers; kills during a render with the real engines | G1, G2, G5 |

## The new page

2027-01-02: the browser tests of `web/e2e` with the fake model servers of `harness.py`, in Chromium on Linux without a graphics
card. They press the buttons of the page; the app behind it, the exports and ffmpeg are the real ones.

| Part | What was run | Result |
|---|---|---|
| The whole way | book 1 from Book to the M4B in the audiobook folder, with lines to check and a preview | passed |
| Interrupted work | pause and go on with a recording, stop and go on with a script and with the voices, an interrupted open | passed |
| Changes meanwhile | another speaker for a line while it is recorded | passed: the line is recorded again with the rest |
| 5,000 lines | Recording during a render with changing lines | no task over 200 ms |
| 5,000 lines, nothing runs | 10 s without an entry or a sound | nothing drawn; less than 2 % of one processor core |

Not run yet: book 1 from Book to the M4B on this page with the real models, where Knyholos opens and closes them by itself.

## Removed

Nothing: no option of `config_store.CAPABILITIES` failed. Never offered, so not tested: other languages, the external TTS server,
LoRA and its tools, voices designed anew for every line, AMD, Apple, CPU only. Not tested: Pinokio, Google Colab, Docker, Linux,
other GPUs and LLMs, voice design with PyTorch.

## Speaker corrections

The words of the script were those of the book. The LLM gave some words to the wrong speaker; they were corrected in the Editor
before the render ([G4](G4.md)). The app's text check does not see speakers. In three more stories 9 of 293 lines were wrong and
left so ([russian_stories](russian_stories.md)).

| Book | Wrong words | Corrections |
|---|---|---|
| 1 | 14 runs, 97 of 926 words (10.5 %) | 14 speakers given, 1 line split |
| 2 | 2 runs, 42 of 2,117 words (2.0 %) | 2 speakers given, 2 lines split |

## Versions that were tested

Not pinned and not required: what was on the PC.

Windows 11, RTX 3060 12 GB (driver 621.47), 48 GB of RAM. Python 3.12.16, PyTorch 2.7.0+cu128, transformers 4.57.3,
qwen-tts 0.1.1, FastAPI 0.128.0, soundfile 0.13.1, ffmpeg 9.1. llama.cpp b13559 with Qwen4-35B-A3B (Unsloth UD-Q4_K_M);
audio.cpp v0.9.8 with Drama 3 (Q4_K_S) and Qwen3-TTS 1.7B VoiceDesign (bf16); Qwen3-TTS 1.7B Base and CustomVoice in the app;
Whisper large-v3-turbo on the CPU.

Since 2026-12-30 TinyASR hears the clips in place of Whisper (model `en-ru-uk`, wasmtime 51.0.0, soxr 1.1.0). Run again with it: G1,
G2 and G5 with fake servers, G6 without the four books, and 601 clips with the real TinyASR
([G6](G6.md#the-clip-check-with-tinyasr)). Not run again: the books, and the parts of G2 and G5 with real engines.

## Limits found

1. The clip check hears words only. Loud distortion mostly passes, a repeated ending sometimes ([G6](G6.md#the-clip-check-with-tinyasr)).
2. The books are short (900 to 2,100 words). A long book was not rendered.
3. Voices designed with a speaker's excited lines can be too high for their description ([russian_stories](russian_stories.md)).
4. An upload of another book keeps the M4B cover of the one before (read in the code, not run; [G1](G1.md)).

## Open points for the user

1. Listen to the four books as a whole (names, stress, one voice per speaker), the new chapter headings and the 18 preset
   auditions.
2. Import one Audacity zip into Audacity.
3. Decide: should a new book drop the M4B cover; keep or render again the three accepted clips that do not say all of their
   text (book 4 #5 and #7, book 2 #8); plan a check of the sound itself.
