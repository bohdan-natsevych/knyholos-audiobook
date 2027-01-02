# Qualification

Checks that the app does what this release says, on one PC. Results: [results/README.md](results/README.md).

| Here | What it is |
|---|---|
| `books/`, `expected/` | the test books and, for books 1 and 2, the words and speakers that a script must have |
| `choices/`, `steps/`, `voices/` | what to make per book, the steps that read it (`choice.py` runs it), two supplied reference clips |
| `harness.py`, `fake_hearing/` | apps on scratch data roots with fake model servers |
| `notebook_run.py` | runs the cells of the local notebook (Steps 1 to 4) and the stages of a choice on a copy of the committed tree |
| `compare.py`, `correct_speakers.py` | the lines against the expected file; the corrections as a person makes them |
| `make_books.py`, `test_*.py` | how the books were made; unit tests of the tools |

`<python>`: the app's Python; `<kernel>`: the Python of the notebook's kernel; `<models>`: the models folder; `<venv>`: the
app's venv; `<books>`: a folder with the finished projects of G3 and G4 (`<books>/book1/knyholos` to `book4`); `WORK`: a new
scratch folder. ffmpeg and ffprobe must be on PATH. Run one GPU program at a time. Nothing is downloaded.

```
<python> -B -m unittest discover -s qualification -p "test_*.py"                   # the tools

# G1, isolation and state: fake servers, about 6 minutes
<python> -B qualification/g1_state.py [--work DIR] [CASE...]

# G2, settings: fake servers, about 2 minutes; then the real engines and test_api.py --full, about 5 minutes each
<python> -B qualification/g2_settings.py [--work DIR] [CASE...]
<kernel> -B qualification/notebook_run.py prepare WORK --models <models> --venv <venv>
<python> -B qualification/g2_settings.py --real WORK --kernel <kernel>
<python> -B qualification/api_full.py WORK --kernel <kernel>

# G3, one narrator: about 15 minutes a book; the English auditions about 15 minutes. Like G4, each run starts with
# `prepare` (above) in a new WORK
<kernel> -B qualification/notebook_run.py run WORK qualification/choices/book4.json "Step 1" qualification/steps/choice.py "Step 3" "py:run_choice(CHOICE)"
<kernel> -B qualification/notebook_run.py run WORK qualification/choices/audition_en.json "Step 1" qualification/steps/choice.py "Step 3" qualification/steps/auditions.py

# G4, a voice for each character: about 35 minutes a book. Stages one by one, with the corrections between
<kernel> -B qualification/notebook_run.py run WORK qualification/choices/book1.json "Step 1" qualification/steps/choice.py "Step 3" "py:save_choice(CHOICE)" <steps>
<python> -B qualification/compare.py WORK/knyholos qualification/expected/book1.json
<python> -B qualification/correct_speakers.py URL WORK/knyholos qualification/expected/book1.json
<kernel> -B qualification/notebook_run.py stop WORK

# G5, rendering and recovery: fake servers, about 9 minutes; the real engines on copies of <books>, about 25 minutes
<python> -B qualification/g5_recovery.py [--work DIR] [CASE...]
<python> -B qualification/g5_recovery.py --real WORK --books <books> --kernel <kernel> --models <models>

# G6, quality and exports: under 2 minutes; `spoiled` (real TinyASR on the CPU) a few minutes
<python> -B qualification/g6_exports.py [--books <books>] [book1 book2 book3 book4]
<python> -B qualification/g6_exports.py --books <books> --models <models> spoiled
```

The other commands of G3 (book 3) and the `<steps>` of G4 are in [results/G3.md](results/G3.md) and
[results/G4.md](results/G4.md). They name the steps of the notebook of that time:
write `qualification/steps/choice.py` for their `"Step 3"`, `"Step 3"` for their `"Step 4"`, and `"py:run_choice(CHOICE)"` for
their `"Step 5"`.
