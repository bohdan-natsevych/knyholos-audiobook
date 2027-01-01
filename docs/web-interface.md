# Web Interface

Back to [README](../README.md).

## Setup Tab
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
- **Clip check** - Speech recognition (TinyASR, on the CPU) checks each rendered line: its ending, or with Drama 3 the whole line (missing, repeated or drawn-out words). It compares words only: it cannot hear a wrong stress, loud distortion passes, and a repeated word or ending can pass too, often where only the ending is checked ([what was measured](../qualification/results/G6.md#the-clip-check-with-tinyasr)). So listen to your book. Failed lines are re-rendered after the others up to **Check Retry Passes** times (0-3, default 3, the last time in halves). A clip that failed or is uncertain is heard once more in another way first: a pass counts, and only a defect heard twice is re-rendered. On by default. With the checks on, a final merge or export takes a clip only once its check passed or you accepted it. A clip that nobody heard, because TinyASR could not run or its check did not end, is "unchecked": press **Check Clips**, or accept such clips with a note (**Accept unchecked** in the Editor); every start queues those still unheard (**Cancel** under **Check Clips** stops it). With the checks off every rendered clip counts as checked, also one that failed before, and a check that waits is dropped; what was heard stays in the Editor as information. Turning the checks on queues the clips that nobody heard at once, and the rule holds again. An acceptance holds for that clip only: a new render needs a new check, and a clip accepted unchecked that a check fails later is listed again
- **Optimize Batch Order** - Group batch renders by voice type for GPU efficiency (on by default)
- **Max Chunk Length** - Longest chunk in characters (default: 500); longer lines are split at sentence or clause ends when the chunk list is rebuilt from the script
- **Max New Tokens** - Qwen audio tokens per line (~12.5 per second, default: 2048). A line that reaches it fails instead of being cut off silently

**Prompt Settings (Advanced):**
- **Generation Settings** - Chunk size and max tokens for LLM responses, **Review Batch Size** (script entries per review request, default 25), **Character Guide Section** (characters of book text per guide request, default 110000; 0 turns the guide off everywhere, also one that is already built), **Voice Takes per Persona** (reference takes designed per speaker, default 3) and **Merge consecutive narrator lines** (the review joins neighbouring narrator lines with the same direction, off by default)
- **LLM Sampling Parameters** - Temperature, Top P, Top K, Min P, and Presence Penalty. OpenAI and Gemini get no Top K, Min P and Banned Tokens, which they reject, and the reasoning models of OpenAI get no sampling parameters at all
- **Banned Tokens** - Comma-separated list of tokens to ban from LLM output (useful for disabling thinking mode on models like GLM4, DeepSeek-R1, etc.)
- **Prompt Customization** - System and user prompts used for script generation. The defaults are those of the book's language (`prompts/<language>/default_prompts.txt`); a prompt you changed stays when **Language** changes. They can be customized per-session in the UI. Click "Reset to Defaults" to reload the file-based defaults of the selected language (picks up edits without restarting the app)

## Script Tab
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

## Voices Tab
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

## Voice Designer Tab
Create new voices from text descriptions without needing reference audio.

- **Describe a voice** in natural language (e.g., "A warm elderly woman with a gentle, raspy voice and a slight Southern drawl")
- **Preview** the voice with sample text before saving
- **Save to library** for use as clone voice references in the Voices tab
- **Edit** a saved voice: **Save** changes it in place, **Save As** makes a new one. New audio also goes to the voices that use it, after a backup of the project; their rendered lines become pending
- **Delete** takes a voice out of the library; its audio stays while a speaker uses it
- Uses the Qwen3-TTS VoiceDesign model to synthesize voice characteristics from descriptions

## Editor Tab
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

## Render Modes

Knyholos offers two methods for batch rendering audio. Both, and **Gen** on a single line, send the engine the same text, direction and seed for a line: the seed of its voice, else the **Batch Seed**, else a random one. The seed that made a clip and where it came from are kept with the line (`clip_seed`, `clip_seed_source` in `GET /api/chunks`); a retry after a failed clip check always takes a random one.

### Render Pending (Standard)
The Editor's button, which renders as Batch (Fast) below does. The API also has `/api/generate_batch`, which sends one TTS call per line, `tts.parallel_workers` of them at a time.

- **Voice cloning support** - Works with both custom voices and cloned voices

### Batch (Fast)
High-speed rendering that sends multiple lines to the TTS engine in a single batched call. Chunks are sorted by text length and processed in optimized sub-batches to minimize padding waste.

- **Sub-batching** - Automatically groups similarly-sized chunks together for efficient GPU utilization
- **Random seeds** - The lines of one batched call share one random seed; Drama 3 lines get one each
- **All voice types supported** - Custom and Qwen clone voices are batched; Drama 3 clones are sequential
- **Max Items/Batch** setting limits the batch size (higher values use more VRAM). A call that runs out of VRAM fails only its own lines: lower the setting and render them again

## Result Tab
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
