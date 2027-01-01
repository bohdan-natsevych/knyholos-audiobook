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
from character_guide import guide_label_for, load_for
from script_check import has_word, words
from speaker_names import NARRATOR_LABELS, similar_speakers, spelling_key
from utils import ProjectFileError, project_book, read_json_object, read_narration, read_voices

LINES_FILE = "persona_lines.json"
PROGRESS_FILE = "persona_progress.json"
# CLAUDE CODE: Raise it when the requests change in a way that no setting shows (their text, temperature or form).
REQUESTS_VERSION = 2


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def lines_digest(lines: list[dict]) -> str:
    """Who says what in `lines` ({"speaker", "text"}): the same however the speech of one speaker is divided
    into lines, since the Editor's grouping depends on settings and voices."""
    runs = []
    for line in lines:
        if not has_word(line["text"]):
            continue
        text = "".join(line["text"].split())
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
    user chose: a preset voice, an alias, or a clip that no persona run made (no `ref_designer`), also
    when that clip, or the voice of the other speaker, cannot be used now."""
    todo, kept = [], {}
    for speaker in speakers:
        problems = voice_assets.voice_problems(speaker, voice_config, config)
        voice = routing.chosen_voice(speaker, voice_config) or {}
        if (voice_config.get(speaker) or {}).get("alias_of"):
            if problems:
                kept[speaker] = "; ".join(problems)
        elif not problems:
            if not new_only and voice.get("type") == "clone" and voice.get("ref_designer"):
                todo.append(speaker)
        elif voice.get("type") == "clone" and not voice.get("ref_designer") and os.path.isfile(data_path(voice["ref_audio"])):
            kept[speaker] = "; ".join(problems)
        else:
            todo.append(speaker)
    return todo, kept


def _report_similar(name, labels, reason, log):
    """The user decides in the Voices tab whether `name` is one of `labels`: nothing is merged."""
    log(f"Check: {name} may be {' or '.join(labels)} ({reason}). If so, choose that speaker under "
        f"\"Alias of\" on {name}'s card in the Voices tab, so that both use one voice.")


def same_person_candidates(speakers, guide):
    """{speaker: [guide labels]} for script speakers that are not guide characters
    but are listed as another name of one or more of them (e.g. a rank such as
    "ЛЕЙТЕНАНТ" listed for КЕННЕТ). Several labels mean the name is ambiguous."""
    found = {}
    for speaker in speakers:
        if speaker in guide or speaker.upper() in NARRATOR_LABELS:
            continue
        key = words(speaker)
        matches = [label for label, entry in guide.items()
                   if key and any(words(name) == key for name in entry.get("also_called", []))]
        if matches:
            found[speaker] = matches
    return found


def guide_aliases(speakers, script_speakers, guide):
    """{speaker: guide label} for speakers that are another form of a guide
    character's name (character_guide.guide_label_for, e.g. ВАЛЬДОР for
    КОНСТАНТИН ВАЛЬДОР) when that label speaks in the script too. Scripts
    written or reviewed since generate_script and review_script apply the
    same rule have none."""
    entries = list(guide.values())
    aliases = {}
    for speaker in speakers:
        if speaker.upper() in NARRATOR_LABELS:
            continue
        label = guide_label_for(speaker, entries)
        if label and label in script_speakers:
            aliases[speaker] = label
    return aliases


def apply_guide_aliases(selected_speakers, script_speakers, voice_config, guide, log=print):
    """Set alias_of for selected speakers that are another form of a speaking
    guide character's name (guide_aliases), in voice_config.

    Returns (speakers that still need a persona, {speaker: label} newly aliased).
    alias_source marks such an alias and stays when the Voices tab clears or
    changes alias_of, so later runs keep that choice: no persona while an alias
    is set, a persona once it is cleared."""
    decided = {s for s in selected_speakers if voice_config.get(s, {}).get("alias_source") == "guide"}
    auto_aliases = guide_aliases([s for s in selected_speakers if s not in decided], script_speakers, guide)
    for speaker, label in auto_aliases.items():
        voice_config[speaker] = dict(voice_config.get(speaker, {}), alias_of=label, alias_source="guide")
        log(f"Alias: {speaker} -> {label} (the character guide lists '{speaker.lower()}' "
            f"among {label}'s names).")
    remaining = [s for s in selected_speakers if s not in auto_aliases
                 and not (s in decided and voice_config[s].get("alias_of"))]
    return remaining, auto_aliases


def same_spelling_aliases(speakers, names, log=print):
    """{speaker: name} for speakers that are another name of `names` spelled the same apart
    from case, punctuation and spaces (ДЖАЯ Д’АРК / ДЖАЯ Д'АРК). Each pair is aliased one way only.

    Similar names are only reported ("Check: ..."): a name inside a longer label
    (ДАРК in ДЖАЯ Д'АРК) can be another person."""
    aliases = {}
    for speaker in speakers:
        if speaker.upper() in NARRATOR_LABELS:
            continue
        key = spelling_key(speaker)
        same = next((n for n in names if n != speaker and n not in aliases and spelling_key(n) == key), None)
        if same:
            log(f"Alias: {speaker} -> {same} (the same label spelled differently).")
            aliases[speaker] = same
    for name, labels in similar_speakers([n for n in names if n not in aliases]).items():
        if name in speakers:
            _report_similar(name, labels, "similar names", log)
    return aliases


def apply_same_spelling_aliases(selected_speakers, names, voice_config, log=print):
    """Set alias_of for selected speakers that same_spelling_aliases matches, in voice_config.

    Returns (speakers that still need a persona, {speaker: name} newly aliased). Like
    apply_guide_aliases, alias_source marks the alias so a later run keeps the user's
    choice once the Voices tab clears or changes it."""
    decided = [s for s in selected_speakers if voice_config.get(s, {}).get("alias_source") == "spelling"]
    # A speaker that already has an alias uses that voice and is no candidate.
    names = [n for n in names if not voice_config.get(n, {}).get("alias_of")]
    aliases = same_spelling_aliases([s for s in selected_speakers if s not in decided], names, log)
    for speaker, name in aliases.items():
        voice_config[speaker] = dict(voice_config.get(speaker, {}), alias_of=name, alias_source="spelling")
    remaining = [s for s in selected_speakers if s not in aliases
                 and not (s in decided and voice_config[s].get("alias_of"))]
    return remaining, aliases


def report_same_person_candidates(speakers, script_speakers, guide, log=print):
    """Print speakers that may be another speaking character under a second label.

    These are not merged: a rank or role can name different people in different
    scenes. Short forms of a full name are merged before this (guide_aliases)."""
    for speaker, labels in same_person_candidates(speakers, guide).items():
        if any(label in script_speakers for label in labels):
            _report_similar(speaker, labels, "the character guide lists that name for "
                                             + ("them" if len(labels) > 1 else "this character"), log)


def _own_voice(speaker: str, voice_config: dict) -> str:
    """Another value when the user, or a run, gave `speaker` another voice, clip, transcript or alias."""
    entry = voice_config.get(speaker) or {}
    voice = routing.chosen_voice(speaker, {speaker: {**entry, "alias_of": None, "alias": None}}) or {}
    return _digest([entry.get("alias_of") or "", voice.get("type"),
                    *((voice.get(key) or "").strip() for key in ("voice", "ref_audio", "ref_text"))])


def mark_renewed(renew: dict, speaker: str, voice_config: dict) -> None:
    """`speaker` has the new voice that `renew` (new_progress) waits for."""
    renew["left"].remove(speaker)
    renew["voices"][speaker] = _own_voice(speaker, voice_config)


def select_speakers(names, voice_config: dict, config: dict, guide: dict, renew: dict | None, named=(),
                    new_only: bool = False, log=print) -> tuple[list, dict | None]:
    """(the speakers of the lines, `names`, that a run makes voices for, the `renew` of its checkpoint).

    `renew`: that of the checkpoint that the run goes on with. The speakers that the user named get a new voice,
    whatever they have, and one that got none waits for the next run, unless its voice was changed since. A
    speaker that has or gets an alias (set in `voice_config` for those of the guide and of the same spelling)
    gets none: its lines use the voice of the other."""
    speakers = [name for name in names if not named or name in named]
    todo, kept = speakers_to_voice(speakers, voice_config, config, new_only)
    if not new_only:
        if renew:
            voices = {s: voice for s, voice in renew["voices"].items() if _own_voice(s, voice_config) == voice}
            renew = {"voices": voices, "left": [s for s in renew["left"] if s in voices]}
        if named and not (renew and renew["left"] and set(renew["voices"]) == set(speakers)):
            renew = {"voices": {s: _own_voice(s, voice_config) for s in speakers}, "left": speakers}
        wanted = set(renew["left"] if renew else ()) | set(() if named else todo)
        todo = [s for s in speakers if s in wanted and not (voice_config.get(s) or {}).get("alias_of")]
        kept = {s: reason for s, reason in kept.items() if s not in todo}
    for speaker, reason in kept.items():
        target = (voice_config.get(speaker) or {}).get("alias_of")
        if not target:
            log(f"Check: the voice of {speaker} is your choice and stays, but nothing can render its lines: {reason}")
        elif target not in todo:
            log(f"Check: {speaker} uses the voice of {target}, and nothing can render that: {reason}")
    for speaker in speakers if named else ():
        if (voice_config.get(speaker) or {}).get("alias_of"):
            log(f"{speaker} gets no voice of its own: it uses that of {voice_config[speaker]['alias_of']}.")

    if todo and guide:
        log(f"Using the character guide ({len(guide)} characters) for persona facts.")
    if todo:
        todo, _ = apply_guide_aliases(todo, names, voice_config, guide, log)
        report_same_person_candidates(todo, names, guide, log)
        todo, _ = apply_same_spelling_aliases(todo, list(dict.fromkeys([*voice_config, *names])), voice_config, log)
    if renew and not new_only:
        renew = {**renew, "left": [s for s in renew["left"] if s in todo]}
    return todo, renew


def ready_personas(progress: dict, renew: dict | None) -> dict:
    """The compiled personas that a run uses. The LLM is asked again for one that a voice was made from when it gave
    no description for it, or when the user wants another voice."""
    return {speaker: persona for speaker, persona in progress.get("compiled", {}).items()
            if not (persona.get("used") and (persona.get("fallback") or speaker in (renew or {}).get("left", ())))}


def new_progress(fingerprint: str) -> dict:
    """The checkpoint of a run that has done nothing yet.
    "speakers": those of the last run; "voiced": those of them whose voice is made; "compiled": {speaker: persona},
    with "used" when a voice was made from it; "discovery": start_discovery; "renew": the speakers that the user
    named to get a new voice: "voices" {speaker: _own_voice when it was named or got the new one} and "left", those
    that have none yet; "aliases": {"checked": the speakers that the LLM was asked about, "found"}."""
    return {"fingerprint": fingerprint, "speakers": [], "voiced": [], "compiled": {}, "discovery": {}, "renew": None,
            "aliases": None}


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


def stale_reason(progress: dict, personas: dict, lines_current: bool, current_fingerprint: str, speakers) -> str | None:
    """Why the voices of `speakers`, whose personas the LLM writes, cannot be designed without it; None when they
    can. `personas`: ready_personas of `progress`."""
    missing = [speaker for speaker in speakers if speaker not in personas]
    if not speakers:
        return None
    if not progress or not progress["compiled"]:
        return "no persona is compiled"
    if not lines_current:
        return "the lines changed since"
    if progress["fingerprint"] != current_fingerprint:
        return "the settings or the character guide changed since"
    return f"there is none for {', '.join(missing[:5])}{' and others' if len(missing) > 5 else ''}" if missing else None


def status(root: str, config: dict, new_only: bool = False, named=()) -> dict:
    """{"stage": the last stage that is done for all speakers of the last run ("none", "discovered", "compiled" or
    "designed"), "speakers": those, "lines_current": they were read in the current lines, "compile_current": a
    run (advanced) that starts now, with `new_only` or for the speakers `named`, needs no LLM}. Writes nothing."""
    progress = read_progress(root)
    lines, lines_current = run_lines(root, config)
    voices = read_voices(os.path.join(root, "voice_config.json"))
    guide, narration = guide_of(root, config), read_narration(root)
    fingerprint = compile_fingerprint(lines["digest"], guide, config, advanced=True)
    names = list(dict.fromkeys(line["speaker"] for line in lines["lines"] if line["speaker"]))
    speakers, renew = select_speakers(names, voices, config, guide,
                                      progress["renew"] if progress.get("fingerprint") == fingerprint else None,
                                      named=set(named), new_only=new_only, log=lambda message: None)

    def by_llm(speakers):
        return [speaker for speaker in speakers if not given_description(speaker, config, narration)]
    reason = stale_reason(progress, ready_personas(progress, renew), lines_current, fingerprint, by_llm(speakers))
    progress = progress or new_progress("")
    ran = progress["speakers"]
    stage = ("none" if not ran
             else "designed" if set(ran) <= set(progress["voiced"])
             else "compiled" if set(by_llm(ran)) <= set(progress["compiled"])
             else "discovered" if set(by_llm(ran)) <= set(progress["discovery"].get("done", [])) else "none")
    return {"stage": stage, "speakers": ran, "lines_current": lines_current, "compile_current": bool(names) and reason is None}
