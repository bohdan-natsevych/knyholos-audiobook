<img src=".github/images/icon.svg" width="120" alt="Knyholos icon: an open book with sound bars above it">

# Knýholos: Multi-Voice Audiobook Generator

English | [Українська](README_UA.md)

Turns a book into an audiobook with a voice for each character, or with one narrator. An LLM splits the text into lines with speakers and voice directions, Fish Audio Drama 3 or Qwen3-TTS speaks them, and a browser-based editor lets you fix every line before the export.

*Knyholos* is Ukrainian: «книга» (book) + «голос» (voice).

> **A fork of Alexandria:** Knyholos is based on [Alexandria](https://github.com/Finrandojin/alexandria-audiobook) by [Finrandojin](https://github.com/Finrandojin) and is developed separately. Please report problems of Knyholos here, not to the original project.

## About This Fork

Knyholos focuses on reading a book **verbatim**, with Russian as the main target language. Changes from Alexandria:

- **Word-for-word script** - Every LLM reply (script and review) must reproduce its source text word for word; a word that a script reply changed is put back as the book has it, a rejected script chunk is retried as halves, and a cut-off reply is never accepted. The whole book is compared with the lines after every step, and rendering and export wait until each difference is fixed or approved. Attribution tags ("сказал он") stay in the text as NARRATOR lines instead of being dropped.
- **Book structure** - Scene breaks (`***`) and headings are found before any LLM call. They never go to the LLM, chunks never span them, a scene break adds a longer pause and a heading starts an M4B chapter.
- **Character guide** - Before the first script chunk, the LLM builds a whole-book guide of characters and their names (`character_guide.json`), so each chunk can resolve "he", nicknames and unnamed references. Script, review, personas and the Editor's speaker checks all read it, but only the guide of the current book.
- **Safer review** - The reviewer sees the book passage and the relevant guide entries for each batch. A partial review saves what succeeded and retries only the failed ranges next time (`review_result.json`).
- **Russian voices** - Clone voices are rendered by default with [Fish Audio Drama 3](https://huggingface.co/Jmica/Drama-3-GGUF) (Q4_K_S GGUF) on an [audio.cpp](https://github.com/0xShug0/audio.cpp) server (`tts.drama3_url`, default `http://127.0.0.1:8035`). Each line is sent as `[direction] text`, the direction coming from its instruct, so whispering, shouting, crying and laughing are performed; the text is plain (no stress marks), and the server renders one line at a time. Speech recognition ([TinyASR](https://github.com/dkaraush/tinyasr), on the CPU) hears every Drama 3 clip in full, and the app re-renders lines that end early, miss or repeat words, or are drawn out. Qwen3-TTS Base remains selectable.
- **Persona voices** - Each persona gets several designed reference takes of 260-340 characters (about 20-30 s) in the character's calm, usual tone; the app keeps the one whose speech, as TinyASR hears it, matches its text. When no take matches 80%, the voice still gets the best take, and its card shows a **Text match** badge with a **Fix** button to listen to every take and choose the take and its text (the script's or what was heard). Clone voices keep a short stable `voice_traits` description, which Qwen and Drama 3 clones add to each line's direction when **Clone Voice Instructions** is "line emotion + stable voice traits".
- **Reliable rendering** - Every chunk has a permanent id, and every clip records what produced it. Lines whose text, voice or engine changed show as pending; merge and exports refuse missing or out-of-date audio unless you confirm a partial preview. A clip that hits the token limit fails instead of being cut off silently.
- **Checkpoints** - Script, review and persona stages resume after a crash only when the input, model, prompts and settings are unchanged.
- **Local notebook** - `knyholos_local_steps_run.ipynb` runs the whole pipeline on one Windows PC with a 12 GB NVIDIA GPU and llama.cpp (see [Option A](#option-a-local-notebook-windows-one-nvidia-gpu)).

## What This Release Supports

Everything here was run on one PC (see [Requirements](#requirements)). **Tested** means: run with real models, the words of the lines compared with the book, the clips checked by speech recognition, and the finished files compared with the lines by a program. It does not mean that a person listened: of the test books only the lines that the clip check was unsure of were heard. All results are in [qualification/results/](qualification/results/README.md).

| What | Choices | What was run |
|------|---------|--------------|
| Language of the book | Russian, English | Two short books in each ([one narrator](qualification/results/G3.md), [a voice per character](qualification/results/G4.md)) |
| Narration | One narrator, or a voice for each character | Two books each ([G3](qualification/results/G3.md), [G4](qualification/results/G4.md)) |
| Engine for clone voices | Fish Audio Drama 3, Qwen3-TTS Base | Qwen in both languages. Drama 3 on Russian books with several voices, and with one narrator only on two short texts, one in each language; **no English book was made with it** ([G4](qualification/results/G4.md), [install](qualification/results/install.md)) |
| Where a voice comes from | Personas, a clip you give, a voice designed once, a Qwen preset | Each at least once ([G3](qualification/results/G3.md), [G4](qualification/results/G4.md)) |
| Preset voices | Aiden, Dylan, Eric, Ono_anna, Ryan, Serena, Sohee, Uncle_fu, Vivian | One sentence each, in both languages ([G3](qualification/results/G3.md)); one book with Aiden |
| Review of the script | None, ordinary, contextual | Ordinary on an English book, contextual on a Russian one ([G4](qualification/results/G4.md)); a book with one narrator has no review |
| Book files | TXT, Markdown, EPUB | One book or more of each ([G3](qualification/results/G3.md), [G4](qualification/results/G4.md)) |
| Finished files | MP3, M4B with chapters, Audacity zip | Compared with the lines ([G6](qualification/results/G6.md)). The zip was not opened in Audacity |
| Saving, cancelling, resuming | Projects, cancel, a restart after a crash | Mostly with fake model servers ([G1](qualification/results/G1.md), [G2](qualification/results/G2.md), [G5](qualification/results/G5.md)) |
| PC | Windows 10/11 (tested on 11), one NVIDIA GPU with 12 GB (RTX 3060), 48 GB of RAM, started by the local notebook | |

### Not Available in This Release

Other languages than English and Russian (Auto included), an external Gradio TTS server, LoRA voices and their training, voices designed anew for every line (`design`), the dataset builder and the dataset preparer. The page does not offer them, and the API refuses them.

- A `config.json` that names one of them is reported as invalid; check the settings and click **Save Configuration**
- A voice of such a type stays in the project and its card says so, until you choose another type or an alias, or **Generate Personas** gives its speaker a new voice (the log names it, and the backup made before has the old one). Until then its lines are not rendered
- Datasets and adapters that are already on disk are kept
- Rendering on AMD (ROCm), Apple (MPS) or the CPU alone is not available either

### Not Tested in This Release

Pinokio, Google Colab, Kaggle, Docker, Linux, macOS, other graphics cards, other LLMs and LLM servers, and voice design inside the app (PyTorch).

## Screenshots

| Setup | Script |
|-------|--------|
| ![Setup tab](.github/images/setup.png) | ![Script tab](.github/images/script.png) |
| **Voices** | **Editor** |
| ![Voices tab](.github/images/voices.png) | ![Editor tab](.github/images/editor.png) |

## Features

### AI-Powered Pipeline
- **LLM over an API** - Scripts, reviews and personas come from an OpenAI-compatible server. Tested with llama.cpp; other servers and cloud APIs were not tested
- **Automatic Script Annotation** - LLM parses text into JSON with speakers, dialogue, and TTS instruct directions
- **LLM Script Review** - Optional second LLM pass that fixes common annotation errors: moves attribution tags out of dialogue into NARRATOR entries (word for word), splits misattributed narration/dialogue, checks the speaker of every character line, merges over-split narrator entries, and validates instruct fields
- **Persona Generation** - LLM analyzes the script to create voice descriptions for each character, then generates reference audio via VoiceDesign and assigns clone voices automatically — one click to go from script to fully-voiced cast
- **Speaker Aliases** - Map multiple speaker names to the same voice (e.g. "YOUNG ELENA" → "ELENA") so variants share a single voice configuration
- **Smart Chunking** - Groups consecutive lines by speaker (up to **Max Chunk Length**, default 500 chars) for natural flow; never across scene breaks or headings
- **Context Preservation** - Passes character roster, the last script entries, the preceding book text and the whole-book character guide between chunks for name and style continuity

### Voice Generation
- **Built-in TTS Engine** - Qwen3-TTS runs inside the app, for preset voices and Qwen clone voices
- **Clone Engines** - Clone voices are rendered by Fish Audio Drama 3 (on its own audio.cpp server) or by the built-in Qwen3-TTS
- **Languages** - English and Russian
- **Custom Voices** - 9 pre-trained voices with instruct-based emotion/tone control
- **Voice Cloning** - Clone a voice from a short reference clip and its transcript (up to 30 seconds for Drama 3)
- **Voice Designer** - Create new voices from text descriptions (e.g. "A warm, deep male voice with a calm and steady tone")
- **Batch Processing** - Renders many lines in one call of a Qwen model (measured speeds in [Performance](#performance))
- **Non-verbal Sounds** - LLM writes natural vocalizations ("Ahh!", "Mmm...", "Haha!") with context-aware instruct directions
- **Natural Pauses** - Configurable silence between speakers (default 500ms), same-speaker segments (default 250ms) and scene breaks (default 1500ms)

### Web UI Editor
- **Streamlined Interface** - 5-step core pipeline (Setup, Script, Voices, Editor, Result) plus the Voice Designer
- **Chunk Editor** - Edit speaker, text, and instruct for any line
- **Selective Regeneration** - Re-render individual chunks without regenerating everything
- **Batch Processing** - Optimized batch rendering with sub-batching for efficient GPU utilization
- **Live Progress** - Real-time logs and status tracking for all operations
- **Audio Preview** - Play individual chunks or sequence through the entire audiobook
- **Projects** - Save and open the complete project: book, script, voices, rendered clips and settings

### Export Options
- **Combined Audiobook** - Single MP3 with all voices and natural pauses
- **Individual Voicelines** - Separate WAV per line for DAW editing (Audacity, etc.)
- **Audacity Export** - One-click zip with per-speaker FLAC tracks, LOF project file, and labels for automatic multi-track import into Audacity
- **M4B Audiobook** - Chaptered M4B (AAC) with per-chunk or auto-detected chapter markers for audiobook players

## Requirements

This release was tested on one PC:

- Windows 11 (Windows 10 should work, but was not tested)
- One NVIDIA GPU with 12 GB (RTX 3060) and a driver that supports CUDA 12.8
- 48 GB of RAM: the LLM of the notebook (Qwen4-35B) took up to 38 GB. A book with one narrator needs no LLM
- Python 3.10-3.12 for the notebook's kernel, in VS Code
- Free disk space: about 70 GB of downloads for a multi-voice book with Drama 3, about 9 GB more for the Qwen voices of the app, and the Python environment
- An internet connection for the first downloads, and while you use the web page (it loads its styles from the internet)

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

Open `knyholos_local_steps_run.ipynb` in VS Code with a Python kernel of 3.10-3.12. Run Step 1, and Step 2 once (it installs the app). Step 3 starts the app and opens it in the browser; Steps 4-10 make the audiobook there, one stage at a time.

The notebook installs and runs everything on one PC: a llama.cpp server with Qwen4-35B-A3B for the LLM stages, audio.cpp servers with Qwen3-TTS VoiceDesign for the persona voices and Fish Audio Drama 3 for the character voices, and the app. You choose the book, its language and the voices in the web page. The GPU is shared, so each step starts only the servers that its stage needs, and downloads them the first time. Before the notebook starts a server, it checks the free GPU memory and disk space, and says what is missing; it stops only programs that it started itself. Every stage keeps its progress, so it goes on after a restart of the kernel or the PC. Models are kept in `knyholos_local_models/` next to the repo.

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

### 1. You Need an LLM Server Running First

Knyholos does **not** include an LLM: it connects to one over an API. A multi-voice book needs one for the script, the review and the personas; a book with one narrator needs none. The local notebook starts llama.cpp with Qwen4-35B-A3B, which is also the default setting:

| Server | Default URL | Tested |
|--------|-------------|--------|
| llama.cpp (started by the notebook) | `http://127.0.0.1:8080/v1` | Yes |
| [LM Studio](https://lmstudio.ai/) | `http://localhost:1234/v1` | No |
| [Ollama](https://ollama.ai/) | `http://localhost:11434/v1` | No |
| [OpenAI API](https://platform.openai.com/) | `https://api.openai.com/v1` | No |

If the LLM server is not running when you click "Generate Annotated Script", the run fails and its log on the page says why.

### 2. The First Run Downloads Models

The models are **not** part of the install:

- The Qwen3-TTS models of the app (preset voices, Qwen clone voices) and TinyASR (the clip check) download from Hugging Face when they are used first, about 4 GB per Qwen model and 33 MB for TinyASR
- The local notebook downloads the LLM (about 35 GB), Drama 3 (about 25 GB) and voice design (about 4 GB) when a stage needs them
- Clone voices use Fish Audio Drama 3 by default, in every language, which needs its own audio.cpp server. Voice design also defaults to an audio.cpp server (Qwen3-TTS VoiceDesign bf16 GGUF). **Knyholos neither installs nor starts these servers, nor the LLM server.** The local notebook does. Without it you have to run them yourself. `GET /api/readiness` says whether a server answers with the model of the settings and makes audio
- While a model downloads or loads, a job stays "running" for a long time. The app's console shows the download (with the notebook: `.local_run/knyholos_server.log`)
- After the first download, models are cached and load in seconds

> **Tip:** If a download fails, check your internet connection, restart the app and try again: it goes on where it stopped.

### 3. The First Render Takes Longer

The first render after a start loads its model first.

### 4. VRAM Determines What You Can Do

On the tested 12 GB card the LLM, Drama 3 and voice design do not fit together. The notebook starts the servers that each stage needs and stops the others. If you run them yourself, run one GPU program at a time, and close games and other AI tools.

- If you run out of VRAM, reduce **Max Items/Batch** in the Setup tab
- Switching between voice types (Custom → Clone) unloads and reloads models, which frees VRAM for a while

### 5. Where to Look When Something Goes Wrong

The web page shows the log of each job. The full logs are files:

- `logs/<task>_<time>.log` in the Knyholos folder: one per script, review or persona run
- With the notebook, `.local_run/` has the logs of the servers (`llama_server.log`, `drama3_server.log`, `voice_design_server.log`) and of the app (`knyholos_server.log`)

For common issues and solutions, see [Troubleshooting](#troubleshooting).

---

## Quick Start

The interface is split into a **5-step core pipeline** (green tabs, numbered) and an **advanced tool**, the Voice Designer (blue tab, unnumbered). You only need the core pipeline to produce an audiobook.

### Core Pipeline

**Step 1 — Setup**
Configure your LLM connection and TTS engine. At minimum you need:
- **LLM Base URL**: the address of your LLM server. The default, `http://127.0.0.1:8080/v1`, is llama.cpp as the notebook starts it
- **LLM API Key**: Your API key (use `local` for local servers)
- **LLM Model Name**: The model to use (default `qwen4-35b-a3b`)
- **Language**: the book's language, Russian (default) or English
- **Clone Voice Engine**: Fish Audio Drama 3 (default, needs its own audio.cpp server) or Qwen3-TTS (built in)
- Click **Save Configuration** when done

**Step 2 — Script**
- Select your book file (.txt, .md, or .epub) using the file picker — it uploads automatically
- Click **Generate Annotated Script** — this sends the book to your LLM to split it into annotated chunks with speaker labels and voice directions
  - *(Optional)* Turn on **Single speaker mode** first to have one narrator read the whole book: no LLM is needed, and the book can have no review and no personas until you click **Convert to multi-voice**
- *(Optional)* Click **Review Script** or **Contextual Review** if the generated script has issues — a second LLM pass fixes speaker misattributions or formatting problems
- **Read the speakers in the Editor before you render.** The LLM gives some lines to the wrong speaker, and no check of the app sees it (in the tested books: 10.5% of the words of a Russian chapter, 2% of an English story)
- **Save Project** under **Projects** keeps the whole book (script, voices, clips and settings) to open later; **Download Script** saves the lines as JSON

**Step 3 — Voices**
Each character detected in the script gets a voice card. For each speaker:
- Choose a voice type: Custom Voice (easiest) or Voice Clone. For a voice from a description, design a reference in the Voice Designer, save it and pick it under Voice Clone
- For Custom Voice, pick from 9 presets (Ryan, Serena, Aiden, etc.) and optionally set a character style (e.g., "Heavy Scottish accent")
- A speaker without a voice is not rendered: no other voice stands in, and rendering its lines is refused with the reason
- **Generate Personas** — Click to have the LLM analyze the script, create voice descriptions for each character, generate reference audio, and assign clone voices automatically. Toggle "Advanced" for batch size control. This is the fastest way to assign unique voices to all characters. Another click keeps the voices that you chose. With **Only speakers without a voice** (ticked by default once a speaker has a voice) it keeps every other voice too; without it, changed lines, prompts or settings give the generated voices anew
- **Generate Selected** — A new voice for each speaker you ticked, whatever it has now, except one with an alias. The LLM describes it anew when a voice was already made from its description
- **Speaker Aliases** — Use the "Alias of" dropdown on any voice card to map a speaker to another character's voice (e.g., set "YOUNG ELENA" as alias of "ELENA"). Aliased speakers use the target's voice config during generation
- Changes save automatically — see [Voice Types](https://github.com/Finrandojin/alexandria-audiobook/wiki/Voice-Types) in the Wiki of Alexandria for guidance on each type

**Step 4 — Editor**
- Click **Render Pending** to generate audio for all chunks in batch. The render goes on when you close or reload the page, which then shows its **Cancel** and how it ended
- Listen to individual chunks or click **Play Sequence** to preview in order
- Edit any chunk's text, speaker, or instruct inline and regenerate it individually
- When satisfied, click **Merge All** to combine everything into the final audiobook

**Step 5 — Result**
- Listen to the finished audiobook in the browser and download it as MP3
- Export an M4B with chapters, or click **Export to Audacity** for per-speaker FLAC tracks

### Advanced Tool (Optional)

- **Designer** — Create new voices from text descriptions (e.g., "A warm elderly woman with a gentle raspy voice"). Save them to use as clone references in the Voices tab

## Web Interface

A new page is being built at `http://127.0.0.1:4200/next/`; to change it, see [web/README.md](web/README.md).

### Setup Tab
Configure connections to your LLM and TTS engine. If `config.json` has settings that are unknown or invalid, the tab names them and shows the valid ones, with defaults in place of the rest; check them and click **Save Configuration**. Until then everything that needs the settings is refused.

**TTS Settings:**
- **Device** - The NVIDIA GPU of the Qwen models that run in Knyholos: `auto` (recommended, the first one that PyTorch can use) or `cuda:<index>`. This release renders on no other device; an index that is not there is refused before a render, with the GPUs that are
- **Language** - The book's language, Russian (default) or English. It alone decides the prompts, speech, the clip checks and the comparison with the book, and which reference clips can be used: a clip designed or uploaded for a book in the other language renders nothing
- **Max Items/Batch** - The most lines that a Qwen model in Knyholos gets in one call (default: 12; higher = more VRAM usage). It gets fewer when fewer fit the free VRAM; 0 = as many as fit, 16 at most
- **Batch Seed** - Seed of every line whose voice has none of its own, however the line is rendered (empty or -1 = a new random seed for each render)
- **Compile Codec** - `torch.compile` of the codec of the Qwen models. **Leave it off on Windows**: it needs Triton, which PyTorch on Windows does not have
- **Sub-batching** - Also split batches by text length to reduce wasted GPU compute on padding (enabled by default)
- **Min Sub-batch Size** - Minimum chunks per sub-batch before allowing a split (default: 4)
- **Length Ratio** - Maximum longest/shortest text length ratio before forcing a sub-batch split (default: 5)
- **Speaker Change Pause** - Silence in milliseconds between different speakers during merge (default: 500)
- **Same Speaker Pause** - Silence in milliseconds when the same speaker continues during merge (default: 250)
- **Scene Break Pause** - Silence in milliseconds at a `***` scene break (default: 1500)
- **Clone Voice Engine** - Engine for clone voices, in every language: **Fish Audio Drama 3** (default; audio.cpp server, performs line directions, plain text, 30 s reference limit) or **Qwen3-TTS** (Base, follows instructions). Max Items/Batch, sub-batching and Max New Tokens do not affect Drama 3
- **Drama 3 Server URL** - Address of the audio.cpp server that runs Drama 3 (default `http://127.0.0.1:8035`)
- **Voice Design Engine** - Where Qwen3-TTS VoiceDesign runs for persona reference clips and the Designer: **on the audio.cpp server** (default; the bf16 GGUF from [audio-cpp/audio.cpp-gguf](https://huggingface.co/audio-cpp/audio.cpp-gguf), about 12x faster than PyTorch on an RTX 3060) or **in Knyholos (PyTorch)** (not tested with the real model in this release)
- **Voice Design Server URL** - Address of the audio.cpp server that runs voice design (default `http://127.0.0.1:8036`)
- **Clone Voice Instructions (Qwen, Drama 3)** - What local Qwen and Drama 3 clone voices receive besides the reference clip: line emotion only (default), line emotion + stable voice traits, or nothing. Changing it marks those lines pending, so you can render a few and compare
- **Clip check** - Speech recognition (TinyASR, on the CPU) checks each rendered line: its ending, or with Drama 3 the whole line (missing, repeated or drawn-out words). It compares words only: it cannot hear a wrong stress, loud distortion passes, and a repeated word or ending can pass too, often where only the ending is checked ([what was measured](qualification/results/G6.md#the-clip-check-with-tinyasr)). So listen to your book. Failed lines are re-rendered after the others up to **Check Retry Passes** times (0-3, default 3, the last time in halves). A clip that failed or is uncertain is heard once more in another way first: a pass counts, and only a defect heard twice is re-rendered. On by default. With the checks on, a final merge or export takes a clip only once its check passed or you accepted it. A clip that nobody heard, because TinyASR could not run or its check did not end, is "unchecked": press **Check Clips**, or accept such clips with a note (**Accept unchecked** in the Editor); every start queues those still unheard (**Cancel** under **Check Clips** stops it). With the checks off every rendered clip counts as checked, also one that failed before, and a check that waits is dropped; what was heard stays in the Editor as information. Turning the checks on queues the clips that nobody heard at once, and the rule holds again. An acceptance holds for that clip only: a new render needs a new check, and a clip accepted unchecked that a check fails later is listed again
- **Optimize Batch Order** - Group batch renders by voice type for GPU efficiency (on by default)
- **Max Chunk Length** - Longest chunk in characters (default: 500); longer lines are split at sentence or clause ends when the chunk list is rebuilt from the script
- **Max New Tokens** - Qwen audio tokens per line (~12.5 per second, default: 2048). A line that reaches it fails instead of being cut off silently

**Prompt Settings (Advanced):**
- **Generation Settings** - Chunk size and max tokens for LLM responses, **Review Batch Size** (script entries per review request, default 25), **Character Guide Section** (characters of book text per guide request, default 110000; 0 turns the guide off everywhere, also one that is already built), **Voice Takes per Persona** (reference takes designed per speaker, default 3) and **Merge consecutive narrator lines** (the review joins neighbouring narrator lines with the same direction, off by default)
- **LLM Sampling Parameters** - Temperature, Top P, Top K, Min P, and Presence Penalty. OpenAI and Gemini get no Top K, Min P and Banned Tokens, which they reject, and the reasoning models of OpenAI get no sampling parameters at all
- **Banned Tokens** - Comma-separated list of tokens to ban from LLM output (useful for disabling thinking mode on models like GLM4, DeepSeek-R1, etc.)
- **Prompt Customization** - System and user prompts used for script generation. The defaults are those of the book's language (`prompts/<language>/default_prompts.txt`); a prompt you changed stays when **Language** changes. They can be customized per-session in the UI. Click "Reset to Defaults" to reload the file-based defaults of the selected language (picks up edits without restarting the app)

### Script Tab
Upload a text file (.txt, .md, or .epub) and generate the annotated script. EPUB files are automatically converted to plain text on upload, in the reading order that the EPUB gives. An EPUB with chapters that are missing or that the app cannot read (their encoding, their format or their end is wrong) is refused with the names of these files, and so are a copy-protected EPUB and a file name that the file system cannot keep; the current book stays. The text of a .txt or .epub file is saved with HTML entities decoded (`&lt;` → `<`) and image markers such as `[Картинка: _4.jpg]` and soft hyphens removed, so they are not read aloud. The LLM converts your book into a structured JSON format with:
- Speaker identification (NARRATOR vs character names), including Russian dash-led dialogue. The default annotation and review prompts separate intervening narration from the same character's resumed speech; persona matching keeps Cyrillic names in their original script.
- Dialogue text with natural vocalizations (written as pronounceable text, not tags)
- Style directions for TTS delivery

Every script reply must reproduce its part of the book word for word. Words that a reply changed inside a line are put back as the book has them (up to three in a row, but only one at a time where the book's dialogue marks do not make them narration), and narration it left out between two lines goes back to the narrator; a reply with any other difference is rejected, and the part is retried as halves. A part that stays rejected keeps its text as NARRATOR lines and the log ends with `PARTIAL SCRIPT`. While there are such lines, **Generate Annotated Script** with the same settings offers to retry only them (with other settings it only says how many there are), also after a review or edits in the Editor: every other line and its clip stay as they are, and so does a failed line that got a character, was marked **Speaker is fine** or was edited. Writing the whole script again replaces all lines. Scene breaks (`***`) and headings are detected before the LLM runs and kept as their own entries. A heading that is only a Roman numeral ("III") is spoken as chapter and number («Глава третья», "Chapter Three") where it belongs to the count of the book: it is I, one more than the chapter number before it or one less than the numeral heading after it, or only headings stand before it. Any other one (a note signed "M.", sections lettered C and D) is spoken as written. The Editor shows how a chapter number is spoken at its line, and the text, the M4B chapter title and the exports keep it as written.

**Single speaker mode** gives every line, headings included, to the one speaker you name and uses no LLM. The project remembers it: Review Script and Generate Personas are hidden and refused (409) until **Convert to multi-voice**, which saves a backup and keeps every line and clip. `NARRATOR`, the label that the review gives the narration, then gets the narrator's voice, unless it has one. Generating the script again sets the mode of the new script; another book starts as a multi-voice book.

**Review Script** - After generation, click "Review Script" to run a second LLM pass that detects and fixes common annotation errors. **Contextual Review** does the same and shows the LLM a number of entries on each side of every batch (**Context Window**, 1-12, default 4):
1. Attribution tags left in dialogue ("said he", "she replied") are moved into their own NARRATOR entry, word for word
2. Narration mixed into character entries is split out as NARRATOR
3. Dialogue embedded in narrator entries is extracted as the correct speaker
4. Short consecutive narrator entries covering the same scene are merged
5. Invalid instruct fields (physical actions instead of voice directions) are corrected
6. The speaker of every character entry is checked against the book passage and the character guide

Each review reply is compared with its batch and with the book: it must keep the words of the batch, except where these differ from the book and the reply has the book's words. If some batches fail, the reviewed script is still saved, the failed ranges are recorded in `review_result.json`, and the next review with the same settings reviews only those.

Review prompts are customizable in `prompts/<language>/review_prompts.txt` (same format as `default_prompts.txt`).

### Voices Tab
After script generation, voices are automatically loaded from the annotated script. For each speaker:

**Persona Generation:**
Click **Generate Personas** to automatically assign voices to all characters. The LLM analyzes dialogue in the script and produces a voice description and sample text for each speaker. These are fed to the VoiceDesign model to generate reference audio, which is saved and assigned as a clone voice. The result is a fully-voiced cast with no manual configuration.

Several takes are designed per speaker (**Voice Takes per Persona**); each is trimmed and transcribed by TinyASR, and the take whose speech best matches its text is kept. The speaker's short `voice_traits` (stable voice, no mood) become its character style. Facts come from the character guide. Speakers that may be the same person under two labels (the guide lists one as a name of the other, or one name is part of the other: "HOLMES" and "MR. HOLMES") are logged as "Check: ..." for you to alias, never merged automatically; the voice card names speakers with similar names too. Titles count: "MR. HOLMES" and "MRS. HOLMES" are two people.

**Generate Personas** makes a voice for every speaker that has none that can be used. With **Only speakers without a voice** ticked it does nothing else. Without it, a voice that it made before is made again when something it was made from changed: the lines, the character guide, the model, the prompts or the language (the LLM describes every speaker again, and only a persona that comes out the same keeps its voice, so one edited line can give all generated voices anew), or the voice design engine, the number of takes or the narrator description (no LLM). A preset voice, an alias or a clip of your own stays, also one that you choose while it runs (the log names the speaker); when nothing can render it, for example after a change of the language, the log says so ("Check: ..."), also of an alias whose speaker has no usable voice. Clips made by an earlier version count as your own. **Generate Selected** always makes new voices, except for a speaker whose voice you change while it runs. The library of designed voices is shared by all projects: a new persona replaces only the entry of the same speaker of the same book. A speaker whose voice could not be designed keeps what it had and is named at the end of the log; the next click on the same button tries only those again, except a speaker that you gave another voice since. After **Generate Selected** that is **Generate Selected** again: **Generate Personas** leaves out a speaker whose old voice can still be used. The personas of the last run stay until the LLM has answered a run with other lines or settings, so a wrong model name or a stopped LLM loses nothing. **Narrator Voice Description** in Setup is used for the narrator, also under the name that a converted book gave it.

- **Standard mode** — Processes all speakers at once
- **Advanced mode** — Toggle "Advanced" to control batch size (default 40) for large casts. In advanced mode, speakers are processed in discovery batches, with the LLM receiving dialogue samples to infer voice characteristics
- **Describe Voices** — In Advanced mode, the LLM's part alone: it describes the voices and makes no audio. **Generate Personas** then makes the voices without the LLM, for a GPU that cannot hold the LLM and the voice design server together. A change of the lines or the settings in between needs a new description

**Speaker Aliases:**
Each voice card has an "Alias of" dropdown. Setting a speaker as an alias of another speaker means it will use the target's voice configuration during audio generation. Useful for:
- Character name variants (e.g., "DR. SMITH" → "SMITH")
- Age variants (e.g., "YOUNG ELENA" → "ELENA")
- Reducing the number of voices to configure

Aliases resolve transitively (A → B → C uses C's config). Only a speaker that has a voice can be chosen; the others stand in the list as "(no voice yet)". An alias that leads in a circle is refused.

**Another book:** uploading another book leaves no speaker with a voice, also `NARRATOR`: voices and aliases belong to the characters of one book. The page says so before the upload. The clips stay in the voice libraries, and the automatic backup has the voices. Uploading the same book again keeps them. A corrected text of the same book counts as another book: its voices are cleared too, and the backup and the libraries have them. The cover picture of the M4B stays, also for another book: choose a new one before you export.

**Saving:** the cards save themselves, and only the settings that you changed. A voice that was changed elsewhere meanwhile, for example by a running **Generate Personas**, is not overwritten: its card shows the new voice and the page says that your change was not saved. A render waits for the save and does not start when it fails; when the settings in Setup are changed but not saved, the page asks to save them first.

**Custom Voice Mode:**
- Select from 9 pre-trained voices: Aiden, Dylan, Eric, Ono_anna, Ryan, Serena, Sohee, Uncle_fu, Vivian
- Set a character style that appends persistent traits to every TTS instruct (e.g., "Heavy Scottish accent", "Refined aristocratic tone")
- The style follows the line's instruct ("neutral" when it has none), whichever button renders the line
- A fixed `seed` for a voice can be set over the API (`POST /api/save_voice_config`); a save of the card keeps it

**Clone Voice Mode:**
- Select a designed voice or enter a custom reference audio path
- Provide the exact transcript of the reference
- A clip that cannot work is refused with the reason: a file that is no audio, a silent one, one without its transcript, or one over 30 s for Drama 3. A voice that has such a clip already keeps it, and its card says what is wrong; its lines fail before the render starts. Drama 3 also gets one short test request for each new clip then, so a clip that its server cannot read fails only the lines of that voice
- Local Qwen and Drama 3 clone voices receive each line's instruct and, if selected, the character style (see **Clone Voice Instructions** in Setup)

**A designed voice** is designed once, also for a single narrator: describe it in the Voice Designer, listen to the preview and save it, then select it here under **Voice Clone**. Every line is rendered from that one clip, so the voice stays the same through the book, and the voice design server is not needed any more. Designing each line anew from a description (voice type `design`) is not available: the card of such a voice says what to do.

### Voice Designer Tab
Create new voices from text descriptions without needing reference audio.

- **Describe a voice** in natural language (e.g., "A warm elderly woman with a gentle, raspy voice and a slight Southern drawl")
- **Preview** the voice with sample text before saving
- **Save to library** for use as clone voice references in the Voices tab
- **Edit** a saved voice: **Save** changes it in place, **Save As** makes a new one. New audio also goes to the voices that use it, after a backup of the project; their rendered lines become pending
- **Delete** takes a voice out of the library; its audio stays while a speaker uses it
- Uses the Qwen3-TTS VoiceDesign model to synthesize voice characteristics from descriptions

### Editor Tab
Fine-tune your audiobook before export:
- **View all chunks** in a table with status indicators
- **Edit inline** - Click to modify speaker, text, or instruct
- **Generate single** - Regenerate just one chunk after editing
- **Batch render** - Process all pending chunks (see Render Modes below)
- **Regenerate All**, **Regenerate Speaker** - Render finished chunks anew. These, and **Gen** of a finished chunk, first say how many finished clips they replace and ask
- **Play sequence** - Preview audio playback in order
- **Merge all** - Combine chunks into final audiobook

**Text check** above the table compares the words of the lines with the whole book and lists every difference with its place in both: missing, moved, extra, repeated and changed words. Rendering, merging and exporting wait until each one is fixed in its line or approved with a note. It also lists the lines that lost their speakers in a failed script chunk; they are not rendered until you give them a character or mark **Speaker is fine**.

A line may be longer than what Drama 3 reads in one pass (300 characters with its direction): it is rendered in segments, cut at sentence ends, else at clause punctuation, else between words, and joined into one clip. It stays one line with one clip check and one pause. A direction so long that fewer than 40 characters are left for the text is refused with the line's number and how much to shorten.

Every clip records exactly what produced it: the text and direction as the engine got them, the engine and its model, the language, the voice's reference clip and transcript, and the seed that you set. A line for which any of these changed shows as pending again, and so does a line whose audio file is missing or was changed by another program. Pauses, clip checks and server addresses change no clip. **Merge All** and the exports refuse missing or out-of-date lines, lines whose last render failed, and, with the clip checks on, clips whose check did not pass and that you did not accept; you can confirm a partial preview instead, which takes every clip that can be heard except those that failed their check or are uncertain.

A clip that the check cannot judge is **uncertain**, not failed: a code, a number or a negation was heard differently, a Latin word was spelled another way, or the two hearings disagree. Nothing renders it again, and a final takes it only once you accepted it. When the transcript has a code written its own way, **Accept this hearing of «…» for the whole book** in the line's review: every line whose code is heard that way then passes, without a render, and **Take back the hearing** there undoes it.

### Render Modes

Knyholos offers two methods for batch rendering audio. Both, and **Gen** on a single line, send the engine the same text, direction and seed for a line: the seed of its voice, else the **Batch Seed**, else a random one. The seed that made a clip and where it came from are kept with the line (`clip_seed`, `clip_seed_source` in `GET /api/chunks`); a retry after a failed clip check always takes a random one.

#### Render Pending (Standard)
The Editor's button, which renders as Batch (Fast) below does. The API also has `/api/generate_batch`, which sends one TTS call per line, `tts.parallel_workers` of them at a time.

- **Voice cloning support** - Works with both custom voices and cloned voices

#### Batch (Fast)
High-speed rendering that sends multiple lines to the TTS engine in a single batched call. Chunks are sorted by text length and processed in optimized sub-batches to minimize padding waste.

- **Sub-batching** - Automatically groups similarly-sized chunks together for efficient GPU utilization
- **Random seeds** - The lines of one batched call share one random seed; Drama 3 lines get one each
- **All voice types supported** - Custom and Qwen clone voices are batched; Drama 3 clones are sequential
- **Max Items/Batch** setting limits the batch size (higher values use more VRAM). A call that runs out of VRAM fails only its own lines: lower the setting and render them again

### Result Tab
Lists every export with its date and length: finals and partial previews, and whether each is of the book as it is now ("current") or of an earlier state ("outdated", with the reason). Every MP3 and M4B can be heard, also an outdated one; only a current final can be downloaded.

- **MP3** - Standard merged audiobook, made by **Merge All** in the Editor
- **Export M4B** - AAC audiobook with chapter markers. By default, chapters start at the headings found in the book (e.g. "Глава 1", "Chapter 1", "Prologue"). Toggle **Per-chunk chapters** for fine-grained navigation where every line becomes a chapter.
- **Export to Audacity** - Zip with per-speaker FLAC tracks. Unzip and open `project.lof` in Audacity to load all tracks, then import `labels.txt` via File > Import > Labels for chunk annotations.

> **Note:** No player was tried with this release. Alexandria reports that its M4B works in VLC, Haruna and Audiobookshelf, and that some Linux players (e.g. Cozy) may not detect it.

## Performance

Measured on the tested PC (RTX 3060 12 GB). The four books are short:

| Book | Voices | Audio | Render |
|------|--------|-------|--------|
| Russian chapter, a voice per character | Drama 3, personas | 8.8 min | 15.8 min |
| English story, a voice per character | Qwen3-TTS Base, personas and one supplied clip | 11.1 min | 19.0 min |
| Russian chapter, one narrator | Qwen3-TTS Base, one designed voice | 14.9 min | 12.0 min |
| English story, one narrator | Qwen preset voice | 12.5 min | 12.2 min |

The persona voices of a multi-voice book take 3 to 6 minutes more, the script and its review a few minutes.

Settings: keep **Max Items/Batch** at 12 on a 12 GB card, keep **Compile Codec** off on Windows, and render with **Render Pending**, which renders in batches.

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

**Final Audiobook and previews** (folder `exports/`, listed in `exports/exports.json`):
- `exports/mp3/<name>.mp3` - Combined audiobook with natural pauses
- `exports/m4b/<name>.m4b` - The same with chapters (see below)
- `exports/audacity/<name>.zip` - One track per speaker (see below)

There is one final and one preview of each kind at most. An export is a new file, which is decoded to its end before it takes the place of the last one: one that fails, is cancelled or runs into a full disk changes nothing. A partial preview never replaces a final. A final is offered for download only while it is the book as it is now: after a change of the lines, clips, pauses or speakers, export again. The title, chapters and cover of the M4B are not compared: after a change of these, export again too.

The next export of its kind deletes the last one. To keep it, copy or rename it: Knyholos deletes only files with the names that it gives (32 and 8 hex digits). When `exports.json` is gone, nobody can tell what the files are, so the next export renames them to `unlisted-...` and they stay. There is no size limit of 4 GB (tested with a book of 28 hours); an export fails when its encoding takes more than an hour.

**Individual Voicelines (for DAW editing):**
```
voicelines/
├── voiceline_<uid>_narrator_<take>.wav
├── voiceline_<uid>_elena_<take>.wav
└── ...
```

Each file is named after its chunk's permanent id (`uid` in `chunks.json`), so inserting or deleting lines never renames other clips. Every render writes a file with a new `<take>` and the replaced one is deleted: `audio_path` of the chunk names the current file. Use the Audacity export below for clips in timeline order on per-speaker tracks.

**Runtime files in the Knyholos folder (gitignored):** (one app at a time works on them: a second start on the same folder ends with a message and changes nothing)
- `character_guide.json` - whole-book character guide and the id of its book
- `script_sources.json` - the book passage behind each script entry (used by the review), with the language and the `source_id` of the book that the script was made from
- `review_result.json` - which script the last review wrote, and the ranges of it that it could not review
- `text_check.json` - the last text check and your approvals (deleting it loses only the approvals)
- `recognition_variants.json` - the hearings of codes that you accepted for the whole book

**Audacity Export (per-speaker tracks):**
```
exports/audacity/<name>.zip
├── project.lof       # Open this in Audacity to import all tracks
├── labels.txt        # Import via File > Import > Labels for chunk annotations
├── tracks.json       # Which speaker each track is
├── NARRATOR.flac     # Full-length track with only NARRATOR audio
├── ELENA.flac        # Full-length track with only ELENA audio
├── MARCUS.flac       # Full-length track with only MARCUS audio
└── ...
```

Characters that a file name cannot have become `_`, and speakers whose names would be the same then get `_2`, `_3` and so on (`Sue?` and `Sue!`: `Sue.flac` and `Sue_2.flac`). Each FLAC track (lossless) is padded to the same total duration with silence where other speakers are talking. Playing all tracks simultaneously sounds identical to the merged MP3.

**M4B Audiobook (chaptered):**
- `exports/m4b/<name>.m4b` - AAC audiobook with embedded chapter markers
- Chapters auto-detected from script headings, or per-chunk when toggled
- A standard M4B for audiobook players (see the note under [Result Tab](#result-tab))

## API Reference

Knyholos exposes a REST API for programmatic access. The running app lists every endpoint at `http://127.0.0.1:4200/docs`; these are the ones you need most:

### Configuration
```bash
# What this release offers: the languages, clone engines, voice types and TTS modes that the
# settings and the voices accept, and the ready-made voices (preset_voices)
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
# clip, and while a render or persona generation runs none is made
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

# A new script with one narrator and no LLM; the reviews and personas then answer 409
curl -X POST http://127.0.0.1:4200/api/generate_script \
  -H "Content-Type: application/json" \
  -d '{"source_id": "<from upload>", "only_failed": false, "single_speaker": true, "speaker_name": "Narrator"}'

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

# The Fix button of a persona voice whose best take did not match its text: choose the take (its index in
# "ref_check" of the voice) and its text, "script" or "heard". "ref_audio" is that of the same "ref_check"
curl -X POST http://127.0.0.1:4200/api/voices/<speaker>/ref_check \
  -H "Content-Type: application/json" \
  -d '{"take": 0, "use": "heard", "ref_audio": "<ref_audio>"}'
```

### Chunk Management
Rendering, merging and exporting, partial previews included, need a clean text check: every place where the lines do not have the words of the book is fixed in the Editor or approved with a note. Until then they answer 409, and `discrepancies` in the reply holds the first five. An approval ends when one of its lines changes, for moved text also when it moves on or a line beside it changes (undoing the change brings it back), and when the book changes; a new script or a review makes new lines, so differences that are left must be approved again. Scripts, reviews, personas and voice previews do not wait for the check. An export whose lines change while it is starting stops and asks to be started again.

The parts of a script chunk that the LLM could not script keep their text as NARRATOR lines (`fallback_rows` in the text check; `fallback_lines` is their number, also before the Editor was opened). Batch renders skip these lines (`skipped_fallback` in the reply), and rendering one of them, or a final merge or export, answers 409. A character as speaker or **Speaker is fine** clears a line; a retry (`only_failed` of `/api/generate_script`) asks the LLM again for those that are left.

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
A saved project holds the book, script, voices, rendered clips, exports and settings. Generate Script, the reviews, Generate Personas (not with `discovery_only` or `compile_only`, which design no voices), Convert to multi-voice, Open and uploading another book first save the working project as an `auto-...` revision (the 10 newest are kept). While a script or review run is going on, the lines and clips cannot be changed (409), since the run replaces them. While `config.json` or `voice_config.json` is damaged, everything that needs it is refused (409) and the file is left as it is: open a saved project, or fix the file. A damaged `text_check.json` stops only the text check, rendering and export, a damaged `exports/exports.json` only the exports, and a damaged `persona_lines.json` or `persona_progress.json` only persona generation; a project is saved without them, and `left_out` of the reply names them.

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

### Voice Designer
```bash
# Preview a voice from text description
curl -X POST http://127.0.0.1:4200/api/voice_design/preview \
  -H "Content-Type: application/json" \
  -d '{"description": "A warm, deep male voice", "sample_text": "Hello world."}'

# Save a preview as a designed voice (preview_file: the file name in the preview's audio_url;
# or copy_of: the id of a designed voice to copy)
# (422 with the reason for a preview that clone voices cannot use, as for an upload or a voice in the Voices tab)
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
# why not ("outdated")
curl http://127.0.0.1:4200/api/exports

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

**Thinking models** (DeepSeek-R1, GLM4-air, etc.) can interfere with JSON output. If you must use one, add `<think>` to the **Banned Tokens** field in Setup to disable thinking mode.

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

### TTS generation fails
- Read the log of the render on the page, and the app's log
- For clone voices with Drama 3, its server must run: `GET /api/readiness?features=drama3` says whether it does
- Close other programs that use the GPU
- A speaker without a usable voice is refused before the render, with the reason. For a clone voice, check the reference clip and its transcript

### Slow batch generation
- Increase **Max Items/Batch** if VRAM allows
- Render with **Render Pending**, not one line at a time

### Out of memory errors
- Reduce **Max Items/Batch**; a line that runs out of memory alone needs a shorter text or a lower **Max New Tokens**
- Close other GPU-intensive applications

### An MP3 or M4B export fails
ffmpeg needs the encoders `libmp3lame` and `aac`. Conda's ffmpeg on Windows often lacks the first; the notebook's Step 2 installs one that has both. `GET /api/readiness?features=export` checks it.

### Audio quality issues
- Use a clear reference clip without background noise (up to 30 s for Drama 3)
- Try different seeds for custom voices

### Mojibake characters in output
- The system automatically fixes common encoding issues
- If problems persist, ensure your input text is UTF-8 encoded

## Prompt Customization

LLM prompts are stored in plain-text files, one folder per book language (`prompts/English/`, `prompts/Russian/`), split into system prompt and user prompt sections by a `---SEPARATOR---` delimiter. Both ask for the same result, but each has rules and examples of its own, such as how speech is marked (quotation marks in English, dialogue dashes in Russian) and how names are spelled:

- **`default_prompts.txt`** — Prompts for script generation (annotation)
- **`review_prompts.txt`** — Prompts for script review (error correction)
- **`persona_prompts.txt`** — Prompts for persona generation

**How it works:**
- **Language** in Setup (the book's language) chooses the folder. Each run's log names the file of every prompt it uses
- `app/default_prompts.py`, `app/review_prompts.py` and `app/persona_prompts.py` read their respective files
- Prompts hot-reload from disk on every request, so edits take effect immediately without restarting the app
- `config.json` stores user overrides for generation prompts — when its prompt fields are empty, the file defaults are used. **Save Configuration** leaves a prompt empty when it equals the one shipped for any language, so only prompts you changed are stored. After editing a prompt file, reload the page (or click "Reset to Defaults") before you save: a prompt field that still shows the old text would be stored as your own
- The "Reset to Defaults" button in the Web UI fetches the latest file defaults of the selected language via `/api/default_prompts`

**To customize prompts:**
1. **Temporary (per-session):** Edit generation prompts directly in the Setup tab's Prompt Customization section
2. **Permanent (all sessions):** Edit the files in `prompts/<language>/` directly — changes are picked up on the next request

## Project Structure

```
knyholos-audiobook/
├── app/
│   ├── app.py                     # FastAPI server
│   ├── jobs.py                    # The background jobs: what runs, what may run beside it, how each one ended
│   ├── paths.py                   # The data root and the config file
│   ├── config_store.py            # What this release offers; every setting with its default; reads, checks and writes config.json
│   ├── utils.py                   # Shared utilities (atomic JSON writes, LLM requests)
│   ├── generate_script.py         # LLM script annotation
│   ├── book_structure.py          # Scene breaks and headings
│   ├── character_guide.py         # Whole-book character guide
│   ├── script_check.py            # Word-for-word checks of LLM replies
│   ├── failed_parts.py            # The parts of a script that the LLM could not script, for their retry
│   ├── script_stages.py           # What a script and its review were made from
│   ├── review_script.py           # LLM script review (second pass)
│   ├── text_integrity.py          # Comparison of the whole book with the lines
│   ├── speaker_checks.py          # Checks of the speakers against the dialogue marks of the book
│   ├── speaker_names.py           # How the names of speakers are compared
│   ├── generate_personas.py       # LLM persona generation + VoiceDesign voice assignment
│   ├── persona_stages.py          # The lines, checkpoint and status of persona generation
│   ├── voice_assets.py            # Reference clips and the two voice libraries
│   ├── ref_check.py               # Reference clip trimming; what TinyASR hears in a clip
│   ├── default_prompts.py         # Generation prompt loader (prompts/<language>/default_prompts.txt)
│   ├── review_prompts.py          # Review prompt loader (prompts/<language>/review_prompts.txt)
│   ├── persona_prompts.py         # Persona prompt loader (prompts/<language>/persona_prompts.txt)
│   ├── project.py                 # Chunk management & batch generation
│   ├── project_store.py           # Saved projects and automatic backups
│   ├── exports.py                 # The finished files and their list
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
│   ├── server_process.py          # Local notebook: which process a server is, and how to stop only that one
│   ├── stage_plan.py              # Local notebook: the stages that a choice needs, and the memory and disk of each
│   ├── stage_runner.py            # Local notebook: runs them through the API
│   ├── train_lora.py              # LoRA training (not available in this release)
│   ├── knyholos_preparer.py       # Dataset preparer (not available in this release)
│   ├── hf_utils.py                # Download of LoRA presets (not available in this release)
│   ├── config.json                # Runtime configuration (gitignored)
│   ├── static/index.html          # Web UI
│   ├── test_api.py                # API tests (on their own temporary server)
│   ├── test_pipeline_checks.py    # Unit tests (no server or models)
│   ├── test_persona_names.py      # Unit tests of the persona names
│   ├── test_support.py            # The temporary data root of the unit tests
│   ├── test_data/                 # Clips for the unit tests
│   └── requirements.txt           # Python dependencies
├── builtin_lora/                  # Pre-trained LoRA voice presets (not available in this release)
├── dataset_builder/               # Dataset builder projects (not available in this release; gitignored)
├── designed_voices/               # Saved Voice Designer outputs (gitignored)
├── clone_voices/                  # Uploaded reference clips (gitignored)
├── lora_datasets/                 # LoRA training datasets (not available in this release; gitignored)
├── lora_models/                   # Trained LoRA adapters (not available in this release; gitignored)
├── projects/                      # Saved projects and automatic backups (gitignored)
├── uploads/                       # Uploaded books (gitignored)
├── voicelines/                    # Rendered clips (gitignored)
├── exports/                       # Finished audiobooks and previews (gitignored)
├── prompts/                       # LLM prompts for script generation, review and personas, per language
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
