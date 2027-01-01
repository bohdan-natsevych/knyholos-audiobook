# Output Files

Back to [README](../README.md).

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
- A standard M4B for audiobook players (see the note under [Result Tab](web-interface.md#result-tab))
