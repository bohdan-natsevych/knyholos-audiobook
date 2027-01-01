"""What one choice of the local notebook needs: the stages from the book to the final MP3, with the servers of each, what
is stopped before it, what it downloads and the request that starts it; and which of them a project still lacks.

Pure: it knows no path, port or machine and asks nobody. The state of the project is what the app says (project_state).
Only the standard library: the notebook's kernel, another Python than the app's, imports it."""

# The values of a choice. The languages and clone engines are those of config_store.CAPABILITIES.
OPTIONS = {
    "language": ("Russian", "English"),
    "narration": ("single", "multi"),
    "voice_source": ("preset", "manual_clone", "designed_once", "personas"),
    "clone_engine": ("drama3", "qwen"),
    "review": ("none", "ordinary", "contextual"),
    # What to do about a voice of the one narrator that somebody chose in the browser and that is not the choice's.
    "saved_voice": ("ask", "keep", "replace"),
}
# What the narrator's voice is made from, by voice_source: further keys of the choice.
VOICE_DETAILS = {"preset": ("preset_voice",), "manual_clone": ("clip", "transcript"),
                 "designed_once": ("description", "sample"), "personas": ()}
PRESET_VOICES = ("Aiden", "Dylan", "Eric", "Ono_anna", "Ryan", "Serena", "Sohee", "Uncle_fu", "Vivian")
NARRATOR = "Narrator"       # the label of the one narrator
NO_SPEAKER = "(no speaker)"     # what GET /api/routes calls the lines without one
REVIEW_WINDOW = 4           # entries shown on each side of a batch in the contextual review
PERSONA_BATCH = 40

# What uses the GPU besides the models that the app itself loads ("app models").
GPU_SERVERS = ("llm", "design", "drama3")
_SERVER_DOWNLOADS = {"llm": ("llama.cpp", "llm"), "design": ("audio.cpp", "design"), "drama3": ("audio.cpp", "drama3")}
_ENGINE_DOWNLOADS = {"drama3": _SERVER_DOWNLOADS["drama3"], "qwen_base": ("qwen base",), "qwen_custom": ("qwen custom",)}
SIZES_GB = {"llama.cpp": 0.8, "llm": 35.2, "audio.cpp": 0.9, "drama3": 24.6, "design": 4.2,
            "qwen base": 4.3, "qwen custom": 4.3, "qwen design": 4.3, "tinyasr": 0.03}
_UNPACKED_GB = {"llama.cpp": 1.4, "audio.cpp": 1.1}     # beside the zip files, which stay

# The PC that the numbers were measured on: names, not limits. `per_stage`: the most that was in use on it, by what a
# stage puts on the GPU (its "gpu") and, for the files that it writes, by its name. `vram_gb` is that of the whole card, the
# desktop included, `ram_gb` that of the server, `ram_free_gb` the least RAM that was free when a run began that went
# well. None or missing: nobody measured it.
# LLM: production/evidence/runtime/runs/peaks_D30.txt, its RAM of a longer run: n05_llm_selection/runs/q4_ram.csv beside it.
# Drama 3: n06_32_*.csv in that folder. Voice design: 12.0 GB beside the LLM that had 6.9 GB, and the desktop. Files of a
# render: a book of 15 hours.
PROFILE = {
    "gpu_name_pattern": "RTX 3060", "ram_gb": 48, "llm_name": "qwen4-35b-a3b",
    "per_stage": {"llm": {"vram_gb": 10.4, "ram_gb": 37.7, "ram_free_gb": 28.8}, "drama3": {"vram_gb": 11.8, "ram_gb": 36.5},
                  "design": {"vram_gb": 5.6, "ram_gb": None}, "app models": {"vram_gb": None, "ram_gb": None},
                  "render": {"disk_gb": 5}}}
# How many layers of the model had their experts in RAM then, and what each further one frees on the GPU.
_LAYERS_IN_RAM = {"llm": 30, "drama3": 32}
_LAYER_GB = 0.43
# How much of a measured peak need not be free. The desktop of that PC holds 0.4 to 2.4 GB, and the stages run beside it, also
# where their peak fills the card: Windows moves its memory out of their way. The LLM was measured beside 0.7 GB, with room
# left. So 3.7 GB held by others stop it and Drama 3, less than the desktop with the server of another stage.
_DESKTOP_GB = {"llm": 2.1, "drama3": 3.5, "design": 3.5}
_LEAST_DISK_GB = 1      # a stage that writes files stops with less free; with less than its "disk_gb" it warns

ORDER = ("import", "script", "review", "compile", "design", "voice", "render", "checks", "export")
# What a run that starts over does once, whatever the project has. The voice of one narrator is none of it: voice_state
# says whether it is the choice's.
_ANEW = {"single": {"import", "script"}, "multi": {"import", "script", "compile", "design"}}


def choice_problems(choice: dict | None) -> list[str]:
    """Why no plan can be made for the choice."""
    if choice is None:
        return ["There is no choice to plan."]
    problems = [f"{key} is {choice.get(key)!r}: use one of {', '.join(values)}"
                for key, values in OPTIONS.items() if choice.get(key) not in values]
    if not problems and (choice["narration"] == "multi") != (choice["voice_source"] == "personas"):
        problems.append('voice_source "personas" makes a voice for each character of a "multi" book; '
                        'the narrator of a "single" one gets "preset", "manual_clone" or "designed_once"')
    if choice.get("voice_source") == "preset" and choice.get("preset_voice") and choice["preset_voice"] not in PRESET_VOICES:
        problems.append(f"preset_voice is {choice['preset_voice']!r}: use one of {', '.join(PRESET_VOICES)}")
    return problems


def missing_details(choice: dict) -> list[str]:
    """The keys of the choice that its voice_source needs and that are empty."""
    return [key for key in VOICE_DETAILS[choice["voice_source"]] if not (choice.get(key) or "").strip()]


def voice_wish(choice: dict, clip_sha256: str | None = None) -> dict:
    """What the choice makes the narrator's voice from. `clip_sha256`: the digest of its clip, which is no file name."""
    return {"voice_source": choice["voice_source"],
            **{key: clip_sha256 if key == "clip" else choice.get(key) for key in VOICE_DETAILS[choice["voice_source"]]}}


def voice_state(choice: dict, saved: dict | None, usable: bool, record: dict | None, clip_sha256: str | None = None) -> str:
    """How the voice of the one narrator is related to the choice. `saved`: its settings, None without a voice; `usable`:
    whether something renders it; `record`: the voice that a run gave this book, {"settings", "made_from": voice_wish}.
    "none", "choice" (it is that of the choice), "given" (a run gave it, and the choice needs another one) or "other"
    (somebody chose or changed it in the browser)."""
    if not saved:
        return "none"

    def heard(settings):
        return [settings.get(key) for key in ("type", "voice", "ref_audio", "ref_text", "alias_of")]
    wish = voice_wish(choice, clip_sha256)
    if record and record["made_from"] == wish and heard(saved) == heard(record["settings"]):
        fits = True
    elif saved.get("alias_of"):
        fits = False
    elif choice["voice_source"] == "preset":
        fits = (saved.get("type"), saved.get("voice")) == ("custom", choice["preset_voice"])
    else:       # nobody can tell from a clip in the app which file it was
        fits = (choice["voice_source"] == "designed_once" and saved.get("type") == "clone"
                and (saved.get("description"), saved.get("ref_text")) == (choice["description"], choice["sample"]))
    if fits:
        return "choice" if usable else "given"
    return "given" if record and record["settings"] == saved else "other"


def _gets_voice(choice, state) -> bool:
    """Whether the one narrator needs the voice of the choice, instead of the one it has."""
    return state["narrator"] in state["routes"] and (
        state["voice"] in ("none", "given") or (state["voice"] == "other" and choice["saved_voice"] == "replace"))


def _stage(name, path, body=None, *, server=None, models=False, unloads=None, downloads=(), features=()):
    """`server`: the one of GPU_SERVERS that the stage needs, `models`: whether the app loads a model on the GPU for it,
    `unloads`: whether the app drops those it has loaded before (default: when it needs none itself). Everything else
    leaves the GPU before. `features`: see plan_stages."""
    stops = [other for other in GPU_SERVERS if other != server] if server or models else []
    unloads = bool(server) and not models if unloads is None else unloads
    return {"name": name, "services": ["app", *([server] if server else [])],
            "gpu": [*([server] if server else []), *(["app models"] if models else [])],
            "stops": stops + (["app models"] if unloads else []),
            "downloads": list(dict.fromkeys([*_SERVER_DOWNLOADS.get(server, ()), *downloads])),
            "features": ["llm"] if server == "llm" else [*features],
            "api": {"method": "POST", "path": path, "body": body or {}}}


def _design_stage(state, path, body, tinyasr=()):
    """`tinyasr`: ("tinyasr",) when it hears the clips, which is the name of a download and of a feature."""
    features = ("qwen_design", *tinyasr)
    if (state or {}).get("design_engine") == "pytorch":     # a model of the app designs
        return _stage("design", path, body, models=True, unloads=True, downloads=("qwen design", *tinyasr), features=features)
    return _stage("design", path, body, server="design", downloads=tinyasr, features=features)


def _render_engines(choice, state) -> set[str]:
    """The engines (routing.Route) that the lines are rendered by: those of the voices they have, and that of the voices
    that the choice makes for the others."""
    routes = (state or {}).get("routes") or {"": {"error": ""}}
    if choice["narration"] == "single" and state and state["routes"] and _gets_voice(choice, state):
        routes = {**routes, state["narrator"]: {"error": ""}}
    engines = {route["engine"] for route in routes.values() if "error" not in route}
    if any("error" in route for route in routes.values()):
        engines.add("qwen_custom" if choice["voice_source"] == "preset"
                    else "drama3" if choice["clone_engine"] == "drama3" else "qwen_base")
    return engines


def _stages(choice, state, anew, retry) -> dict:
    """{name: stage} of every stage that the choice can need. `anew`: those that a run which starts over
    still has to do; `retry`: whether the script stage only asks again for the lines that lost their speakers. What a
    body lacks is known only when the stage starts: the ids and revisions of the book, the lines and the voices, and the
    file of an upload."""
    single = choice["narration"] == "single"
    checks = (state or {}).get("checks", True)
    engines = _render_engines(choice, state)

    def personas(name):
        return {"advanced": True, "batch_size": PERSONA_BATCH, "new_only": name not in anew, f"{name}_only": True}
    narrator = (state or {}).get("narrator") or NARRATOR
    script = {"only_failed": retry, **({"single_speaker": True, "speaker_name": NARRATOR} if single else {})}
    stages = [_stage("import", "/api/upload"),
              _stage("script", "/api/generate_script", script, server=None if single else "llm")]
    if not single:
        if choice["review"] != "none":
            contextual = choice["review"] == "contextual"
            stages.append(_stage("review", "/api/review_script" + ("_contextual" if contextual else ""),
                                 {"window_size": REVIEW_WINDOW} if contextual else {}, server="llm"))
        stages += [_stage("compile", "/api/generate_personas", personas("compile"), server="llm"),
                   _design_stage(state, "/api/generate_personas", personas("design"), ("tinyasr",))]
    elif choice["voice_source"] == "designed_once":
        stages.append(_design_stage(state, "/api/voice_design/preview", {
            "description": choice.get("description"), "sample_text": choice.get("sample"), "language": choice["language"]}))
    elif choice["voice_source"] == "manual_clone":
        stages.append(_stage("voice", "/api/clone_voices/upload"))
    else:
        stages.append(_stage("voice", "/api/save_voice_config", {
            "voices": {narrator: {"type": "custom", "voice": choice.get("preset_voice")}}}))
    tinyasr = ("tinyasr",) if checks else ()
    stages += [_stage("render", "/api/generate_batch_fast", server="drama3" if "drama3" in engines else None,
                      models=bool(engines - {"drama3"}),
                      downloads=[name for engine in sorted(engines) for name in _ENGINE_DOWNLOADS[engine]] + [*tinyasr],
                      features=(*sorted(engines), *tinyasr)),
               *([_stage("checks", "/api/check_clips", downloads=tinyasr, features=tinyasr)] if checks else []),
               _stage("export", "/api/merge", features=("export",))]
    return {stage["name"]: stage for stage in stages}


def project_state(config: dict, status: dict, routes: dict, compiled: bool, exports: dict,
                  book_sha256: str | None = None) -> dict:
    """What plan_stages needs to know of a project, from the replies of GET /api/config, /api/project/status (without
    an error), /api/routes, /api/personas/status?new_only=true ("compile_current") and /api/exports; for a choice with
    one narrator also "voice" (voice_state). `book_sha256`: the digest of the choice's book file, None for the book of
    the project, whatever it is."""
    narration = status["narration"]
    return {**status["stages"], "book": config["current_file"], "source_id": config["source_id"],
            "same_book": book_sha256 in (None, config["uploaded_sha256"]), "lines": status["lines"], "narration": narration["mode"],
            "narrator": narration.get("relabelled", narration["narrator"]) if status["lines"] else None,
            "retry": bool(status["retry_lines"] or status["waiting_answers"]), "routes": routes, "compiled": compiled,
            "checks": config["tts"]["check_clips"], "design_engine": config["tts"]["voice_design_engine"],
            "final": bool((exports.get("final") or {}).get("mp3", {}).get("current"))}


def conflict(choice: dict, state: dict) -> str | None:
    """Why the lines of the project are not those of the choice, None when they can be. A run that goes on with them
    would mix two books or two ways to narrate one."""
    if not state["lines"]:
        return None
    if not state["same_book"]:
        return (f"{choice['book']} is not the book of the project ({state['book'] or 'its file is gone'}): it is another one, "
                "or its file changed since the upload")
    if state["other_book"]:     # the choice's book was uploaded over them: it gets its own
        return None
    if state["narration"] != choice["narration"]:
        return (f'the script of the project was made for "{state["narration"]}" narration, not "{choice["narration"]}"'
                + (" (2. Script in the browser converts it to a multi-voice book, with its lines and clips)"
                   if choice["narration"] == "multi" else ""))
    if state["script_language"] not in (None, choice["language"]):
        return f"the script of the project was made as {state['script_language']}, not {choice['language']}"
    return None


def _replaces_lines(choice, state, done) -> bool:
    return (not choice["resume"] and "script" not in done) or not state["lines"] or state["other_book"]


def _voices_that_stay(choice, state) -> dict:
    """What is known of the voices when the run replaces the lines: only one narrator of the same book keeps its own."""
    stays = choice["narration"] == "single" and state["same_book"] and state["narrator"] == NARRATOR
    return {"narrator": NARRATOR, "voice": state["voice"] if stays else "none",
            "routes": {NARRATOR: state["routes"].get(NARRATOR, {"error": ""}) if stays else {"error": ""}}}


def voice_conflict(choice: dict, state: dict, done=()) -> str | None:
    """Why the run would end without the choice's voice or lose one that somebody chose; None when neither can be."""
    if choice["narration"] != "single" or choice["saved_voice"] != "ask":
        return None
    if _replaces_lines(choice, state, done):
        state = {**state, **_voices_that_stay(choice, state)}
    if state["voice"] != "other" or state["narrator"] not in state["routes"]:
        return None
    return f"{state['narrator']} has a voice in 3. Voices that is not the one of the choice"


def lacking_stages(choice: dict, state: dict) -> set[str]:
    """The stages that a project needs to get from its state to a final MP3, each judged alone."""
    if not state["lines"] or state["other_book"]:
        return {"script"} if state["book"] and state["same_book"] else {"import", "script"}
    multi = choice["narration"] == "multi"
    voiceless = (any("error" in route for speaker, route in state["routes"].items() if speaker != NO_SPEAKER) if multi
                 else _gets_voice(choice, state))
    # A review replaces all lines: edits and clips would be lost.
    reviewed = state["review"] == "done" or state["edited"] or state["clips"]
    lacking = {
        "script": multi and state["retry"],
        "review": multi and choice["review"] != "none" and not reviewed,
        "compile": multi and voiceless and not state["compiled"],
        "design": voiceless and choice["voice_source"] in ("personas", "designed_once"),
        "voice": voiceless,
        "render": state["to_render"] is None or state["to_render"],
        "checks": state["checks"] and state["unheard"],
        "export": not state["final"]}
    return {name for name, needed in lacking.items() if needed}


def plan_stages(choice: dict, state: dict | None = None, done=(), skip=()) -> list[dict]:
    """The stages to run for the choice, in order: {"name", "services": what must run, "gpu": what it puts on the GPU,
    "stops": what must not run (GPU), "downloads": keys of SIZES_GB, "features": what GET /api/readiness is asked for,
    "api": {"method", "path", "body"}}.

    Without `state` (project_state) all of them. With it those that the project lacks and those after them, which work
    on their result; a run that starts over (not choice["resume"]) also does what _ANEW names and `done`, the stages
    that it has behind it, does not. `skip`: stages that are not run (again) although the project lacks them.
    Raises ValueError for a choice that cannot be planned."""
    problems = choice_problems(choice)
    if problems:
        raise ValueError("; ".join(problems))
    anew = set() if choice["resume"] else _ANEW[choice["narration"]] - set(done)
    if state is None:
        return list(_stages(choice, None, anew, False).values())
    lacking, fresh_lines = lacking_stages(choice, state), _replaces_lines(choice, state, done)
    if fresh_lines:
        # The lines are about to be replaced: nothing of them is a reason to do or leave a stage.
        state = {**state, **_voices_that_stay(choice, state)}
        if not state["same_book"]:      # also when another project was opened since its upload
            lacking.add("import")
    stages = _stages(choice, state, anew, "script" in lacking and not fresh_lines)
    kept = {"voice", "design"} if choice["narration"] == "single" and not _gets_voice(choice, state) else set()
    planned = ((anew | lacking) & stages.keys()) - set(skip) - kept
    # What a stage changes is new work for all after it. Lines that got their speakers back are the exception: only
    # those that still lack something need a review or a voice.
    first = min((ORDER.index(name) for name in planned if fresh_lines or name != "script"), default=len(ORDER))
    if "script" in planned and not fresh_lines:
        first = min(first, ORDER.index("render") - 1)
    return [stage for name, stage in stages.items() if name in planned
            or (ORDER.index(name) > first and name not in {*skip, *kept})]


def one_stage(choice: dict, state: dict, name: str) -> dict:
    """The stage `name` of the choice for the project, whatever that lacks. Raises ValueError when the choice has none."""
    stages = _stages(choice, state, (), state["retry"])
    if name not in stages:
        raise ValueError(f"this choice has no {name} stage, only {', '.join(stages)}")
    return stages[name]


def _least_free_gpu_gb(part, layers) -> float:
    """How much of the card must be free before `part` of a stage goes there. `layers`: how many of its layers have their
    experts in RAM, None: as many as in the measurement. Fewer count as these: what they take was not measured."""
    peak = PROFILE["per_stage"][part]["vram_gb"]
    if peak is None:        # at the least the weights
        return SIZES_GB["qwen base"]
    more = max(0, layers - _LAYERS_IN_RAM[part]) if layers else 0
    return max(0.0, peak - _DESKTOP_GB[part] - more * _LAYER_GB)


_NAMES = {"app": "Knyholos", "llm": "LLM", "design": "voice design", "drama3": "Drama 3", "app models": "models in Knyholos"}
_LAYER_SETTINGS = {"llm": "n_cpu_moe", "drama3": "drama3_cpu_expert_layers"}


def preflight(stage: dict, available: dict) -> list[dict]:
    """What a stage (its "name", "gpu" and "downloads") lacks on this PC before it starts: [{"stops": whether it must not
    start, "waits": whether that can pass by itself when a server has just ended, "text"}].

    `available`: "gpu_name", "gpu_free_gb", "gpu_total_gb" (None: nobody knows) and "gpu_programs", those that use the card;
    "ram_free_gb", "ram_total_gb"; "models_disk_gb", free where the downloads go, and "data_disk_gb", where the audio goes,
    None for the same drive; "there_gb" {download: how much of it is there}. Optional: "loaded", the parts of the stage's
    "gpu" that are there already, "layers" {part: its layers with experts in RAM} and "unknown", parts and downloads other
    than those that were measured."""
    unknown, findings = available.get("unknown", ()), []
    who = f"The {stage['name']} stage" if stage["name"] in ORDER else f"The {stage['name']}"

    def found(text, stops=True, waits=False):
        findings.append({"stops": stops, "waits": waits, "text": text})
    parts = [part for part in stage["gpu"] if part not in available.get("loaded", ()) and part not in unknown]
    free, total = available["gpu_free_gb"], available["gpu_total_gb"]
    needed = {part: _least_free_gpu_gb(part, available.get("layers", {}).get(part)) for part in parts}
    if parts and total is not None and PROFILE["gpu_name_pattern"] not in available["gpu_name"]:
        found(f"the memory that a stage needs was measured on an {PROFILE['gpu_name_pattern']}, and this GPU is "
              f"{available['gpu_name']}", stops=False)
    if parts and total is not None and free < sum(needed.values()):
        text = (f"{who} needs at least {sum(needed.values()):.1f} GB of free GPU memory, and {free:.1f} of {total:.1f} GB "
                f"are free. Programs that use the GPU: {', '.join(available['gpu_programs']) or 'none that Windows names'}. ")
        if len(stage["gpu"]) > 1:
            text += ("Its lines have voices of Drama 3 and of Qwen, whose models are then on the GPU together. Use one engine for "
                     'all voices: Qwen as the Clone Voice Engine in 1. Setup, or clone voices in place of the preset voices in 3. Voices. '
                     f"Or raise {_LAYER_SETTINGS['drama3']} in app\\local_models.py and run Step 1.")
        else:
            text += "Close those that you do not need" + "".join(
                f", or raise {_LAYER_SETTINGS[part]} in app\\local_models.py by 4 and run Step 1" for part in parts if part in _LAYER_SETTINGS
            ) + ". Then run this cell again."
        found(text, waits=sum(needed.values()) <= total)
    for part in parts:
        least = PROFILE["per_stage"][part].get("ram_free_gb")
        if least and available["ram_free_gb"] < least:
            found(f"a run of the {_NAMES[part]} server that went well began with {least:.1f} GB of free RAM; "
                  f"{available['ram_free_gb']:.1f} of {available['ram_total_gb']:.1f} GB are free. It may swap and be very slow",
                  stops=False)
    left = {name: gb for name in stage["downloads"] if name not in unknown and (gb := _still_to_get(name, available["there_gb"]))}
    writes = PROFILE["per_stage"].get(stage["name"], {}).get("disk_gb") or 0
    drives = [(left, writes, available["models_disk_gb"])] if available["data_disk_gb"] is None else [
        (left, 0, available["models_disk_gb"]), ({}, writes, available["data_disk_gb"])]
    for downloads, files, disk in drives:
        fetched = sum(downloads.values())
        if disk < (need := fetched + (_LEAST_DISK_GB if files else 0)):
            what = " and ".join([*([f"downloads ({', '.join(downloads)})"] if downloads else []), *(["its audio"] if files else [])])
            found(f"{who} needs at least {need:.1f} GB of free disk space for {what}, and {disk:.1f} GB are free. "
                  "Make room, then run this cell again.")
        elif files and disk < fetched + files:
            found(f"the audio of a book of 15 hours takes about {files} GB of disk"
                  + (f", beside {fetched:.1f} GB of downloads" if fetched else "") + f", and {disk:.1f} GB are free", stops=False)
    return findings


def _still_to_get(name, there_gb) -> float:
    """How much disk the rest of a download takes, unpacked files included."""
    return max(0.0, SIZES_GB[name] + _UNPACKED_GB.get(name, 0) - there_gb.get(name, 0))


def required_settings(choice: dict, servers: dict) -> dict:
    """The settings that the app must have for a run of the choice. `servers` {service: the settings that lead the app to
    this one}."""
    needed = {"language": choice["language"]}
    if choice["voice_source"] != "preset":
        needed["tts"] = {"clone_engine": choice["clone_engine"]}
    for service in GPU_SERVERS:
        if any(service in stage["services"] for stage in _stages(choice, None, (), False).values()):
            for section, values in servers.get(service, {}).items():
                needed[section] = {**needed.get(section, {}), **values}
    return needed


def describe(stages: list[dict], present=()) -> list[str]:
    """The plan as text: the stages with their servers, then what is downloaded and how much disk that takes.
    `present`: the downloads that are there."""
    lines = [f"  {n}. {stage['name']:<7} runs {' + '.join(_NAMES[s] for s in stage['services'])}"
             + (f"; stops {', '.join(_NAMES[s] for s in stage['stops'])}" if stage["stops"] else "")
             for n, stage in enumerate(stages, 1)]
    needed = list(dict.fromkeys(name for stage in stages for name in stage["downloads"]))
    missing = [name for name in needed if name not in present]
    lines.append("Downloads: " + (", ".join(f"{name} {SIZES_GB[name]} GB" for name in missing) if missing else "none"))
    return lines


def download_gb(stages: list[dict], there_gb: dict) -> float:
    """How much disk the rest of the plan's downloads takes, unpacked files included. `there_gb`: see preflight."""
    return sum(_still_to_get(name, there_gb) for name in {name for stage in stages for name in stage["downloads"]})


def settings_changes(current: dict, wanted: dict, prefix="") -> list[tuple]:
    """[(name, value now, wanted value)] of the settings in `wanted` that `current` has otherwise."""
    changes = []
    for key, value in wanted.items():
        if isinstance(value, dict):
            changes += settings_changes(current.get(key) or {}, value, f"{prefix}{key}.")
        elif current.get(key) != value:
            changes.append((prefix + key, current.get(key), value))
    return changes
