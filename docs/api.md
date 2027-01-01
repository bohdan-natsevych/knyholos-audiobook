# API Reference

Back to [README](../README.md).

Knyholos exposes a REST API for programmatic access. The running app lists every endpoint at `http://127.0.0.1:4200/docs`; these are the ones you need most:

## Configuration
```bash
# What this release offers: the languages, clone engines, voice types and TTS modes that the
# settings and the voices accept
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

## Runtime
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

## Readiness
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

## Script Generation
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

## Voice Management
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
curl -X DELETE http://127.0.0.1:4200/api/clone_voices/voice_id_here

# The Fix button of a persona voice whose best take did not match its text: choose the take (its index in
# "ref_check" of the voice) and its text, "script" or "heard". "ref_audio" is that of the same "ref_check"
curl -X POST http://127.0.0.1:4200/api/voices/<speaker>/ref_check \
  -H "Content-Type: application/json" \
  -d '{"take": 0, "use": "heard", "ref_audio": "<ref_audio>"}'
```

## Chunk Management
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

## Projects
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

## Persona Generation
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

## Voice Designer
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

## Deferred Features
The endpoints of features that are not available in this release (`/api/lora/*`, `/api/dataset_builder/*` and `/api/preparer/*`, and `/api/status/` of their tasks) answer 404 with the reason.

## Audio Download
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
