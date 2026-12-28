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
}
# What the narrator's voice is made from, by voice_source: further keys of the choice.
VOICE_DETAILS = {"preset": ("preset_voice",), "manual_clone": ("clip", "transcript"),
                 "designed_once": ("description", "sample"), "personas": ()}
PRESET_VOICES = ("Aiden", "Dylan", "Eric", "Ono_anna", "Ryan", "Serena", "Sohee", "Uncle_fu", "Vivian")
NARRATOR = "Narrator"       # the label of the one narrator
REVIEW_WINDOW = 4           # entries shown on each side of a batch in the contextual review
PERSONA_BATCH = 40

# What uses the GPU besides the models that the app itself loads ("app models").
GPU_SERVERS = ("llm", "design", "drama3")
_SERVER_DOWNLOADS = {"llm": ("llama.cpp", "llm"), "design": ("audio.cpp", "design"), "drama3": ("audio.cpp", "drama3")}
_ENGINE_DOWNLOADS = {"drama3": _SERVER_DOWNLOADS["drama3"], "qwen_base": ("qwen base",), "qwen_custom": ("qwen custom",)}
SIZES_GB = {"llama.cpp": 0.8, "llm": 35.2, "audio.cpp": 0.9, "drama3": 24.6, "design": 4.2,
            "qwen base": 4.3, "qwen custom": 4.3, "whisper": 1.6}

ORDER = ("import", "script", "review", "compile", "design", "voice", "render", "checks", "export")
# What a run that starts over does once, whatever the project has.
_ANEW = {"import", "script", "compile", "design", "voice"}


def choice_problems(choice: dict) -> list[str]:
    """Why no plan can be made for the choice."""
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


def _stage(name, path, body=None, *, server=None, models=False, downloads=()):
    """`server`: the one of GPU_SERVERS that the stage needs, `models`: whether the app loads a model on the GPU for it.
    Everything else leaves the GPU before."""
    stops = [other for other in GPU_SERVERS if other != server] if server or models else []
    return {"name": name, "services": ["app", *([server] if server else [])],
            "stops": stops + (["app models"] if server and not models else []),
            "downloads": list(dict.fromkeys([*_SERVER_DOWNLOADS.get(server, ()), *downloads])),
            "api": {"method": "POST", "path": path, "body": body or {}}}


def _render_engines(choice, state) -> set[str]:
    """The engines (routing.Route) that the lines are rendered by: those of the voices they have, and that of the voices
    that the choice makes for the others."""
    routes = (state or {}).get("routes") or {"": {"error": ""}}
    engines = {route["engine"] for route in routes.values() if "error" not in route}
    if any("error" in route for route in routes.values()):
        engines.add("qwen_custom" if choice["voice_source"] == "preset"
                    else "drama3" if choice["clone_engine"] == "drama3" else "qwen_base")
    return engines


def _stages(choice, state, anew, retry) -> dict:
    """{name: stage} of every stage that the choice can need. `anew`: whether the run starts over; `retry`: whether the
    script stage only asks again for the lines that lost their speakers. What a body lacks is known only when the stage
    starts: the ids and revisions of the book, the lines and the voices, and the file of an upload."""
    single = choice["narration"] == "single"
    checks = (state or {}).get("checks", True)
    engines = _render_engines(choice, state)
    personas = {"advanced": True, "batch_size": PERSONA_BATCH, "new_only": not anew}
    narrator = (state or {}).get("narrator") or NARRATOR
    script = {"only_failed": retry, **({"single_speaker": True, "speaker_name": NARRATOR} if single else {})}
    stages = [_stage("import", "/api/upload"),
              _stage("script", "/api/generate_script", script, server=None if single else "llm")]
    if not single:
        if choice["review"] != "none":
            contextual = choice["review"] == "contextual"
            stages.append(_stage("review", "/api/review_script" + ("_contextual" if contextual else ""),
                                 {"window_size": REVIEW_WINDOW} if contextual else {}, server="llm"))
        stages += [_stage("compile", "/api/generate_personas", {**personas, "compile_only": True}, server="llm"),
                   _stage("design", "/api/generate_personas", {**personas, "design_only": True}, server="design",
                          downloads=("whisper",))]
    elif choice["voice_source"] == "designed_once":
        stages.append(_stage("design", "/api/voice_design/preview", {
            "description": choice.get("description"), "sample_text": choice.get("sample"),
            "language": choice["language"]}, server="design"))
    elif choice["voice_source"] == "manual_clone":
        stages.append(_stage("voice", "/api/clone_voices/upload"))
    else:
        stages.append(_stage("voice", "/api/save_voice_config", {
            "voices": {narrator: {"type": "custom", "voice": choice.get("preset_voice")}}}))
    whisper = ("whisper",) if checks else ()
    stages += [_stage("render", "/api/generate_batch_fast", server="drama3" if "drama3" in engines else None,
                      models=bool(engines - {"drama3"}),
                      downloads=[name for engine in sorted(engines) for name in _ENGINE_DOWNLOADS[engine]] + [*whisper]),
               *([_stage("checks", "/api/check_clips", downloads=whisper)] if checks else []),
               _stage("export", "/api/merge")]
    return {stage["name"]: stage for stage in stages}


def book_stem(name: str | None) -> str:
    """What the names of a book file and of the text that the app made of it have in common."""
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0].casefold()


def project_state(config: dict, status: dict, routes: dict, compiled: bool, exports: dict) -> dict:
    """What plan_stages needs to know of a project, from the replies of GET /api/config, /api/project/status (without
    an error), /api/routes, /api/personas/status?new_only=true ("compile_current") and /api/exports."""
    return {**status["stages"], "book": config["current_file"], "lines": status["lines"], "narration": status["narration"]["mode"],
            "narrator": status["narration"]["narrator"] if status["lines"] else None,
            "retry": bool(status["retry_lines"] or status["waiting_answers"]), "routes": routes, "compiled": compiled,
            "checks": config["tts"]["check_clips"],
            "final": bool((exports.get("final") or {}).get("mp3", {}).get("current"))}


def conflict(choice: dict, state: dict) -> str | None:
    """Why the lines of the project are not those of the choice, None when they can be. A run that goes on with them
    would mix two books or two ways to narrate one."""
    if not state["lines"] or state["other_book"]:
        return None
    if choice.get("book") and state["book"] and book_stem(choice["book"]) != book_stem(state["book"]):
        return f"the project has the lines of {state['book']}, not of {choice['book']}"
    if state["narration"] != choice["narration"]:
        return (f'the script of the project was made for "{state["narration"]}" narration, not "{choice["narration"]}"'
                + (" (2. Script in the browser converts it to a multi-voice book, with its lines and clips)"
                   if choice["narration"] == "multi" else ""))
    if state["script_language"] not in (None, choice["language"]):
        return f"the script of the project was made as {state['script_language']}, not {choice['language']}"
    return None


def lacking_stages(choice: dict, state: dict) -> set[str]:
    """The stages that a project needs to get from its state to a final MP3, each judged alone."""
    if not state["lines"] or state["other_book"]:
        same = state["book"] and (not choice.get("book") or book_stem(choice["book"]) == book_stem(state["book"]))
        return {"script"} if same else {"import", "script"}
    multi = choice["narration"] == "multi"
    voiceless = any("error" in route for route in state["routes"].values())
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
    """The stages to run for the choice, in order: {"name", "services": what must run, "stops": what must not (GPU),
    "downloads": keys of SIZES_GB, "api": {"method", "path", "body"}}.

    Without `state` (project_state) all of them. With it those that the project lacks and those after them, which work
    on their result; a run that starts over (not choice["resume"]) also does what _ANEW names and `done`, the stages
    that it has behind it, does not. `skip`: stages that are not run (again) although the project lacks them.
    Raises ValueError for a choice that cannot be planned."""
    problems = choice_problems(choice)
    if problems:
        raise ValueError("; ".join(problems))
    anew = set() if choice["resume"] else _ANEW - set(done)
    if state is None:
        return list(_stages(choice, None, not choice["resume"], False).values())
    lacking = lacking_stages(choice, state)
    fresh_lines = bool(anew & {"import", "script"} or not state["lines"] or state["other_book"])
    if fresh_lines:
        # What the project has is about to be replaced: nothing of it is a reason to do or leave a stage.
        state = {**state, "routes": {}, "narrator": None}
    stages = _stages(choice, state, bool(anew), "script" in lacking and not fresh_lines)
    planned = ((anew | lacking) & stages.keys()) - set(skip)
    # What a stage changes is new work for all after it. Lines that got their speakers back are the exception: only
    # those that still lack something need a review or a voice.
    first = min((ORDER.index(name) for name in planned if fresh_lines or name != "script"), default=len(ORDER))
    if "script" in planned and not fresh_lines:
        first = min(first, ORDER.index("render") - 1)
    return [stage for name, stage in stages.items() if name in planned
            or (ORDER.index(name) > first and name not in skip)]


def one_stage(choice: dict, state: dict, name: str) -> dict:
    """The stage `name` of the choice for the project, whatever that lacks. Raises ValueError when the choice has none."""
    stages = _stages(choice, state, False, state["retry"])
    if name not in stages:
        raise ValueError(f"this choice has no {name} stage, only {', '.join(stages)}")
    return stages[name]


def required_settings(choice: dict, servers: dict) -> dict:
    """The settings that the app must have for a run of the choice. `servers` {service: the settings that lead the app to
    this one}."""
    needed = {"language": choice["language"]}
    if choice["voice_source"] != "preset":
        needed["tts"] = {"clone_engine": choice["clone_engine"]}
    for service in GPU_SERVERS:
        if any(service in stage["services"] for stage in _stages(choice, None, False, False).values()):
            for section, values in servers.get(service, {}).items():
                needed[section] = {**needed.get(section, {}), **values}
    return needed


def describe(stages: list[dict], present=(), sizes=None) -> list[str]:
    """The plan as text: the stages with their servers, then what is downloaded and how much disk that takes.
    `present`: the downloads that are there."""
    names = {"app": "Alexandria", "llm": "LLM", "design": "voice design", "drama3": "Drama 3", "app models": "models in Alexandria"}
    sizes = {**SIZES_GB, **(sizes or {})}
    lines = [f"  {n}. {stage['name']:<7} runs {' + '.join(names[s] for s in stage['services'])}"
             + (f"; stops {', '.join(names[s] for s in stage['stops'])}" if stage["stops"] else "")
             for n, stage in enumerate(stages, 1)]
    needed = list(dict.fromkeys(name for stage in stages for name in stage["downloads"]))
    missing = [name for name in needed if name not in present]
    lines.append("Downloads: " + (", ".join(f"{name} {sizes[name]} GB" for name in missing) if missing else "none"))
    return lines


def download_gb(stages: list[dict], present=(), sizes=None) -> float:
    """How much disk the missing downloads of the plan take."""
    sizes = {**SIZES_GB, **(sizes or {})}
    return sum(sizes[name] for name in {name for stage in stages for name in stage["downloads"]} - set(present))


def settings_changes(current: dict, wanted: dict, prefix="") -> list[tuple]:
    """[(name, value now, wanted value)] of the settings in `wanted` that `current` has otherwise."""
    changes = []
    for key, value in wanted.items():
        if isinstance(value, dict):
            changes += settings_changes(current.get(key) or {}, value, f"{prefix}{key}.")
        elif current.get(key) != value:
            changes.append((prefix + key, current.get(key), value))
    return changes
