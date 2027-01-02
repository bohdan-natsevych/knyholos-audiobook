<img src=".github/images/icon.svg" width="120" alt="Knyholos icon: an open book with sound bars above it">

# Knýholos: Multi-Voice Audiobook Generator

English | [Українська](README_UA.md)

Turns a book into an audiobook with a voice for each character, or with one narrator. An LLM splits the text into lines with speakers and voice directions, Fish Audio Drama 3 or Qwen3-TTS speaks them, and a page in your browser takes you from the book to the finished file, where you can fix every line.

*Knyholos* is Ukrainian: «книга» (book) + «голос» (voice).

> **A fork of Alexandria:** Knyholos is based on [Alexandria](https://github.com/Finrandojin/alexandria-audiobook) by [Finrandojin](https://github.com/Finrandojin) and is developed separately. Please report problems of Knyholos here, not to the original project.

## About This Fork

Knyholos focuses on reading a book **verbatim**, with Russian as the main target language. Changes from Alexandria:

- **Word-for-word script** - Every LLM reply (script and review) must reproduce its source text word for word; a word that a script reply changed is put back as the book has it, a rejected script chunk is retried as halves, and a cut-off reply is never accepted. The whole book is compared with the lines after every step, and rendering and export wait until each difference is fixed or approved. Attribution tags ("сказал он") stay in the text as NARRATOR lines instead of being dropped.
- **Book structure** - Scene breaks (`***`) and headings are found before any LLM call. They never go to the LLM, chunks never span them, a scene break adds a longer pause and a heading starts an M4B chapter.
- **Character guide** - Before the first script chunk, the LLM builds a whole-book guide of characters and their names (`character_guide.json`), so each chunk can resolve "he", nicknames and unnamed references. Script, speaker check, voice descriptions and the questions about speakers all read it, but only the guide of the current book.
- **Safer review** - The reviewer sees the book passage and the relevant guide entries for each batch. A partial review saves what succeeded and retries only the failed ranges next time (`review_result.json`).
- **Russian voices** - Clone voices are rendered by default with [Fish Audio Drama 3](https://huggingface.co/Jmica/Drama-3-GGUF) (Q4_K_S GGUF) on an [audio.cpp](https://github.com/0xShug0/audio.cpp) server (`tts.drama3_url`, default `http://127.0.0.1:8035`). Each line is sent as `[direction] text`, the direction coming from its instruct, so whispering, shouting, crying and laughing are performed; the text is plain (no stress marks), and the server renders one line at a time. Speech recognition ([TinyASR](https://github.com/dkaraush/tinyasr), on the CPU) hears every Drama 3 clip in full, and the app re-renders lines that end early, miss or repeat words, or are drawn out. Qwen3-TTS Base remains selectable.
- **Voices from descriptions** - The LLM describes how each speaker should sound; you can change the text before the voice is made. Each voice gets several designed takes of 260-340 characters (about 20-30 s) in the character's calm, usual tone; the app keeps the one whose speech, as TinyASR hears it, matches its text. When no take matches 80%, the voice still gets the best take, and **Voices** asks about it: **Fix** lets you listen to every take and choose the take and its text (the script's or what was heard). Clone voices keep a short stable `voice_traits` description, which Qwen and Drama 3 clones add to each line's direction when **How lines are spoken** is "By the direction and the traits of the voice".
- **Reliable rendering** - Every chunk has a permanent id, and every clip records what produced it. Lines whose text, voice or engine changed show as pending; merge and exports refuse missing or out-of-date audio unless you confirm a partial preview. A clip that hits the token limit fails instead of being cut off silently.
- **Checkpoints** - Script, review and persona stages resume after a crash only when the input, model, prompts and settings are unchanged.
- **One graphics card** - On Windows, Knyholos opens the model that the work needs and closes those that do not fit beside it, and says so on the page.
- **Local notebook** - `knyholos_local_steps_run.ipynb` installs and starts everything on one Windows PC with a 12 GB NVIDIA GPU and llama.cpp (see [Option A](#option-a-local-notebook-windows-one-nvidia-gpu)).

## What This Release Supports

Everything here was run on one PC (see [Requirements](#requirements)). **Tested** means: run with real models, the words of the lines compared with the book, the clips checked by speech recognition, and the finished files compared with the lines by a program. It does not mean that a person listened: of the test books only the lines that the clip check was unsure of were heard. All results are in [qualification/results/](qualification/results/README.md).

| What | Choices | What was run |
|------|---------|--------------|
| Language of the book | Russian, English | Two short books in each ([one narrator](qualification/results/G3.md), [a voice per character](qualification/results/G4.md)) |
| Narration | One narrator, or a voice for each character | Two books each ([G3](qualification/results/G3.md), [G4](qualification/results/G4.md)) |
| Engine for clone voices | Fish Audio Drama 3, Qwen3-TTS Base | Qwen in both languages. Drama 3 on Russian books with several voices, and with one narrator only on two short texts, one in each language; **no English book was made with it** ([G4](qualification/results/G4.md), [install](qualification/results/install.md)) |
| Where a voice comes from | A description by the LLM, a recording that you give, a saved voice, a ready-made voice of Qwen | Each at least once ([G3](qualification/results/G3.md), [G4](qualification/results/G4.md)) |
| Ready-made voices | Aiden, Dylan, Eric, Ono_anna, Ryan, Serena, Sohee, Uncle_fu, Vivian | One sentence each, in both languages ([G3](qualification/results/G3.md)); one book with Aiden |
| Check of the speakers | None, line by line, with the lines around each line | The plain one on an English book, the one with the lines around on a Russian one ([G4](qualification/results/G4.md)); a book with one narrator has none |
| Book files | TXT, Markdown, EPUB | One book or more of each ([G3](qualification/results/G3.md), [G4](qualification/results/G4.md)) |
| Finished files | MP3, M4B with chapters, Audacity zip | Compared with the lines ([G6](qualification/results/G6.md)). The zip was not opened in Audacity |
| Saving, stopping, going on | Saved versions, stop, a restart after a crash | Mostly with fake model servers ([G1](qualification/results/G1.md), [G2](qualification/results/G2.md), [G5](qualification/results/G5.md)) |
| PC | Windows 10/11 (tested on 11), one NVIDIA GPU with 12 GB (RTX 3060), 48 GB of RAM, started by the local notebook | |

### Not Available in This Release

Other languages than English and Russian (Auto included), an external Gradio TTS server, LoRA voices and their training, voices designed anew for every line (`design`), the dataset builder and the dataset preparer. The page does not offer them, and the API refuses them.

- A `config.json` that names one of them is reported as invalid; correct it in **Settings**
- A voice of such a type stays in the project, and **Voices** says so, until you give its speaker another voice. Until then its lines are not recorded
- Datasets and adapters that are already on disk are kept
- Rendering on AMD (ROCm), Apple (MPS) or the CPU alone is not available either

### Not Tested in This Release

Pinokio, Google Colab, Kaggle, Docker, Linux, macOS, other graphics cards, other LLMs and LLM servers, and voice design inside the app (PyTorch).

## Screenshots

| Book | Script |
|------|--------|
| ![Book](.github/images/book.png) | ![Script](.github/images/script.png) |
| **Voices** | **Recording** |
| ![Voices](.github/images/voices.png) | ![Recording](.github/images/recording.png) |
| **Audiobook** | |
| ![Audiobook](.github/images/audiobook.png) | |

## Features

### AI-Powered Pipeline
- **LLM over an API** - Scripts, speaker checks and voice descriptions come from an OpenAI-compatible server. Tested with llama.cpp; other servers and cloud APIs were not tested
- **Automatic Script Annotation** - LLM parses text into JSON with speakers, dialogue, and TTS instruct directions
- **LLM Script Review** - Optional second LLM pass that fixes common annotation errors: moves attribution tags out of dialogue into NARRATOR entries (word for word), splits misattributed narration/dialogue, checks the speaker of every character line, merges over-split narrator entries, and validates instruct fields
- **Voices for the Whole Cast** - The LLM describes the voice of each speaker and picks a passage of the book for its sample; VoiceDesign then makes the voices
- **One Person, Two Names** - Speakers can share a voice (e.g. "YOUNG ELENA" → "ELENA")
- **Smart Chunking** - Groups consecutive lines by speaker (up to **Longest line**, default 500 characters) for natural flow; never across scene breaks or headings
- **Context Preservation** - Passes character roster, the last script entries, the preceding book text and the whole-book character guide between chunks for name and style continuity

### Voice Generation
- **Built-in TTS Engine** - Qwen3-TTS runs inside the app, for ready-made voices and Qwen clone voices
- **Clone Engines** - Clone voices are rendered by Fish Audio Drama 3 (on its own audio.cpp server) or by the built-in Qwen3-TTS
- **Languages** - English and Russian
- **Ready-made Voices** - 9 voices of Qwen with instruct-based emotion/tone control
- **Voice Cloning** - Clone a voice from a short reference clip and its transcript (up to 30 seconds for Drama 3)
- **Designed Voices** - New voices from text descriptions (e.g. "A warm, deep male voice with a calm and steady tone"), kept in **Saved voices** for every book
- **Batch Processing** - Renders many lines in one call of a Qwen model (measured speeds in [Performance](#performance))
- **Non-verbal Sounds** - LLM writes natural vocalizations ("Ahh!", "Mmm...", "Haha!") with context-aware instruct directions
- **Natural Pauses** - Configurable silence between speakers (default 500ms), same-speaker segments (default 250ms) and scene breaks (default 1500ms)

### The Page
- **Five Steps** - Book, Script, Voices, Recording, Audiobook; each says what it has done and what it needs
- **Models by Themselves** - On Windows Knyholos opens and closes the models, and shows which are open and how much GPU memory they take
- **Every Line** - Change the speaker, text, direction or pause of any line, also while others are recorded; only the lines concerned are recorded again
- **Questions Where They Belong** - Differences from the book, lost speakers and recordings that were heard differently stand at their line with their answers
- **Live Progress** - The lines appear while the script is made; the log of all work is one press away
- **Listening** - Play one line or all recorded lines in order
- **Saved Versions** - The whole project (book, script, voices, recordings and settings) to open again; a backup is saved before anything is replaced

### Export Options
- **M4B Audiobook** - Chapters (found in the book, or one for each line), title, author and cover, for audiobook players
- **MP3** - One file with all voices and natural pauses
- **Individual Voicelines** - Separate WAV per line for DAW editing (Audacity, etc.)
- **Audacity Export** - One-click zip with per-speaker FLAC tracks, LOF project file, and labels for automatic multi-track import into Audacity

## Requirements

This release was tested on one PC:

- Windows 11 (Windows 10 should work, but was not tested)
- One NVIDIA GPU with 12 GB (RTX 3060) and a driver that supports CUDA 12.8
- 48 GB of RAM: the LLM of the notebook (Qwen4-35B) took up to 38 GB. A book with one narrator needs no LLM
- Python 3.10-3.12 for the notebook's kernel, in VS Code
- Free disk space: about 70 GB of downloads for a multi-voice book with Drama 3, about 9 GB more for the Qwen voices of the app, and the Python environment
- An internet connection for the downloads. After them everything runs without it

### GPU Compatibility

| Hardware | Status |
|----------|--------|
| NVIDIA with 12 GB (RTX 3060), Windows | Tested |
| Other NVIDIA cards, NVIDIA on Linux | Not tested |
| AMD (ROCm), Apple Silicon (MPS), CPU only | Not available: the Qwen models in the app run only on an NVIDIA GPU and refuse these; nothing else was tested on them |

> **Documentation:** The [Wiki of Alexandria](https://github.com/Finrandojin/alexandria-audiobook/wiki) has more on voice types and batch generation. It does not describe the changes of Knyholos.

## Installation

### Option A: Local Notebook (Windows, one NVIDIA GPU)

This is the tested way.

```bash
git clone https://github.com/bohdan-natsevych/knyholos-audiobook.git
```

Open `knyholos_local_steps_run.ipynb` in VS Code with a Python kernel of 3.10-3.12. Run Step 1, and Step 2 once (it installs the app and downloads the models, about 66 GB). Step 3 starts the app and opens the page in your browser; in Step 4 you make the audiobook there.

The notebook installs and runs everything on one PC: a llama.cpp server with Qwen4-35B-A3B for the script and the descriptions, audio.cpp servers with Qwen3-TTS VoiceDesign for the voices and Fish Audio Drama 3 for the recordings, and the app. The GPU is shared, so Knyholos opens only the models that the work needs and closes those that do not fit beside them; it closes only what it or the notebook started. Before a model opens, the free GPU memory is checked, and the page says what is in the way. All work keeps its progress, so it goes on after a restart of the PC. Models are kept in `knyholos_local_models/` next to the repo.

### Option B: Pinokio (not tested in this release)

`install.js` and `start.js` were not run with this release. The Pinokio links of Alexandria install Alexandria, not Knyholos. Use the local notebook.

### Option C: Google Colab (not tested in this release)

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/bohdan-natsevych/knyholos-audiobook/blob/main/knyholos_colab_run.ipynb)

The Colab notebook has the steps and the models of the local one (Qwen4, Drama 3, Qwen3-TTS VoiceDesign). It needs a High-RAM runtime for them (Colab Pro); on the free runtime, set its LLM to Ollama or a cloud API, and it takes a smaller Drama 3 model. Its first page has the suggested settings. It was not run with this release.

### Option D: Kaggle (not tested in this release)

[Open the notebook in Kaggle](https://kaggle.com/kernels/welcome?src=https://github.com/bohdan-natsevych/knyholos-audiobook/blob/main/knyholos_kaggle_run.ipynb) with the accelerator **GPU T4 x2**. It has the steps and the models of the local notebook, and opens the web page through a public Cloudflare tunnel; check that Kaggle's [Acceptable Use Policy](https://www.kaggle.com/aup) allows your use. It was not run with this release.

### Option E: Docker (not tested in this release)

```bash
git clone https://github.com/bohdan-natsevych/knyholos-audiobook.git
cd knyholos-audiobook
docker compose up --build
```

Requires [Docker](https://docs.docker.com/get-docker/) with the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html). The web UI would be at `http://localhost:4200`. The image has no LLM, Drama 3 or voice design server.

## First Launch — What to Expect

If this is your first time running Knyholos, read this before anything else.

### 1. The Text Model

Knyholos does **not** include an LLM: it connects to one over an API. A book with a voice for every character needs one for the script, the check of the speakers and the descriptions of the voices; a book with one narrator needs none. On Windows Knyholos opens llama.cpp with Qwen4-35B-A3B itself when it is needed, once Step 2 of the notebook has downloaded it. Elsewhere, or for another LLM, choose where it runs in **Settings**, **Models**:

| Server | Address | Tested |
|--------|---------|--------|
| llama.cpp, opened by Knyholos | `http://127.0.0.1:8080/v1` | Yes |
| [LM Studio](https://lmstudio.ai/) | `http://localhost:1234/v1` | No |
| [Ollama](https://ollama.ai/) | `http://localhost:11434/v1` | No |
| [OpenAI API](https://platform.openai.com/) | `https://api.openai.com/v1` | No |

When a model cannot be opened or does not answer, the page says why before the work begins, with the way to the log and to **Settings**.

### 2. The First Run Downloads Models

The models are **not** part of the install:

- The Qwen3-TTS models of the app (ready-made voices, Qwen clone voices) and TinyASR (the clip check) download from Hugging Face when they are used first, about 4 GB per Qwen model and 33 MB for TinyASR
- Step 2 of the local notebook downloads the LLM (about 35 GB), Drama 3 (about 25 GB), voice design (about 4 GB) and their servers
- Clone voices use Fish Audio Drama 3 by default, in every language, which needs its own audio.cpp server. Voice design also defaults to an audio.cpp server (Qwen3-TTS VoiceDesign bf16 GGUF). Knyholos opens these servers and that of the LLM on Windows, from the folder that the local notebook fills. **It installs none of them.** Elsewhere, or without the notebook, you have to run them yourself and say so in **Settings**, **Models**. `GET /api/readiness` says whether a server answers with the model of the settings and makes audio
- While a model downloads or loads, a job stays "running" for a long time. The app's console shows the download (with the notebook: `.local_run/knyholos_server.log`)
- After the first download, models are cached and load in seconds

> **Tip:** If a download fails, check your internet connection, restart the app and try again: it goes on where it stopped.

### 3. The First Recording Takes Longer

A model that is not open yet is loaded first, which takes 1 to 5 minutes. The page shows which one and why.

### 4. VRAM Determines What You Can Do

On the tested 12 GB card the LLM, Drama 3 and voice design do not fit together. Knyholos opens those that the work needs and closes the others. If you run them yourself, run one GPU program at a time. Close games and other AI tools.

- If Qwen voices run out of VRAM, lower **Most lines in a group** in **Settings**, **Recording**
- Lines of Drama 3 voices and of ready-made or Qwen voices need two models at once, which a 12 GB card cannot hold: use one engine for all voices of a book

### 5. Where to Look When Something Goes Wrong

**Log** at the foot of the page shows what Knyholos did. The full logs are files:

- `logs/<task>_<time>.log` in the Knyholos folder: one per run of the script, the speaker check or the descriptions
- With the notebook, `.local_run/` has the logs of the servers (`llama_server.log`, `drama3_server.log`, `voice_design_server.log`) and of the app (`knyholos_server.log`)

For common issues and solutions, see [Troubleshooting](#troubleshooting).

---

## Quick Start

The page has **five steps** on its left side, with **Saved voices** and **Settings** under them. The button at the foot of each step leads to the next one.

**Step 1: Book**
- Choose your book file (.txt, .md or .epub), or drop it on the page
- Choose the **Language of the book**, Russian (default) or English
- Choose who reads it: **A voice for every character**, or **One narrator**, which needs no LLM

**Step 2: Script**
- Press **Make the script**: the LLM reads the book and writes down who says what. The lines appear while it works
- *(Optional)* Press **Check the speakers**: a second pass of the LLM corrects wrong speakers
- Answer the questions at the lines: differences from the book, lines without a speaker and doubtful speakers. **To check** at the foot of the page leads from one to the next
- **Read the speakers before you record.** The LLM gives some lines to the wrong speaker, and no check of the app sees it (in the tested books: 10.5% of the words of a Russian chapter, 2% of an English story)

**Step 3: Voices**
- **Describe**: the LLM writes how each speaker should sound and picks a passage of the book for the sample. Read the texts and change what you like
- **Create**: the voices are made from these texts
- **Listen**: play the samples, one by one if you like. Edit a voice to change its text, or to use a recording of your own, a saved voice, a ready-made voice or the voice of another speaker instead

**Step 4: Recording**
- Press **Start recording**. You can close the page meanwhile, and change lines that are still waiting
- Listen to the lines under **To check**, which the speech recognition is unsure of, and press **It is fine** or **Record again**
- Edit any line and press **Save and record**

**Step 5: Audiobook**
- Fill in the title and the author, choose a cover, and press **Make the audiobook**. MP3 and Audacity tracks are there too
- A **Preview** can be made before all lines are recorded
- The finished file is in the folder that the page names, under the title of the book

**Saved versions** on **Book** keep the whole project (script, voices, recordings and settings) to open later, and **Download the script** there saves the lines as JSON.

## Web Interface

To change the page, see [web/README.md](web/README.md).

**Opening a screen never starts or closes anything.** Work begins only when you press its button. While it runs, a card above the screen shows which model is being closed or opened and why, how far the work is, and **Stop** (or **Pause recording**), which keeps what is finished.

### Models

The left side shows the models on this PC, which of them are open and how much memory they take. The button beside an open model closes it and frees the GPU memory; a model that is at work cannot be closed.

On Windows, Knyholos opens the model that the work needs and closes those that do not fit beside it. A model that you opened yourself is used as it is and never closed. **Settings**, **Models** says for each model where it runs.

### Book

EPUB files are converted to plain text, in the reading order that the EPUB gives. An EPUB with chapters that are missing or that the app cannot read (their encoding, their format or their end is wrong) is refused with the names of these files, and so are a copy-protected EPUB and a file name that the file system cannot keep; the current book stays. The text of a .txt or .epub file is saved with HTML entities decoded (`&lt;` → `<`) and image markers such as `[Картинка: _4.jpg]` and soft hyphens removed, so they are not read aloud.

**The language of the book** alone decides the prompts, speech, the checks and the comparison with the book, and which samples can be used: a voice designed or recorded for a book in the other language records nothing.

**One narrator** gives every line, headings included, to the one speaker you name and uses no LLM. Later, **Change this book to a voice for every character** keeps every line and recording, after a backup. `NARRATOR`, the label that the speaker check gives the narration, then gets the narrator's voice, unless it has one.

**Another book** replaces the book with its script, voices and recordings, after a question and a backup. No speaker keeps a voice, also `NARRATOR`: voices belong to the characters of one book. **Saved voices** stay. Loading the same book again keeps its voices. A corrected text of the same book counts as another book. The cover of the audiobook stays: choose a new one before you make the file.

**Saved versions** lists the versions that you saved and the last 10 automatic backups. Opening one replaces the whole project, after a backup of the one you have.

### Script

The LLM turns the book into lines with a speaker, the words and a direction for the voice ("Calm", "Whispers in fear"), Russian dash-led dialogue included.

Every reply must reproduce its part of the book word for word. Words that a reply changed inside a line are put back as the book has them (up to three in a row, but only one at a time where the book's dialogue marks do not make them narration), and narration it left out between two lines goes back to the narrator; a reply with any other difference is rejected, and the part is retried as halves. A part that stays rejected keeps its words as narrator lines, and the page says that the text model could not tell who speaks there: **Ask it again** asks only for these parts, also after a speaker check or edits. Every other line and its recording stay as they are, and so does a line whose speaker you chose or kept. Making the whole script again replaces all lines.

Scene breaks (`***`) and headings are detected before the LLM runs and kept as their own entries. A heading that is only a Roman numeral ("III") is spoken as chapter and number («Глава третья», "Chapter Three") where it belongs to the count of the book: it is I, one more than the chapter number before it or one less than the numeral heading after it, or only headings stand before it. Any other one (a note signed "M.", sections lettered C and D) is spoken as written. The page shows how it is spoken; the text, the chapter title and the files keep it as written.

**Check the speakers** runs a second LLM pass over the script. **Read the lines around each line** shows the LLM some lines on each side (1-12, default 4):
1. Attribution tags left in dialogue ("said he", "she replied") are moved into their own narrator line, word for word
2. Narration mixed into a character's line is split out
3. Dialogue inside a narrator line gets its speaker
4. Short consecutive narrator lines of the same scene are merged
5. Directions that describe an action instead of a voice are corrected
6. The speaker of every line is checked against the book and the list of characters

Each reply is compared with its batch and with the book: it must keep the words of the batch, except where these differ from the book and the reply has the book's words. If some batches fail, the rest is saved, and the next check with the same settings takes only those (`review_result.json`). The prompts are in `prompts/<language>/review_prompts.txt`.

**The whole book is compared with the lines** after every step: missing, moved, extra, repeated and changed words stand at their line with an answer that corrects it and one that leaves it. Recording and the finished file wait until each is answered.

**Speakers**: press a name to see only its lines, to rename it, or to give its lines to another speaker. Lines whose speaker does not fit the dialogue marks of the book have a question too.

### Voices

**Describe** writes for every speaker how the voice should sound and what the sample says, with the LLM only. Your own changes to a text stay. What the whole book says about a person comes from the list of characters. **Create** makes the voices with the voice model only, so the two never have to be on the graphics card together.

Several tries are made for each voice (**Tries for each voice** in **Settings**); each is trimmed and heard by TinyASR, and the one whose speech best matches its text is kept. When even the best one was heard differently, the page shows the words: **It is fine**, or **Fix** to choose the try and what it really says.

**Speakers that may be one person** under two names (the list of characters has one as a name of the other, or one name is part of the other: "HOLMES" and "MR. HOLMES") get the question **Same person** or **Different person**; nothing is merged by itself. Titles count: "MR. HOLMES" and "MRS. HOLMES" are two people.

**Edit a voice** (the pencil):
- **From the description**: change the text or the sample and press **Make a new version**. The old voice stays until you press **Use this one**
- **My recording**: a clear clip of one person, 30 seconds at most, with its exact words. A clip that cannot work is refused with the reason
- **Saved voice**: one that you kept, designed or recorded
- **Ready-made voice** of Qwen (Aiden, Dylan, Eric, Ono_anna, Ryan, Serena, Sohee, Uncle_fu, Vivian), with a style such as "Heavy Scottish accent"
- **Same as another speaker**, for one person with two names

A speaker without a voice is not recorded: no other voice stands in. When a voice changes, the page asks first if recorded lines would have to be recorded again.

**Keep this voice for other books** puts a voice into **Saved voices**.

### Recording

**Start recording** records every line that has no current recording; **Record the rest** goes on after a pause or a change. A line that you change is recorded again with the rest, and only that line. While lines are recorded you can go on editing: a line that you change then keeps no recording of this run and waits for **Record the rest**.

**Knyholos listens to every line** with speech recognition (TinyASR, on the CPU): its ending, or with Drama 3 the whole line (missing, repeated or drawn-out words). It compares words only: it cannot hear a wrong stress, loud distortion passes, and a repeated word or ending can pass too, often where only the ending is checked ([what was measured](qualification/results/G6.md#the-clip-check-with-tinyasr)). So listen to your book. A line that fails is heard once more in another way, and only a defect heard twice is recorded again, up to **Times to record a failed line again** (0-3, default 3, the last time in halves).

**To check** has the lines that only you can judge, with the words of the line beside what was heard:
- **It is fine** accepts this recording. **Take it back** undoes that. A new recording needs a new check
- **Record again**
- **Right in the whole book**: when a code or a name is written its own way, every line where it is heard like that passes, without recording it again

With **Listen to every recording** off in **Settings**, every recording counts as checked. Turning it on again checks those that nobody heard.

**Cancel the check** on a line that says **Checking** stops every check that waits. These recordings are kept as **Not checked**: **Check it** checks one, and the next start of Knyholos checks them all.

**More** has **Record one speaker again**, **Record everything again**, **Check all recordings again** and **Accept recordings without a check**.

#### How a line is recorded

There is one way to record, for all lines or a single one: the engine gets the same text, direction and seed. The seed is that of the voice, else **Seed** in **Settings**, else a random one; the one that was used is kept with the line (`clip_seed`, `clip_seed_source` in `GET /api/chunks`). A line that failed its check is recorded again with a random one.

- **Drama 3** records one line at a time. A line may be longer than what it reads in one pass (300 characters with its direction): it is recorded in segments, cut at sentence ends, else at clause punctuation, else between words, and joined into one recording with one check and one pause. A direction so long that fewer than 40 characters are left for the text is refused, and the page leads to the line
- **Qwen models** inside Knyholos record several lines in one call, sorted by length. A call that runs out of VRAM fails only its own lines: lower **Most lines in a group** and record them again

Every recording keeps exactly what produced it: the text and direction as the engine got them, the engine and its model, the language, the voice's sample and its words, and the seed that you set. A line for which any of these changed waits again, and so does one whose audio file is missing or was changed by another program. Pauses, checks and server addresses change no recording.

### Audiobook

**What do you need**: **Audiobook (M4B)** with chapters, title, author and cover; **Audio (MP3)**; or **Audacity tracks**, a zip with a track for every speaker.

**Before the final file** says what is missing and leads to it. A final file needs every line with a current recording that passed its check or that you accepted. A **Preview** takes what can be heard now.

**Chapters** start at the headings found in the book (e.g. "Глава 1", "Chapter 1", "Prologue"), or at every line if you choose so.

**Your files** lists the finished files and previews with date, length and size, and whether each is still up to date. Each has a copy in the folder that the page names, under the title of the book. Only a copy that you have not changed is replaced by the next one. For the Audacity zip: unzip it and open `project.lof` in Audacity, then import `labels.txt` via File > Import > Labels.

> **Note:** No player was tried with this release. Alexandria reports that its M4B works in VLC, Haruna and Audiobookshelf, and that some Linux players (e.g. Cozy) may not detect it.

### Saved Voices

Voices for every book: those that you designed, kept or recorded.

- **Design a voice** from a description in plain words (e.g. "A warm elderly woman with a gentle, raspy voice and a slight Southern drawl") and a sample text, listen to it and save it, also directly for a speaker of this book
- **Add a recording** with its name and its words
- Changing a voice that this book uses changes it there too, after a question and a backup
- Deleting takes a voice out of the list; its audio stays while a speaker uses it

### Settings

Each setting is saved when you leave its field; a value that cannot be used is refused with the reason, and the old one stays. If `config.json` has settings that are unknown or invalid, the page names them, and everything that needs the settings waits until they are corrected.

- **Models** - Where each model runs: **This PC, Knyholos opens it** (Windows), **This PC, I open it myself**, or online (the text model only), with address, key and name; the engine of the recordings, **Drama 3** (default; 30 s of sample at most) or **Qwen3-TTS, inside Knyholos**; the program of the voice model (the audio.cpp server, about 12x faster than PyTorch on an RTX 3060, or inside Knyholos, which was not tested with the real model in this release); the graphics card for models inside Knyholos
- **Files** - The folder for the finished files
- **Script** - The language; the text per request; the list of characters (0 makes none); the speaker check; how the text model answers (temperature and the like). OpenAI and Gemini get no Top K, Min P and banned words, which they reject, and the reasoning models of OpenAI get none of these numbers
- **Voices** - Whether descriptions are made from all lines or a few; the voice of the narrator in your words; the tries for each voice
- **Recording** - How lines are spoken: by the direction of the line (default), also with the traits of the voice, or like the sample; the longest line; the seed; for Qwen models the group sizes. The **Faster decoder** needs Triton, which PyTorch on Windows does not have
- **Checks and pauses** - The speech recognition; the silence between speakers (500 ms), when the same speaker goes on (250 ms) and at a scene break (1500 ms)
- **Prompts** - The instructions and requests for the LLM, each with **Back to the default**

## Performance

Measured on the tested PC (RTX 3060 12 GB). The four books are short:

| Book | Voices | Audio | Render |
|------|--------|-------|--------|
| Russian chapter, a voice per character | Drama 3, personas | 8.8 min | 15.8 min |
| English story, a voice per character | Qwen3-TTS Base, personas and one supplied clip | 11.1 min | 19.0 min |
| Russian chapter, one narrator | Qwen3-TTS Base, one designed voice | 14.9 min | 12.0 min |
| English story, one narrator | Qwen preset voice | 12.5 min | 12.2 min |

The persona voices of a multi-voice book take 3 to 6 minutes more, the script and its review a few minutes.

Settings: keep **Most lines in a group** at 12 on a 12 GB card, and **Faster decoder** off on Windows.

## Script Format

The generated script is a JSON array with `speaker`, `text`, and `instruct` fields:

```json
[
  {"speaker": "NARRATOR", "text": "The door creaked open slowly.", "instruct": "Calm, even narration."},
  {"speaker": "ELENA", "text": "Ah! Who's there?", "instruct": "Startled and fearful, sharp whispered question, voice cracking with panic."},
  {"speaker": "MARCUS", "text": "Haha... did you miss me?", "instruct": "Menacing confidence, low smug drawl with a dark chuckle, savoring the moment."}
]
```

- **`instruct`** — 2-3 sentence TTS voice direction sent directly to the engine. Set tone, describe delivery, then give specific references. Example: "Devastated by grief, Sniffing between words and pausing to collect herself, end with a wracking sob."

### Non-verbal Sounds
Vocalizations are written as real pronounceable text that the TTS speaks directly — no bracket tags or special tokens. The LLM generates natural onomatopoeia with short instruct directions:
- Gasps: "Ah!", "Oh!" with instruct like "Fearful, sharp gasp."
- Sighs: "Haah...", "Hff..."
- Laughter: "Haha!", "Ahaha..."
- Crying: "Hic... sniff..."
- Exclamations: "Mmm...", "Hmm...", "Ugh..."

## Output Files

**The audiobook folder** (`audiobooks/` in the Knyholos folder, or the one that you choose in **Settings**, **Files**) gets a copy of every finished file and preview under the title of the book. The next file of its kind replaces the copy only while it is as Knyholos made it; any other file there stays, and the new one gets " (2)" in its name.

**Finished files and previews** that Knyholos keeps itself (folder `exports/`, listed in `exports/exports.json`):
- `exports/mp3/<name>.mp3` - Combined audiobook with natural pauses
- `exports/m4b/<name>.m4b` - The same with chapters (see below)
- `exports/audacity/<name>.zip` - One track per speaker (see below)

There is one finished file and one preview of each kind at most. An export is a new file, which is decoded to its end before it takes the place of the last one: one that fails, is cancelled or runs into a full disk changes nothing. A partial preview never replaces a final. A final is offered for download only while it is the book as it is now: after a change of the lines, clips, pauses or speakers, export again. The title, chapters and cover of the M4B are not compared: after a change of these, export again too.

The next export of its kind deletes the last one. Knyholos deletes only files with the names that it gives (32 and 8 hex digits). When `exports.json` is gone, nobody can tell what the files are, so the next export renames them to `unlisted-...` and they stay. There is no size limit of 4 GB (tested with a book of 28 hours); an export fails when its encoding takes more than an hour.

**Individual Voicelines (for DAW editing):**
```
voicelines/
├── voiceline_<uid>_narrator_<take>.wav
├── voiceline_<uid>_elena_<take>.wav
└── ...
```

Each file is named after its line's permanent id (`uid` in `chunks.json`), so inserting or deleting lines never renames other clips. Every render writes a file with a new `<take>` and the replaced one is deleted: `audio_path` of the line names the current file. Use the Audacity export below for clips in timeline order on per-speaker tracks.

**Runtime files in the Knyholos folder (gitignored):** (one app at a time works on them: a second start on the same folder ends with a message and changes nothing)
- `character_guide.json` - whole-book character guide and the id of its book
- `script_sources.json` - the book passage behind each script entry (used by the review), with the language and the `source_id` of the book that the script was made from
- `review_result.json` - which script the last review wrote, and the ranges of it that it could not review
- `voice_descriptions.json` - how each speaker should sound and what the sample says, as the LLM or you wrote it
- `text_check.json` - the last comparison with the book and the differences that you left (deleting it loses only these answers)
- `recognition_variants.json` - what you accepted as right in the whole book

**Audacity Export (per-speaker tracks):**
```
exports/audacity/<name>.zip
├── project.lof       # Open this in Audacity to import all tracks
├── labels.txt        # Import via File > Import > Labels: the words of each line
├── tracks.json       # Which speaker each track is
├── NARRATOR.flac     # Full-length track with only NARRATOR audio
├── ELENA.flac        # Full-length track with only ELENA audio
├── MARCUS.flac       # Full-length track with only MARCUS audio
└── ...
```

Characters that a file name cannot have become `_`, and speakers whose names would be the same then get `_2`, `_3` and so on (`Sue?` and `Sue!`: `Sue.flac` and `Sue_2.flac`). Each FLAC track (lossless) is padded to the same total duration with silence where other speakers are talking. Playing all tracks simultaneously sounds identical to the merged MP3.

**M4B Audiobook (chaptered):**
- `exports/m4b/<name>.m4b` - AAC audiobook with embedded chapter markers
- Chapters at the headings of the script, or at every line
- A standard M4B for audiobook players (see the note under [Audiobook](#audiobook))

## API Reference

Knyholos exposes a REST API for programmatic access. The running app lists every endpoint at `http://127.0.0.1:4200/docs`; these are the ones you need most:

### Configuration
```bash
# What this release offers: the languages, clone engines, voice types and TTS modes that the
# settings and the voices accept, the ready-made voices (preset_voices) and the smallest and largest value of each
# number of the settings (limits)
curl http://127.0.0.1:4200/api/capabilities

# Get every setting, with its default when config.json does not have it (an empty prompt is the
# one shipped for the book's language), and the current book: current_file, source_id (its text) and
# uploaded_sha256 (the file as it was uploaded). 409 for an invalid config.json, with "problems" and "config": the
# settings a save starts from
curl http://127.0.0.1:4200/api/config

# Get the prompts shipped for a language (read from prompts/<language>/ on every request) and the
# default "generation" settings
curl "http://127.0.0.1:4200/api/default_prompts?language=English"

# Save settings; those left out keep their values. 422 with "problems" when one is unknown,
# invalid or not available in this release, and then nothing is saved
curl -X POST http://127.0.0.1:4200/api/config \
  -H "Content-Type: application/json" \
  -d '{
    "language": "English",
    "llm": {"base_url": "http://127.0.0.1:8080/v1", "api_key": "local", "model_name": "qwen4-35b-a3b"},
    "tts": {
      "device": "auto",
      "sub_batch_max_items": 12,
      "batch_seed": 12345,
      "compile_codec": false,
      "sub_batch_enabled": true,
      "sub_batch_min_size": 4,
      "sub_batch_ratio": 5,
      "pause_between_speakers_ms": 500,
      "pause_same_speaker_ms": 250
    }
  }'

# How many rendered lines a save with this body would make stale, the speakers that nothing would
# render then with the reasons (route_errors), and which of them something renders now (loses_route);
# saves nothing
curl -X POST http://127.0.0.1:4200/api/config/impact \
  -H "Content-Type: application/json" \
  -d '{"tts": {"clone_instruct_mode": "reference_only"}}'
```

### Runtime
```bash
# Which process and device each stage computes on, and in which precision: the TTS models in Knyholos
# (tts), TinyASR of the clip checks (tinyasr), and the servers of the LLM, Drama 3 and voice design. What
# Knyholos cannot know is null, and "detail" says why. Loads no model
curl http://127.0.0.1:4200/api/runtime

# The models that the settings use, with their state, GPU memory and problem; the card, RAM and disk; and which models
# each kind of work would close and open ("plans"). Opens nothing
curl http://127.0.0.1:4200/api/models

# Close an open model (text, voice, speech or inside) that no work uses; 409 with the reason otherwise
curl -X POST http://127.0.0.1:4200/api/models/speech/close

# The work that has not ended, and the last ended one of each kind, without their logs
curl http://127.0.0.1:4200/api/jobs

# What happened after entry 120: what you started, which models were opened and closed, and the log of the work
curl "http://127.0.0.1:4200/api/activity?since=120"

# GPU memory, RAM and free disk space
curl http://127.0.0.1:4200/api/system/stats

# Free the GPU memory of the TTS models in Knyholos; 409 while a render uses them
curl -X POST http://127.0.0.1:4200/api/unload
```

### Readiness
```bash
# Whether what a run needs works: {"ready": false, "checks": [{"name": "drama3: server", "ok": false, "detail": "..."}]}.
# features (one or more; nothing is said about the others): llm, qwen_design, drama3, qwen_base, qwen_custom, tinyasr,
# export. It imports the packages, resolves the GPU, asks each server for the model of the settings, renders a short test
# clip with each engine (the first one can download its model) and looks for the encoders of ffmpeg. The project keeps no
# clip, and while lines are recorded or voices are made none is made
curl "http://127.0.0.1:4200/api/readiness?features=drama3&features=export"

# Only the packages, the GPU and ffmpeg: asks no server and loads no model
curl "http://127.0.0.1:4200/api/readiness?features=drama3&features=export&installed_only=true"
```

### Script Generation
```bash
# Upload text file (supports .txt, .md, .epub); the reply's source_id names this book text.
# 400 for an incomplete or copy-protected EPUB or an unusable file name: the detail says what is wrong, the current book stays
curl -X POST http://127.0.0.1:4200/api/upload \
  -F "file=@mybook.epub"

# Generate script (returns task ID) from that book; 409 if another one was uploaded since.
# only_failed false: a new script, which replaces all lines
curl -X POST http://127.0.0.1:4200/api/generate_script \
  -H "Content-Type: application/json" \
  -d '{"source_id": "<from upload>", "only_failed": false}'

# only_failed true: ask the LLM again only for the lines that lost their speakers in failed chunks (retry_lines in
# /api/project/status; retry_skips is how many a retry leaves, retry_excluded how many it could ask for only with the
# settings and character guide of the script; all null while a damaged file hides them) and keep every other line;
# 409 when there are none
curl -X POST http://127.0.0.1:4200/api/generate_script \
  -H "Content-Type: application/json" \
  -d '{"source_id": "<from upload>", "only_failed": true}'

# A new script with one narrator and no LLM; the reviews and the descriptions of voices then answer 409
curl -X POST http://127.0.0.1:4200/api/generate_script \
  -H "Content-Type: application/json" \
  -d '{"source_id": "<from upload>", "only_failed": false, "single_speaker": true, "speaker_name": "Narrator"}'

# The book as the text that the script is made from
curl http://127.0.0.1:4200/api/book

# The script while it is made: the characters and lines so far. "run" and "since" of the last reply leave out the lines
# that you have
curl "http://127.0.0.1:4200/api/script/live?run=&since=0"

# What is left of the work on the lines ("stages"; null while a file cannot be used): script_language, whether the script
# was made from another book than the current one (other_book), "review" of the script (none, partial or done), whether the lines have edits
# that a new review would drop (edited), the uids that are left to render (to_render; null until GET /api/chunks has
# divided a new script into lines), how many lines have a clip (clips) and how many clips wait for a check
# (unheard; 0 while the clip checks are off)
curl http://127.0.0.1:4200/api/project/status

# Convert a book with one narrator to a multi-voice book, keeping its lines and clips; NARRATOR gets the narrator's voice
curl -X POST http://127.0.0.1:4200/api/project/narration \
  -H "Content-Type: application/json" \
  -d '{"mode": "multi"}'

# Check status: the latest job of the task, with "running", "logs", "job_id", "state" (queued, running, succeeded,
# failed or cancelled), "error" and "outputs". A script or a review succeeds only when it has written its script
curl http://127.0.0.1:4200/api/status/script

# One job, by the job_id in the reply of every request that starts work: wait here for its "state", which alone
# says that the work was done. "quiet_seconds": how long ago it wrote to its log
curl http://127.0.0.1:4200/api/jobs/job_id_here

# Cancel one job. What it has finished stays
curl -X POST http://127.0.0.1:4200/api/jobs/job_id_here/cancel

# Work that would change what a running job reads or writes answers 409, with that job in "job"

# Review script (fix attribution tags, misattributed lines, etc.); 409 while the lines were made from another book
curl -X POST http://127.0.0.1:4200/api/review_script

# The same with window_size entries shown on each side of every batch (1-12)
curl -X POST http://127.0.0.1:4200/api/review_script_contextual \
  -H "Content-Type: application/json" \
  -d '{"window_size": 4}'

# Check review status
curl http://127.0.0.1:4200/api/status/review

# The lines that the last review gave another speaker, each with the label before
curl http://127.0.0.1:4200/api/script/review_changes
```

### Voice Management
```bash
# Get voices and config. The header X-Voices-Revision names the voices as they are now
curl -i http://127.0.0.1:4200/api/voices

# Save the voices of the named speakers; the others stay, and so do fields left out. 409 with voices_changed
# when the revision is not that of the saved voices any more, 422 for a type that is not available in this
# release: then nothing is saved. The reply has the new revision
curl -X POST http://127.0.0.1:4200/api/save_voice_config \
  -H "Content-Type: application/json" \
  -d '{"revision": "<X-Voices-Revision>", "voices": {"NARRATOR": {"type": "custom", "voice": "Ryan", "character_style": "calm"}}}'

# Which engine, server, language and clip check each speaker's lines get, or why nothing renders them
curl http://127.0.0.1:4200/api/routes

# The library of uploaded reference clips: list, upload (.wav, .mp3, .flac or .ogg, in the book's language), delete
curl http://127.0.0.1:4200/api/clone_voices/list
curl -X POST http://127.0.0.1:4200/api/clone_voices/upload -F "file=@voice.wav"
# The name of a recording and what it says, word for word (null: not known); no voice changes
curl -X PUT http://127.0.0.1:4200/api/clone_voices/voice_id_here \
  -H "Content-Type: application/json" \
  -d '{"name": "Aunt May", "sample_text": "Good day."}'
curl -X DELETE http://127.0.0.1:4200/api/clone_voices/voice_id_here

# Write how each speaker should sound and what the sample says, with the LLM only. Speakers that have a description keep
# it unless "again" is true; "speakers" names some, empty: all
curl -X POST http://127.0.0.1:4200/api/voices/describe \
  -H "Content-Type: application/json" \
  -d '{"again": false, "speakers": []}'

# Your own texts for a speaker
curl -X PUT http://127.0.0.1:4200/api/voices/NARRATOR/description \
  -H "Content-Type: application/json" \
  -d '{"description": "A calm low voice.", "ref_text": "It was a quiet evening."}'

# Make voices from the descriptions, with the voice model only. null: every speaker without a voice; a named speaker
# that has a voice gets a version beside it ("version" in GET /api/voices)
curl -X POST http://127.0.0.1:4200/api/voices/create \
  -H "Content-Type: application/json" \
  -d '{"speakers": null}'

# Take that version as the voice, or drop it
curl -X POST http://127.0.0.1:4200/api/voices/NARRATOR/version \
  -H "Content-Type: application/json" \
  -d '{"id": "<version id>"}'
curl -X DELETE "http://127.0.0.1:4200/api/voices/NARRATOR/version?id=<version id>"

# Keep a voice for other books
curl -X POST http://127.0.0.1:4200/api/voices/NARRATOR/keep \
  -H "Content-Type: application/json" \
  -d '{"name": "Calm narrator"}'

# For a voice whose best take was heard differently from its text: choose the take (its index in
# "ref_check" of the voice) and its text, "script" or "heard". "ref_audio" is that of the same "ref_check"
curl -X POST http://127.0.0.1:4200/api/voices/<speaker>/ref_check \
  -H "Content-Type: application/json" \
  -d '{"take": 0, "use": "heard", "ref_audio": "<ref_audio>"}'
```

### Chunk Management
Rendering, merging and exporting, partial previews included, need a clean text check: every place where the lines do not have the words of the book is corrected in its line or approved with a note. Until then they answer 409, and `discrepancies` in the reply holds the first five. An approval ends when one of its lines changes, for moved text also when it moves on or a line beside it changes (undoing the change brings it back), and when the book changes; a new script or a review makes new lines, so differences that are left must be approved again. Scripts, reviews and voices do not wait for the check. An export whose lines change while it is starting stops and asks to be started again.

The parts of a script chunk that the LLM could not script keep their text as NARRATOR lines (`fallback_rows` in the text check; `fallback_lines` is their number, also before the script was divided into lines). Batch renders skip these lines (`skipped_fallback` in the reply), and rendering one of them, or a final merge or export, answers 409. A character as speaker, or `speaker_ok`, clears a line; a retry (`only_failed` of `/api/generate_script`) asks the LLM again for those that are left.

Rendering lines whose speaker has no voice, or one that nothing renders, answers 409 before anything is rendered, and `route_errors` in the reply gives the reason for each such speaker. A line that fails later, for example because the Drama 3 server is not running, gets the status `error` and the reason in `error`.

Every render names the voices it is meant for: `voice_revision` is the `X-Voices-Revision` of `/api/voices`, or `revision` in the reply of a save. When the saved voices are others by then, the answer is 409 with `voices_changed` and nothing is rendered. Merging and exporting need no revision.

A request about one line names it by its `uid` in the list of chunks, not by its position, which changes. When no line has it any more (it was deleted, or its script was replaced), the answer is 409 with `line_gone` and nothing changes: get the chunks again.

The two batch renders take the `uids` of their lines, each once, and render them in this order. They also need `chunks_version`, the `X-Chunks-Version` of the `/api/chunks` reply that the lines were chosen from; when the app does not know this version any more, the answer is 409 with `lines_changed` and nothing is rendered: get the chunks again. A line that was edited, deleted or given another voice while its render was waiting or running gets no clip from it: it keeps the clip and the status that it has without this render. Lines without words (no letter and no digit, such as an empty line, "—" or "* * *") are not rendered: `skipped_empty` in the reply has their uids. They are in no export either, and `GET /api/chunks` gives them `has_word: false`.

The `outputs` of every render job count each requested line once: `requested` = `done` + `failed` (no clip, or one that failed its check, also when another render gave the line a newer clip since) + `cancelled` (not rendered before the cancel) + `skipped` (without a speaker or without text) + `invalidated` (changed meanwhile). `reasons` says why for each uid that is failed, skipped or invalidated, and for each that is done but whose clip was not checked (none while the clip checks are off). The job ends when its own clips are checked, that of a single line too. `attempts` is the number of renders, retries included. The job is `failed` when a line failed or the render broke off, and `cancelled` when it was stopped; skipped and invalidated lines alone leave it `succeeded`.

```bash
# Compare the lines with the whole book (stored; ?force=true compares again although nothing changed)
curl http://127.0.0.1:4200/api/text_check

# Approve differences by their id in the text check; the note is required
curl -X POST http://127.0.0.1:4200/api/text_check/approve \
  -H "Content-Type: application/json" \
  -d '{"ids": ["<id>"], "note": "typo in the book"}'

# Correct the line of one difference by the book
curl -X POST http://127.0.0.1:4200/api/text_check/put_back \
  -H "Content-Type: application/json" \
  -d '{"id": "<id>"}'

# Get all chunks. check_blocks: whether the check of a rendered line's clip keeps it out of a final (never while
# tts.check_clips is off)
curl http://127.0.0.1:4200/api/chunks

# Update a chunk
curl -X POST http://127.0.0.1:4200/api/chunks/<uid> \
  -H "Content-Type: application/json" \
  -d '{"text": "Updated dialogue", "instruct": "Excited, bright energy."}'

# Insert an empty chunk after this one
curl -X POST http://127.0.0.1:4200/api/chunks/<uid>/insert

# Delete a chunk, and put it back with "deleted", "after_uid" and "before_uid" of the reply ("after_uid" null: it was
# the first chunk, and "before_uid" names the one that stands there now)
curl -X DELETE http://127.0.0.1:4200/api/chunks/<uid>
curl -X POST http://127.0.0.1:4200/api/chunks/restore \
  -H "Content-Type: application/json" \
  -d '{"chunk": <deleted>, "after_uid": "<after_uid>", "before_uid": "<before_uid>"}'

# Lines whose speaker does not fit the dialogue marks of the book
curl http://127.0.0.1:4200/api/speaker_checks

# Mark the speaker of a line as fine ("ok": false takes the mark back)
curl -X POST http://127.0.0.1:4200/api/chunks/<uid>/speaker_ok \
  -H "Content-Type: application/json" \
  -d '{"ok": true}'

# Give lines of one speaker another speaker
curl -X POST http://127.0.0.1:4200/api/speakers/relabel \
  -H "Content-Type: application/json" \
  -d '{"old": "JIM", "new": "JAMES", "uids": ["<uid>"]}'

# Generate audio for single chunk
curl -X POST http://127.0.0.1:4200/api/chunks/<uid>/generate \
  -H "Content-Type: application/json" \
  -d '{"voice_revision": "<X-Voices-Revision>"}'

# Standard batch render (parallel individual calls)
curl -X POST http://127.0.0.1:4200/api/generate_batch \
  -H "Content-Type: application/json" \
  -d '{"uids": ["<uid>", "<uid>"], "chunks_version": "<X-Chunks-Version>", "voice_revision": "<X-Voices-Revision>"}'

# Fast batch render (batched TTS calls, much faster)
curl -X POST http://127.0.0.1:4200/api/generate_batch_fast \
  -H "Content-Type: application/json" \
  -d '{"uids": ["<uid>", "<uid>"], "chunks_version": "<X-Chunks-Version>", "voice_revision": "<X-Voices-Revision>"}'

# Merge all chunks into final audiobook (409 while lines are missing, out of date or, with the
# clip checks on, not checked: "unready" names them)
curl -X POST http://127.0.0.1:4200/api/merge

# Merge a partial preview without the missing lines
curl -X POST http://127.0.0.1:4200/api/merge \
  -H "Content-Type: application/json" \
  -d '{"allow_partial": true}'

# Check rendered clips that were never checked, also while the clip checks are off (409 when the project has no lines).
# The outputs of its job have the number of clips "checked", "failed", "uncertain" (the check cannot tell: listen to
# them), "unchecked" and "invalidated" (the line was deleted or got another clip before the check, which is no failure);
# the job is failed when clips could not be checked. The body names the lines ({"uids": [...]}); {} means all of them
curl -X POST http://127.0.0.1:4200/api/check_clips \
  -H "Content-Type: application/json" \
  -d '{}'

# Accept clips as they are (failed, uncertain or unchecked), with a note. Each line names the take (clip_version) and the
# check state that you saw; a line that has another one now is refused. Each acceptance holds for that take only, and one
# given to a clip that nobody had heard ends when a later check fails it.
# `accepted` and `already` (satisfied before) in the reply; 409 with `refused` {uid: why} changes nothing
curl -X POST http://127.0.0.1:4200/api/chunks/accept \
  -H "Content-Type: application/json" \
  -d '{"takes": {"<uid>": {"take": "<clip_version>", "state": "unverified"}}, "note": "listened to them"}'

# What the check of a line's clip heard, word by word
curl http://127.0.0.1:4200/api/chunks/<uid>/check_review

# Accept for the whole book what the check heard in the place of a code that it is uncertain about ("confirmable" of
# GET /api/chunks/<uid>/check_review); `passed` in the reply: the lines that pass by it now. DELETE with the take and a
# pair of "confirmed" takes a hearing back (`uncertain`: the lines that do not pass any more). 409 for another take or
# pair than the review shows
curl -X POST http://127.0.0.1:4200/api/chunks/<uid>/confirm_hearing \
  -H "Content-Type: application/json" \
  -d '{"take": "<clip_version>", "identifier": "<identifier>", "heard": "<heard form>"}'
```

### Projects
A saved project holds the book, script, voices, rendered clips, exports and settings. A new script, the reviews, new descriptions of voices, a new voice for a speaker, persona generation (not with `discovery_only` or `compile_only`, which design no voices), the change to a multi-voice book, opening a project and uploading another book first save the working project as an `auto-...` revision (the 10 newest are kept). While a script or review run is going on, the lines and clips cannot be changed (409), since the run replaces them. While `config.json` or `voice_config.json` is damaged, everything that needs it is refused (409) and the file is left as it is: open a saved project, or fix the file. A damaged `text_check.json` stops only the text check, rendering and export, a damaged `exports/exports.json` only the exports, and a damaged `persona_lines.json` or `persona_progress.json` only persona generation; a project is saved without them, and `left_out` of the reply names them.

```bash
# List saved projects
curl http://127.0.0.1:4200/api/projects

# Save the working project (409 when the name is taken, unless "overwrite" is true)
curl -X POST http://127.0.0.1:4200/api/projects/save \
  -H "Content-Type: application/json" \
  -d '{"name": "my-novel", "overwrite": false}'

# Open a saved project; the reply's backup names the project it replaced, and changed_clips counts the
# lines to render again because their clips were changed after the project was saved
curl -X POST http://127.0.0.1:4200/api/projects/my-novel/open

# Delete a saved project
curl -X DELETE http://127.0.0.1:4200/api/projects/my-novel

# Download the script lines as JSON
curl -OJ http://127.0.0.1:4200/api/script/export
```

### Persona Generation
Descriptions and voices in one run, for scripts of your own. The page uses `/api/voices/describe` and `/api/voices/create` instead.

```bash
# Generate personas (LLM + VoiceDesign, assigns clone voices automatically)
curl -X POST http://127.0.0.1:4200/api/generate_personas

# Generate personas in advanced mode with custom batch size
curl -X POST http://127.0.0.1:4200/api/generate_personas \
  -H "Content-Type: application/json" \
  -d '{"advanced": true, "batch_size": 40}'

# Only for the speakers that have no usable voice (not together with "speakers"). Without it, changed lines or
# settings give all generated voices anew
curl -X POST http://127.0.0.1:4200/api/generate_personas \
  -H "Content-Type: application/json" -d '{"advanced": true, "new_only": true}'

# In stages, for an LLM and a voice design server that share one GPU: only the LLM's part, then only the voices.
# design_only fails when the lines, the guide or the settings changed since ("the compiled personas are stale")
curl -X POST http://127.0.0.1:4200/api/generate_personas \
  -H "Content-Type: application/json" -d '{"advanced": true, "compile_only": true}'
curl -X POST http://127.0.0.1:4200/api/generate_personas \
  -H "Content-Type: application/json" -d '{"advanced": true, "design_only": true}'

# How far the last run got, and whether its lines and compiled personas are those of now. Reply:
# {"stage": "none" | "discovered" | "compiled" | "designed", "speakers": [...], "lines_current": true, "compile_current": true}
curl http://127.0.0.1:4200/api/personas/status
# The same for a run with "new_only"
curl "http://127.0.0.1:4200/api/personas/status?new_only=true"

# Check persona generation status. A run that designs voices succeeds only when every speaker it was asked for has a
# voice; "without_voice" in its outputs names the others
curl http://127.0.0.1:4200/api/status/persona

# Cancel persona generation (job_id: of its reply or its status)
curl -X POST http://127.0.0.1:4200/api/jobs/job_id_here/cancel
```

### Designed Voices
```bash
# The same as a job: its outputs are the reply of the preview
curl -X POST http://127.0.0.1:4200/api/voice_design/sample \
  -H "Content-Type: application/json" \
  -d '{"description": "A warm, deep male voice", "sample_text": "Hello world."}'

# Preview a voice from text description
curl -X POST http://127.0.0.1:4200/api/voice_design/preview \
  -H "Content-Type: application/json" \
  -d '{"description": "A warm, deep male voice", "sample_text": "Hello world."}'

# Save a preview as a designed voice (preview_file: the file name in the preview's audio_url;
# or copy_of: the id of a designed voice to copy)
# (422 with the reason for a preview that clone voices cannot use, as for an upload or a voice of the book)
curl -X POST http://127.0.0.1:4200/api/voice_design/save \
  -H "Content-Type: application/json" \
  -d '{"name": "warm_narrator", "description": "A warm, deep male voice", "sample_text": "Hello world.", "preview_file": "preview_file_here.wav"}'

# Change a designed voice in place. With preview_file (else null) it gets new audio, and so do the
# clone voices that use it: the reply names them (moved) and the backup made before
curl -X PUT http://127.0.0.1:4200/api/voice_design/voice_id_here \
  -H "Content-Type: application/json" \
  -d '{"name": "warm_narrator", "description": "A warm, deep male voice", "text": "Hello world.", "preview_file": null}'

# List saved designed voices
curl http://127.0.0.1:4200/api/voice_design/list

# Delete a designed voice (its audio stays while a speaker uses it)
curl -X DELETE http://127.0.0.1:4200/api/voice_design/voice_id_here
```

### Deferred Features
The endpoints of features that are not available in this release (`/api/lora/*`, `/api/dataset_builder/*` and `/api/preparer/*`, and `/api/status/` of their tasks) answer 404 with the reason.

### Audio Download
```bash
# Download audiobook (404 without a final merge; 409 when the book changed since, or cannot be a final any more)
curl http://127.0.0.1:4200/api/audiobook --output audiobook.mp3

# All finals and previews: path, date, length, whether each is "current" (only a current final can be downloaded) and
# why not ("outdated"), and its copy in the audiobook folder
curl http://127.0.0.1:4200/api/exports

# One of them, also an outdated one, under the name of its copy: final or preview, and mp3, m4b or audacity
curl -OJ http://127.0.0.1:4200/api/exports/preview/m4b/download

# The title, author, narrator, year and description of the M4B; what is left out keeps its value
curl http://127.0.0.1:4200/api/project/details
curl -X PUT http://127.0.0.1:4200/api/project/details \
  -H "Content-Type: application/json" \
  -d '{"title": "My Book", "author": "Name"}'

# The cover picture of the M4B: set it, or remove it
curl -X POST http://127.0.0.1:4200/api/m4b_cover -F "file=@cover.jpg"
curl -X DELETE http://127.0.0.1:4200/api/m4b_cover

# The M4B audiobook with chapters: start its job (all fields may be left out), then download it
curl -X POST http://127.0.0.1:4200/api/merge_m4b \
  -H "Content-Type: application/json" \
  -d '{"title": "My Book", "author": "Name", "narrator": "Name", "year": "2026", "description": "", "per_chunk_chapters": false}'
curl http://127.0.0.1:4200/api/audiobook_m4b --output audiobook.m4b

# A preview (of "allow_partial"), or a final MP3 or M4B to listen to, also an outdated one: "path" of /api/exports
curl http://127.0.0.1:4200/exports/mp3/name_here.mp3 --output preview.mp3

# Export to Audacity (per-speaker tracks + LOF + labels)
curl -X POST http://127.0.0.1:4200/api/export_audacity

# Its state, by the job_id of the reply
curl http://127.0.0.1:4200/api/jobs/job_id_here

# Download the zip, once the job has succeeded
curl http://127.0.0.1:4200/api/export_audacity --output audacity_export.zip
```

## Python Integration

```python
import time
import requests

BASE = "http://127.0.0.1:4200"

def run(path, **body):
    """Start work and wait for the end of its job. Raises when it was refused or did not succeed."""
    reply = requests.post(f"{BASE}{path}", json=body)
    if not reply.ok:
        raise SystemExit(reply.json())  # why nothing was started, e.g. route_errors
    while True:
        job = requests.get(f"{BASE}/api/jobs/{reply.json()['job_id']}").json()
        if job["state"] not in ("queued", "running"):
            break
        time.sleep(2)
    if job["state"] != "succeeded":
        raise SystemExit(f"{path}: {job['state']}: {job['error']} {job['outputs']}")
    return job["outputs"]

# Upload and generate script
with open("mybook.txt", "rb") as f:
    book = requests.post(f"{BASE}/api/upload", files={"file": f}).json()

run("/api/generate_script", source_id=book["source_id"], only_failed=False)

# Configure voices. Every speaker needs one, or rendering answers 409 and renders nothing
voices = requests.get(f"{BASE}/api/voices")
speakers = [v["name"] for v in voices.json()]
voice_config = {name: {"type": "custom", "voice": "Aiden", "character_style": ""} for name in speakers}
voice_config["NARRATOR"] = {"type": "custom", "voice": "Ryan", "character_style": "calm narrator"}
saved = requests.post(f"{BASE}/api/save_voice_config",
                      json={"revision": voices.headers["X-Voices-Revision"], "voices": voice_config}).json()

# Fast batch render all chunks
chunks = requests.get(f"{BASE}/api/chunks")
lines = run("/api/generate_batch_fast", uids=[c["uid"] for c in chunks.json()],
            chunks_version=chunks.headers["X-Chunks-Version"], voice_revision=saved["revision"])
print(f"{lines['done']} of {lines['requested']} lines done")
run("/api/merge")

# Download
with open("output.mp3", "wb") as f:
    f.write(requests.get(f"{BASE}/api/audiobook").content)

# Export to Audacity
run("/api/export_audacity")
with open("audacity_export.zip", "wb") as f:
    f.write(requests.get(f"{BASE}/api/export_audacity").content)
```

## JavaScript Integration

```javascript
const BASE = "http://127.0.0.1:4200";

// Start work and wait for the end of its job. Throws when it was refused or did not succeed
async function run(path, body = {}) {
  const res = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const reply = await res.json();
  if (!res.ok) throw new Error(JSON.stringify(reply));  // why nothing was started, e.g. route_errors
  while (true) {
    const job = await (await fetch(`${BASE}/api/jobs/${reply.job_id}`)).json();
    if (job.state === "succeeded") return job.outputs;
    if (job.state !== "queued" && job.state !== "running") throw new Error(`${path}: ${job.state}: ${job.error}`);
    await new Promise(r => setTimeout(r, 2000));
  }
}

// Upload file
const formData = new FormData();
formData.append("file", fileInput.files[0]);
const upload = await fetch(`${BASE}/api/upload`, { method: "POST", body: formData });
const { source_id } = await upload.json();

// Generate script
await run("/api/generate_script", { source_id, only_failed: false });

// Configure and generate. Every speaker needs a voice, or rendering answers 409 and renders nothing
const voices = await fetch(`${BASE}/api/voices`);
const speakers = await voices.json();
const voiceConfig = Object.fromEntries(speakers.map(v => [v.name, { type: "custom", voice: "Aiden" }]));
voiceConfig.NARRATOR = { type: "custom", voice: "Ryan", character_style: "calm" };
const saved = await (await fetch(`${BASE}/api/save_voice_config`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ revision: voices.headers.get("X-Voices-Revision"), voices: voiceConfig })
})).json();

// Fast batch render all chunks
const chunks = await fetch(`${BASE}/api/chunks`);
const uids = (await chunks.json()).map(c => c.uid);
const lines = await run("/api/generate_batch_fast", {
  uids, chunks_version: chunks.headers.get("X-Chunks-Version"), voice_revision: saved.revision,
});
console.log(`${lines.done} of ${lines.requested} lines done`);

// Merge into final audiobook
await run("/api/merge");

// Export to Audacity
await run("/api/export_audacity");
// Download zip from GET /api/export_audacity
```

## LLM Models

Tested: **Qwen4-35B-A3B** (Unsloth UD-Q4_K_M) with llama.cpp, thinking off, as the notebook starts it. Non-thinking models work best. These are not tested with this release:

- **Qwen3-next** (80B-A3B-instruct)
- **Gemma3** (27B)
- **Qwen2.5**, **Qwen3** (non-thinking variant)
- **Llama 3.1/3.2**
- **Mistral/Mixtral**

**Thinking models** (DeepSeek-R1, GLM4-air, etc.) can interfere with JSON output. If you must use one, add `<think>` to **Banned words** in **Settings**, **Script** to turn it off.

## Troubleshooting

### Script generation fails
- Check that the LLM server is running (with the notebook: `.local_run/llama_server.log`)
- Verify model name matches what's loaded
- Try a different model - some struggle with JSON output

### Model download fails or is very slow
- The models download from Hugging Face on first use
- If downloads are slow or fail due to network restrictions (common in mainland China), set the environment variable `HF_ENDPOINT=https://hf-mirror.com` before you start the app
- If you hit rate limits, create a free [Hugging Face account](https://huggingface.co/join) and set `HF_TOKEN` to your access token
- Downloads resume automatically if interrupted — just restart the app

### Recording fails
- The reason stands at the line and on the card of the work; **Show log** has more
- For Drama 3, `GET /api/readiness?features=drama3` says whether its server works
- Close other programs that use the GPU
- A speaker without a usable voice is refused before the recording, with the reason. For a recording of your own, check the clip and its words

### Recording is slow
- Raise **Most lines in a group** if the GPU memory allows (Qwen voices only)
- Record all lines together, not one at a time

### Out of memory errors
- Lower **Most lines in a group**; a line that runs out of memory alone needs a shorter text or a lower **Longest recording of a line**
- Close other GPU-intensive applications

### An MP3 or M4B export fails
ffmpeg needs the encoders `libmp3lame` and `aac`. Conda's ffmpeg on Windows often lacks the first; the notebook's Step 2 installs one that has both. `GET /api/readiness?features=export` checks it.

### Audio quality issues
- Use a clear reference clip without background noise (up to 30 s for Drama 3)
- Try another **Seed** for ready-made voices

### Mojibake characters in output
- The system automatically fixes common encoding issues
- If problems persist, ensure your input text is UTF-8 encoded

## Prompt Customization

LLM prompts are stored in plain-text files, one folder per book language (`prompts/English/`, `prompts/Russian/`), split into system prompt and user prompt sections by a `---SEPARATOR---` delimiter. Both ask for the same result, but each has rules and examples of its own, such as how speech is marked (quotation marks in English, dialogue dashes in Russian) and how names are spelled:

- **`default_prompts.txt`** — Prompts for script generation (annotation)
- **`review_prompts.txt`** — Prompts for script review (error correction)
- **`persona_prompts.txt`** — Prompts for the descriptions of voices

**How it works:**
- The **Language of the book** chooses the folder. Each run's log names the file of every prompt it uses
- `app/default_prompts.py`, `app/review_prompts.py` and `app/persona_prompts.py` read their respective files
- Prompts hot-reload from disk on every request, so edits take effect immediately without restarting the app
- `config.json` stores user overrides for generation prompts — when its prompt fields are empty, the file defaults are used. A prompt that equals the one shipped for any language is saved as empty, so only prompts you changed are stored
- **Back to the default** in **Settings**, **Prompts** takes the prompt of the file again (`/api/default_prompts`)

**To customize prompts:**
1. **For your settings:** Edit them in **Settings**, **Prompts**
2. **For everyone who uses this folder:** Edit the files in `prompts/<language>/` — changes are picked up on the next request

## Project Structure

```
knyholos-audiobook/
├── app/
│   ├── app.py                     # FastAPI server
│   ├── jobs.py                    # The background jobs: what runs, what may run beside it, how each one ended
│   ├── activity.py                # What happened, for the log of the page
│   ├── model_manager.py           # Which models a job opens and closes
│   ├── local_models.py            # The servers of the models: their files, commands, start and stop
│   ├── paths.py                   # The data root and the config file
│   ├── config_store.py            # What this release offers; every setting with its default; reads, checks and writes config.json
│   ├── utils.py                   # Shared utilities (atomic JSON writes, LLM requests)
│   ├── generate_script.py         # LLM script annotation
│   ├── book_structure.py          # Scene breaks and headings
│   ├── character_guide.py         # Whole-book character guide
│   ├── script_check.py            # Word-for-word checks of LLM replies
│   ├── failed_parts.py            # The parts of a script that the LLM could not script, for their retry
│   ├── script_stages.py           # What a script and its review were made from
│   ├── script_live.py             # The script while it is made
│   ├── review_script.py           # LLM script review (second pass)
│   ├── review_changes.py          # Which lines the review gave another speaker
│   ├── text_integrity.py          # Comparison of the whole book with the lines
│   ├── speaker_checks.py          # Checks of the speakers against the dialogue marks of the book
│   ├── speaker_names.py           # How the names of speakers are compared
│   ├── generate_personas.py       # Descriptions of the voices by the LLM; persona generation
│   ├── persona_stages.py          # The lines, checkpoint and status of persona generation
│   ├── voice_descriptions.py      # How each speaker should sound and what the sample says
│   ├── voice_maker.py             # Voices from the descriptions
│   ├── voice_assets.py            # Reference clips and the two voice libraries
│   ├── ref_check.py               # Reference clip trimming; what TinyASR hears in a clip
│   ├── default_prompts.py         # Generation prompt loader (prompts/<language>/default_prompts.txt)
│   ├── review_prompts.py          # Review prompt loader (prompts/<language>/review_prompts.txt)
│   ├── persona_prompts.py         # Persona prompt loader (prompts/<language>/persona_prompts.txt)
│   ├── project.py                 # Chunk management & batch generation
│   ├── project_store.py           # Saved projects and automatic backups
│   ├── exports.py                 # The finished files and their list
│   ├── audiobook_folder.py        # The folder that gets a copy of each finished file
│   ├── routing.py                 # Which engine renders a voice, for every render, check and signature
│   ├── render_request.py          # What an engine gets for a line
│   ├── tts.py                     # TTS engine
│   ├── drama3_tts.py              # Client of the Drama 3 server
│   ├── audiocpp_design.py         # Client of the voice design server
│   ├── audiocpp_http.py           # Requests to an audio.cpp server, for both clients
│   ├── devices.py                 # The GPU of the models in the app, and its memory
│   ├── runtime_stages.py          # Which process and card serve each stage
│   ├── readiness.py               # Whether the features that a run needs work, up to a test clip
│   ├── clip_check.py              # Whether a rendered clip speaks its line
│   ├── spoken_forms.py            # How numbers, acronyms and abbreviations are spoken
│   ├── tinyasr.py                 # TinyASR, the speech recognition of the clip checks (CPU)
│   ├── tinyasr_wasm/              # Its WebAssembly module, the source of that and how to build it
│   ├── server_process.py          # Which process a server is, and how to stop only that one
│   ├── stage_plan.py              # Local notebook: the stages that a choice needs, and the memory and disk of each
│   ├── stage_runner.py            # Local notebook: runs them through the API
│   ├── train_lora.py              # LoRA training (not available in this release)
│   ├── knyholos_preparer.py       # Dataset preparer (not available in this release)
│   ├── hf_utils.py                # Download of LoRA presets (not available in this release)
│   ├── config.json                # Runtime configuration (gitignored)
│   ├── static/app/                # The built page (source: web/)
│   ├── test_api.py                # API tests (on their own temporary server)
│   ├── test_pipeline_checks.py    # Unit tests (no server or models)
│   ├── test_persona_names.py      # Unit tests of the persona names
│   ├── test_support.py            # The temporary data root of the unit tests
│   ├── test_data/                 # Clips for the unit tests
│   └── requirements.txt           # Python dependencies
├── builtin_lora/                  # Pre-trained LoRA voice presets (not available in this release)
├── dataset_builder/               # Dataset builder projects (not available in this release; gitignored)
├── designed_voices/               # Designed voices (gitignored)
├── clone_voices/                  # Uploaded reference clips (gitignored)
├── lora_datasets/                 # LoRA training datasets (not available in this release; gitignored)
├── lora_models/                   # Trained LoRA adapters (not available in this release; gitignored)
├── projects/                      # Saved projects and automatic backups (gitignored)
├── uploads/                       # Uploaded books (gitignored)
├── voicelines/                    # Rendered clips (gitignored)
├── exports/                       # Finished audiobooks and previews (gitignored)
├── audiobooks/                    # Their copies under the title of the book, unless you chose another folder (gitignored)
├── prompts/                       # LLM prompts for script generation, review and personas, per language
├── web/                           # The source of the page (Svelte)
├── qualification/                 # The checks of this release and their results
├── knyholos_local_steps_run.ipynb # Local single-GPU notebook (Windows)
├── knyholos_colab_run.ipynb       # Google Colab notebook
├── knyholos_kaggle_run.ipynb      # Kaggle notebook
├── VOICE_REFERENCE.md             # Words for voice descriptions and directions
├── lora.md                        # LoRA training guide (not available in this release)
├── Dockerfile, docker-compose.yml # Docker image (not tested in this release)
├── install.js, start.js, update.js, reset.js, torch.js # Pinokio scripts (not tested in this release)
├── pinokio.js, pinokio.json       # Pinokio menu and metadata
├── icon.png                       # Icon of the page and of Pinokio, made from .github/images/icon.svg
├── TODO.md                        # Ideas and known problems
├── LICENSE
└── README.md, README_UA.md
```

## Acknowledgements

- [Finrandojin](https://github.com/Finrandojin): [Alexandria](https://github.com/Finrandojin/alexandria-audiobook), the project that Knyholos is a fork of

Contributors to Alexandria whose work is in Knyholos:

- [Ayush Naphade](https://github.com/aayushnaphade) — Persona generation, speaker alias resolution, and contextual script review ([PR #42](https://github.com/Finrandojin/alexandria-audiobook/pull/42)). Check out his project [Lily](https://lily.rayoneai.in/) — looking forward to seeing where it goes!
- [Michii](https://github.com/on22s) — System Health Dashboard with real-time GPU/disk monitoring ([PR #45](https://github.com/Finrandojin/alexandria-audiobook/pull/45)), cross-platform subprocess runner ([PR #46](https://github.com/Finrandojin/alexandria-audiobook/pull/46)), Voice Training Dataset Preparer tab ([PR #47](https://github.com/Finrandojin/alexandria-audiobook/pull/47))

## License

[MIT](LICENSE). Alexandria is Copyright (c) 2026 Finrandojin.

### Third-Party Licenses

- [qwen_tts](https://github.com/Qwen/Qwen3-TTS) — Apache License 2.0, Copyright Alibaba Qwen Team
- [TinyASR](https://github.com/dkaraush/tinyasr) — Apache License 2.0 ([copy](app/tinyasr_wasm/LICENSE)). `app/tinyasr_wasm/tinyasr.wasm` is built from it, changed so that two of its modules (`model`, `text`) are public. Its [model](https://huggingface.co/TelegramMessenger/TinyASR), Apache License 2.0 too, is downloaded and not part of this repository
