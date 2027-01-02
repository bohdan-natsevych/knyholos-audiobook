# Contributing to Knyholos

Thanks for your interest in contributing! Here are a few guidelines to help PRs get reviewed and merged smoothly.

## Branch Workflow

- **`main`** is the branch of Knyholos. Users install from it.
- **`dev`** is the maintainer's working branch. It is merged into `main`.

Knyholos is a fork of [Alexandria](https://github.com/Finrandojin/alexandria-audiobook).

**All pull requests must target the `main` branch.** A change that is also useful for Alexandria belongs in a pull request there, by its own [guidelines](https://github.com/Finrandojin/alexandria-audiobook/blob/main/.github/CONTRIBUTING.md).

## PR Guidelines

### Keep PRs focused
Each PR should address **one feature or fix**. Small, focused PRs are easier to review, less likely to introduce regressions, and get merged faster. If you have multiple ideas, open multiple PRs.

### Don't include personal tooling
- No CI/CD configs for tools the project doesn't use (Gemini workflows, etc.)
- No AI assistant config files (`.claude/skills/`, `.cursor/`, etc.)
- No shell scripts with hardcoded local paths
- Add these to your fork's `.gitignore` instead

### Don't replace existing files wholesale
- Don't rewrite `README.md`, `requirements.txt`, or other core files — modify them incrementally
- If a feature needs documentation, add it alongside existing docs

### Preserve cross-platform compatibility
Knyholos is tested on Windows only, but keep the code usable on Linux and macOS. Avoid platform-specific APIs without fallbacks (e.g., `select.select()` on pipes doesn't work on Windows).

### Preserve existing functionality
- Don't add top-level imports that break startup on systems without optional dependencies (e.g., `import torch` in `app.py`)
- Don't remove existing tests — update them if behavior changes
- Don't remove existing imports unless you've verified no code path uses them

## Project Structure

Keep app code in `app/`. New modules should go there, not at the repo root.

```
app/           # Application code (FastAPI, TTS, frontend)
builtin_lora/  # Pre-trained LoRA presets (not available in this release)
```

Launcher scripts (`install.js`, `start.js`, etc.) stay at the root.

## Testing

Before submitting a PR, run the API test suite to make sure nothing is broken:

```bash
cd app
python test_api.py              # Quick tests (~37) — no TTS/LLM needed
# Full tests (~49) — requires running TTS + LLM, and a config with their settings
python test_api.py --full --config config.json
```

Quick mode tests config, upload, scripts CRUD, voice config, chunks, status polling, voice design listing, what the release offers and refuses, and error handling — all without loading TTS models. If quick tests pass, your changes are unlikely to break existing functionality.

If your PR modifies or adds API endpoints, add corresponding tests to `test_api.py`.

## The Page

The source of the page is `web/` (Svelte, TypeScript); its build in `app/static/app` is committed, so running Knyholos needs no Node.js. After a change run `npm ci`, `npm run check`, `npm test` and `npm run build` in `web/`, and commit the build with its source: a unit test compares them. `npm run e2e` runs the built page against the app, on Windows in the installed Edge and elsewhere in Chromium.

## Getting Started

1. Fork the repo and create a feature branch from `main`
2. Make your changes
3. Run `python test_api.py` and verify tests pass
4. Test manually by restarting the app
5. Open a PR targeting `main`
