# Project Structure

Back to [README](../README.md).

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
├── docs/                          # Reference guides (Web UI, API, prompts, outputs, troubleshooting, project structure)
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
