"""What the stages of persona generation (discovery, compilation, voice design) work on and have done.

persona_lines.json holds the lines that a run started with, and every later stage reads them there: an edit
or a new script makes them stale, opening the Editor does not. persona_progress.json is the checkpoint.
generate_personas.py runs the stages; the app only asks for their status. Loads no engine and no torch.
"""
import hashlib
import json
import os

import config_store
import project
from utils import ProjectFileError, project_book, read_json_object

LINES_FILE = "persona_lines.json"
PROGRESS_FILE = "persona_progress.json"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def lines_digest(lines: list[dict]) -> str:
    """Who says what in `lines` ({"speaker", "text"}): the same however the speech of one speaker is divided
    into lines, since the Editor's grouping depends on settings and voices."""
    runs = []
    for line in lines:
        text = "".join(line["text"].split())
        if not text:
            continue
        if not runs or runs[-1][0] != line["speaker"]:
            runs.append((line["speaker"], []))
        runs[-1][1].append(text)
    return _digest([(speaker, "".join(texts)) for speaker, texts in runs])


def run_lines(root: str, config: dict) -> tuple[dict, bool]:
    """({"digest", "lines"} for a run that starts now, whether these are the lines of the last run). The
    lines of the last run stay as they were written while they say what the current ones do."""
    lines = project.editor_lines(root, config)
    digest = lines_digest(lines)
    path = os.path.join(root, LINES_FILE)
    stored = read_json_object(path)
    if not stored:
        return {"digest": digest, "lines": lines}, False
    if not (isinstance(stored.get("digest"), str) and isinstance(stored.get("lines"), list)
            and all(isinstance(line, dict) and isinstance(line.get("speaker"), str) and isinstance(line.get("text"), str)
                    for line in stored["lines"])):
        raise ProjectFileError(path, "it has no digest or no lines")
    current = stored["digest"] == digest
    return (stored if current else {"digest": digest, "lines": lines}), current


def load_character_guide(root: str, enabled: bool) -> dict:
    """{label: guide entry} of the project's book (character_guide.load_for)."""
    from character_guide import load_for
    _, book_id = project_book(root) or (None, None)
    return {e["label"]: e for e in load_for(root, book_id, enabled)}


def guide_of(root: str, config: dict) -> dict:
    return load_character_guide(root, config["generation"]["character_guide_section_chars"] > 0)


def fingerprint(digest: str, guide: dict, config: dict, advanced: bool, alias_check: bool = False) -> str:
    """What the personas are made from, besides the speakers."""
    return _digest({
        "advanced": advanced,
        "alias_check": alias_check,
        "lines": digest,
        "guide": guide,
        "language": config["language"],
        "narrator_description": config["generation"]["narrator_voice_description"].strip(),
        "voice_takes": config["generation"]["persona_voice_takes"],
    })


def read_progress(root: str) -> dict:
    """The checkpoint, {} without one of this version. Raises ProjectFileError for a file that cannot be used."""
    progress = read_json_object(os.path.join(root, PROGRESS_FILE))
    kinds = {"fingerprint": str, "speakers": list, "compiled": dict, "voice_aliases": dict}
    return progress if all(isinstance(progress.get(key), kind) for key, kind in kinds.items()) else {}


def stale_reason(progress: dict, lines_current: bool, current_fingerprint: str, speakers) -> str | None:
    """Why the voices of `speakers` cannot be designed without the LLM, None when they can."""
    if not progress.get("compiled"):
        return "no persona is compiled"
    if not lines_current:
        return "the lines changed since"
    if progress["fingerprint"] != current_fingerprint:
        return "the settings or the character guide changed since"
    missing = [speaker for speaker in speakers if speaker not in progress["compiled"]]
    return f"there is none for {', '.join(missing[:5])}{' and others' if len(missing) > 5 else ''}" if missing else None


def put_aliases(voice_config: dict, aliases: dict) -> None:
    """Set the aliases that a run found ({speaker: {"alias_of", "alias_source"}}) in `voice_config`, except where
    one was decided since."""
    for speaker, alias in aliases.items():
        voice = voice_config.get(speaker) or {}
        if not (voice.get("alias_of") or voice.get("alias_source")):
            voice_config[speaker] = {**voice, **alias}


def status(root: str, config: dict) -> dict:
    """{"stage": the last stage that is done for all speakers of the last run ("none", "discovered", "compiled" or
    "designed"), "speakers": those, "lines_current": they were read in the current lines, "compile_current": a
    run (advanced) that starts now needs no LLM}. Writes nothing."""
    progress = read_progress(root)
    lines, lines_current = run_lines(root, config)
    voices = read_json_object(os.path.join(root, "voice_config.json"))
    guide = guide_of(root, config)
    if not progress:
        return {"stage": "none", "speakers": [], "lines_current": lines_current, "compile_current": False}
    put_aliases(voices, progress["voice_aliases"])
    speakers = {line["speaker"] for line in lines["lines"] if line["speaker"]}
    unaliased = [s for s in sorted(speakers) if not ((voices.get(s) or {}).get("alias_of")
                                                     and voices[s].get("alias_source"))]
    reason = stale_reason(progress, lines_current, fingerprint(lines["digest"], guide, config, advanced=True), unaliased)
    ran = progress["speakers"]
    stage = ("designed" if ran and all(s in progress["speakers_done"] for s in ran)
             else "compiled" if ran and all(s in progress["compiled"] for s in ran)
             else "discovered" if progress.get("discovered") else "none")
    return {"stage": stage, "speakers": ran, "lines_current": lines_current, "compile_current": reason is None}
