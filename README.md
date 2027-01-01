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
- **Batch Processing** - Renders many lines in one call of a Qwen model (measured speeds in [Performance](docs/web-interface.md#performance))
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

For common issues and solutions, see [Troubleshooting](docs/troubleshooting.md).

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

## Documentation

### Guides and Reference

| Document | Contents |
|----------|----------|
| [Web Interface and Performance](docs/web-interface.md) | Setup, Script, Voices, Voice Designer, Editor, Render Modes, Result tab, and measured render speeds |
| [API Reference](docs/api.md) | REST API endpoints, Python integration, and JavaScript integration |
| [LLM Models, Script Format, and Prompts](docs/llm-and-prompts.md) | LLM models, script JSON format, non-verbal sounds, and prompt customization |
| [Output Files](docs/output-files.md) | Exports (MP3, M4B, Audacity), individual voicelines, and runtime files |
| [Troubleshooting](docs/troubleshooting.md) | Common issues with scripts, downloads, TTS, memory, exports, audio, and encoding |
| [Project Structure](docs/project-structure.md) | Repository directory layout and module descriptions |

### Other Repository Docs

| Document | Contents |
|----------|----------|
| [VOICE_REFERENCE.md](VOICE_REFERENCE.md) | Vocal direction lexicon and Qwen3-TTS VoiceDesign findings |
| [qualification/results/README.md](qualification/results/README.md) | Qualification checks of this release and measured results |
| [TODO.md](TODO.md) | Ideas and known problems |
| [lora.md](lora.md) | Qwen3-TTS LoRA training guide (not available in this release) |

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
