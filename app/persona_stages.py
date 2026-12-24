"""What the stages of persona generation (discovery, compilation, voice design) work on and have done.

persona_lines.json holds the lines that a run started with, and every later stage reads them there: an edit
or a new script makes them stale, opening the Editor does not. persona_progress.json is the checkpoint.
generate_personas.py runs the stages; the app only asks for their status. Loads no engine and no torch.
"""
import hashlib
import json
import os

import config_store
import persona_prompts
import project
import routing
import voice_assets
from paths import data_path
from speaker_names import NARRATOR_LABELS
from utils import ProjectFileError, project_book, read_json_object, read_narration

LINES_FILE = "persona_lines.json"
PROGRESS_FILE = "persona_progress.json"
# CLAUDE CODE: Raise it when the requests change in a way that no setting shows (their text, temperature or form).
REQUESTS_VERSION = 1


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


def is_narrator(speaker: str, narration: dict) -> bool:
    """True for the narrator's label, in any case, and for the name of the one narrator that the book was made with
    (`narration`: utils.read_narration)."""
    name = narration.get("relabelled", narration["narrator"])
    return speaker.upper() in NARRATOR_LABELS or speaker.casefold() == name.strip().casefold()


def given_description(speaker: str, config: dict, narration: dict) -> str:
    """The setting narrator_voice_description for the narrator, else "": the LLM describes the voice."""
    return config["generation"]["narrator_voice_description"].strip() if is_narrator(speaker, narration) else ""


def discovery_fingerprint(digest: str, guide: dict, config: dict) -> str:
    """What the reference files of the speakers are made from."""
    return _digest({"version": REQUESTS_VERSION, "lines": digest, "guide": guide, "model": config["llm"]["model_name"],
                    "max_tokens": config["generation"]["max_tokens"]})


def compile_fingerprint(digest: str, guide: dict, config: dict, advanced: bool, narration_window: int = 0) -> str:
    """What the personas are made from, besides their speaker. `narration_window`: of a run that is not advanced."""
    system, user, from_reference = config_store.stage_prompts(config, persona_prompts, log=False)
    return _digest({"discovery": discovery_fingerprint(digest, guide, config), "language": config["language"],
                    "prompts": [system, from_reference if advanced else user], "advanced": advanced,
                    "narration_window": 0 if advanced else narration_window})


def designer(config: dict) -> dict:
    """What designs the reference clips now; a voice keeps it as `ref_designer`."""
    route = routing.design_route(config)
    return {"provider": route.provider, "model_id": route.model_id}


def design_fingerprint(persona: dict, config: dict) -> str:
    """What the reference clip of `persona` ({"description", "ref_text"}) is made from; a voice keeps it as
    `ref_design`. The address of the design server is no part of it."""
    made_by = designer(config)
    return _digest({"language": config["language"], "designer": [made_by["provider"].split(":")[0], made_by["model_id"]],
                    "description": persona["description"], "ref_text": persona["ref_text"],
                    "takes": config["generation"]["persona_voice_takes"],
                    "max_seconds": routing.clone_route(config).max_ref_seconds})


def voice_is_current(speaker: str, voice_config: dict, config: dict, persona: dict) -> bool:
    """True when the speaker's own voice was designed from `persona` with these settings and can be used."""
    voice = voice_config.get(speaker) or {}
    return (voice.get("type") == "clone" and voice.get("ref_design") == design_fingerprint(persona, config)
            and not voice_assets.clip_problems(speaker, voice_config, config))


def speakers_to_voice(speakers, voice_config: dict, config: dict, new_only: bool = False) -> tuple[list, dict]:
    """(the speakers whose voice a run makes or, when what it was made from has changed, makes again; {speaker: why
    nothing renders its lines} of those it leaves although their voice has a problem). A run makes a voice for
    each speaker that has none that can be used, and `new_only` stops there. It never replaces a voice that the
    user chose: a preset or design voice, an alias, or a clip that no persona run made (no `ref_designer`), also
    when that clip cannot be used now."""
    todo, kept = [], {}
    for speaker in speakers:
        problems = voice_assets.voice_problems(speaker, voice_config, config)
        voice = routing.chosen_voice(speaker, voice_config) or {}
        if not problems:
            own = not (voice_config.get(speaker) or {}).get("alias_of")
            if own and not new_only and voice.get("type") == "clone" and voice.get("ref_designer"):
                todo.append(speaker)
        elif voice.get("type") == "clone" and not voice.get("ref_designer") and os.path.isfile(data_path(voice["ref_audio"])):
            kept[speaker] = "; ".join(problems)
        else:
            todo.append(speaker)
    return todo, kept


def new_progress(fingerprint: str) -> dict:
    """The checkpoint of a run that has done nothing yet.
    "speakers": those of the last run; "voiced": those of them whose voice is made; "compiled": {speaker: persona};
    "discovery": start_discovery; "renew": {"speakers", "left"} the speakers that the user named to get a new voice
    and those that have none yet; "aliases": {"checked": the speakers that the LLM was asked about, "found"};
    "voice_aliases": the aliases by spelling or guide, which voice_config.json gets with the first voice."""
    return {"fingerprint": fingerprint, "speakers": [], "voiced": [], "compiled": {}, "discovery": {}, "renew": None,
            "aliases": None, "voice_aliases": {}}


def start_discovery(progress: dict, fingerprint: str, speakers, batch_size: int) -> bool:
    """Prepare progress["discovery"] for the reference files of `speakers`; False when all have theirs.
    It is {"fingerprint", "done": the speakers that have one, "speakers": those being made, "batch_size",
    "batches_done"}. One that was stopped goes on with the same speakers and batches."""
    discovery = progress["discovery"]
    if discovery.get("fingerprint") != fingerprint:
        discovery = progress["discovery"] = {"fingerprint": fingerprint, "done": [], "speakers": [],
                                             "batch_size": batch_size, "batches_done": 0}
    missing = [speaker for speaker in speakers if speaker not in discovery["done"]]
    if missing and not (discovery["batches_done"] and discovery["batch_size"] == batch_size
                        and set(missing) <= set(discovery["speakers"])):
        discovery.update(speakers=missing, batch_size=batch_size, batches_done=0)
    return bool(missing)


def read_progress(root: str) -> dict:
    """The checkpoint, {} without one of this version. Raises ProjectFileError for a file that cannot be used."""
    progress = read_json_object(os.path.join(root, PROGRESS_FILE))
    return progress if progress.keys() == new_progress("").keys() else {}


def stale_reason(progress: dict, lines_current: bool, current_fingerprint: str, speakers) -> str | None:
    """Why the voices of `speakers`, whose personas the LLM writes, cannot be designed without it; None when they can."""
    missing = [speaker for speaker in speakers if speaker not in progress.get("compiled", {})]
    if not progress or (missing and not progress["compiled"]):
        return "no persona is compiled"
    if not lines_current:
        return "the lines changed since"
    if progress["fingerprint"] != current_fingerprint:
        return "the settings or the character guide changed since"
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
    guide, narration = guide_of(root, config), read_narration(root)
    if not progress:
        return {"stage": "none", "speakers": [], "lines_current": lines_current, "compile_current": False}
    put_aliases(voices, progress["voice_aliases"])
    todo, _ = speakers_to_voice(sorted({line["speaker"] for line in lines["lines"] if line["speaker"]}), voices, config)

    def by_llm(speakers):
        return [speaker for speaker in speakers if not given_description(speaker, config, narration)]
    aliased = {speaker for speaker in todo if voices.get(speaker, {}).get("alias_of") and voices[speaker].get("alias_source")}
    reason = stale_reason(progress, lines_current, compile_fingerprint(lines["digest"], guide, config, advanced=True),
                          by_llm(speaker for speaker in todo if speaker not in aliased))
    ran = progress["speakers"]
    stage = ("none" if not ran
             else "designed" if set(ran) <= set(progress["voiced"])
             else "compiled" if set(by_llm(ran)) <= set(progress["compiled"])
             else "discovered" if set(by_llm(ran)) <= set(progress["discovery"].get("done", [])) else "none")
    return {"stage": stage, "speakers": ran, "lines_current": lines_current, "compile_current": reason is None}
