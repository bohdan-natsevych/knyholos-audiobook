"""G2, language and settings: what this release refuses starts nothing and changes no file, and one changed setting makes
exactly the clips, checks and references old that were made with it.

  <python> -B qualification/g2_settings.py [--work DIR] [CASE...]      with fake model servers (harness.py)
  <python> -B qualification/g2_settings.py --real WORK --kernel PYTHON      with the real engines (steps/g2_real.py)"""
import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from harness import EN_BOOK, HERE, PROBE, RU_BOOK, App, notebook, run_cases, until

import config_store
import drama3_tts
import jobs
import test_api

TASKS = sorted(jobs.TASKS - {"lora_training"})      # the status of a closed feature is a 404
LANGUAGES = ("Auto", "auto", "Ukrainian", "Chinese", "russian", "ru", "Klingon", "", 5)
RETIRED = {"tts.clone_engine": ("espeech", "omnivoice", "Drama3", ""), "tts.mode": ("external", "gradio"),
           "tts.device": ("cpu", "mps", "rocm", "cuda", "cuda:-1", ""), "tts.voice_design_engine": ("gradio", ""),
           "tts.clone_instruct_mode": ("traits_only", "")}
VOICE_TYPES = ("lora", "builtin_lora", "external", "design", "espeech", "Clone", "")


def nested(setting, value):
    """{"tts": {"device": value}} for "tts.device"."""
    *section, name = setting.split(".")
    return {section[0]: {name: value}} if section else {name: value}


def job_ids(app):
    """The latest job of every task: a request that starts one changes it."""
    return {task: app.get(f"/api/status/{task}")["job_id"] for task in TASKS}


def refused(app, requests_, status, reason):
    """{name of a request: what is wrong} of those that are not refused with this status and reason, or change a file or
    start a job. `reason` (name) gives the text that the reply must have."""
    wrong = {}
    for name, (method, path, body) in requests_.items():
        files, started = app.digests(), job_ids(app)
        reply = app.send(method, path, body)
        now = app.digests()
        changed = [rel for rel in files.keys() | now.keys() if files.get(rel) != now.get(rel)]
        if reply.status_code != status or reason(name) not in reply.text or changed or started != job_ids(app):
            wrong[name] = (reply.status_code, reply.text[:200], changed, started == job_ids(app))
    return wrong


def not_there(value):
    return config_store.not_available(value or '\\"\\"') if isinstance(value, str) else ""


# --- Cases ----------------------------------------------------------------------------------------------------------------

def refused_values(check, fakes, work):
    """Auto, Ukrainian, unknown strings, retired engines, devices, modes and voice types, posted to every endpoint that takes
    a language, a setting or a voice type."""
    app = App(work / "app", fakes)
    app.upload(RU_BOOK)
    app.make_script()
    app.make_voices()
    app.render(range(12))
    asked = len(fakes.asked)
    preview = app.post("/api/voice_design/preview", {"description": "x", "sample_text": "Вечер был тихий."})
    file = preview["audio_url"].rsplit("/", 1)[1]
    voice = app.get("/api/voice_design/list")[0]["id"]
    design = {"name": "n", "description": "x", "sample_text": "x"}
    by_value = {}
    for value in LANGUAGES:
        for name, request in {
                "save the settings": ("POST", "/api/config", {"language": value}),
                "impact": ("POST", "/api/config/impact", {"language": value}),
                "default prompts": ("GET", f"/api/default_prompts?language={value}", None),
                "preview": ("POST", "/api/voice_design/preview", {**design, "language": value}),
                "save a design": ("POST", "/api/voice_design/save", {**design, "preview_file": file, "language": value}),
                "change a design": ("PUT", f"/api/voice_design/{voice}", {"name": "n", "description": "x", "text": "x",
                                                                          "preview_file": file, "language": value})}.items():
            by_value[f"{name}: {value!r}"] = (request, "" if name == "default prompts" and value == 5 else not_there(value))
    for setting, values in RETIRED.items():
        for value in values:
            # The reason of a Literal lists its values.
            text = not_there(value) if setting in ("tts.clone_engine", "tts.mode", "tts.device") else "Input should be"
            for path in ("/api/config", "/api/config/impact"):
                by_value[f"{path} {setting}: {value!r}"] = (("POST", path, nested(setting, value)), text)
    revision = app.lists()["voice_revision"]
    for value in VOICE_TYPES:
        instead = "Design a reference and save it as a clone voice." if value == "design" else not_there(value)
        by_value[f"voice type: {value!r}"] = (("POST", "/api/save_voice_config", {
            "revision": revision, "voices": {"NARRATOR": {"type": value, "voice": "Ryan"}}}), instead)
    for name, setting in {"an old setting": "tts.espeech_url", "a language of a section": "tts.language", "a name": "voice_mode"}.items():
        by_value[name] = (("POST", "/api/config", nested(setting, "x")), "unknown setting")
    by_value["readiness of a retired engine"] = (("GET", "/api/readiness?features=espeech", None), "")
    wrong = refused(app, {name: request for name, (request, _) in by_value.items()}, 422, lambda name: by_value[name][1])
    check(f"{len(by_value)} requests with a value that is not offered: refused with 422 and the reason, no job, no file: faults", wrong, {})

    closed = {}
    for path, methods in app.get("/openapi.json")["paths"].items():
        if path.startswith(("/api/lora", "/api/dataset_builder", "/api/preparer")):
            closed |= {f"{method} {path}": (method.upper(), re.sub(r"\{\w+\}", "x", path), {}) for method in methods}
    wrong = refused(app, closed, 404, lambda name: "is not available in this release")
    check(f"{len(closed)} endpoints of the features that are closed: refused with 404, no job, no file: faults",
          (len(closed) > 20, wrong), (True, {}))
    check("requests to the model servers meanwhile, but for the preview", len(fakes.asked) - asked, 1)


def refused_files(check, fakes, work):
    """The same values in config.json and voice_config.json on the disk, as an older version or a hand left them."""
    app = App(work / "app", fakes)
    app.upload(RU_BOOK)
    app.make_script()
    app.make_voices()
    app.render(range(12))
    source, page = app.get("/api/config")["source_id"], app.lists()
    start = {"script": ("POST", "/api/generate_script", {"source_id": source, "only_failed": False}),
             "personas": ("POST", "/api/generate_personas", {}), "render": ("POST", "/api/generate_batch", page),
             "render fast": ("POST", "/api/generate_batch_fast", page),
             "render a line": ("POST", f"/api/chunks/{page['uids'][20]}/generate", {"voice_revision": page["voice_revision"]}),
             "review": ("POST", "/api/review_script", None), "context review": ("POST", "/api/review_script_contextual", {}),
             "check clips": ("POST", "/api/check_clips", {}),
             "preview": ("POST", "/api/voice_design/preview", {"description": "x", "sample_text": "x"})}
    config, asked = app.json("config.json"), len(fakes.asked)
    for setting, value in {"language": "Ukrainian", "tts.clone_engine": "espeech", "tts.mode": "external", "tts.device": "cpu"}.items():
        *section, name = setting.split(".")
        old = json.loads(json.dumps(config))
        (old[section[0]] if section else old)[name] = value
        app.write("config.json", json.dumps(old).encode())
        app.restart()
        # After a start no list of lines is known, so a batch render is refused for that before the settings are read.
        unknown = dict.fromkeys(("render", "render fast"), "The lines changed since they were loaded")
        wrong = refused(app, start, 409, lambda name: unknown.get(name, "config.json is invalid"))
        check(f"config.json with {setting} {value}, at a start: {len(start) - len(unknown)} kinds of work are refused for the file (409,"
              f" which file), the {len(unknown)} batch renders because no list of lines is known, no job, no file: faults", wrong, {})
        check("  the setting that the page names", [p.split(":")[0] for p in app.send("GET", "/api/config").json()["problems"]], [setting])
    app.write("config.json", json.dumps(config).encode())
    app.restart()
    app.lists()

    voices = app.json("voice_config.json")
    for kind in ("lora", "builtin_lora", "external", "design"):
        app.write("voice_config.json", json.dumps({**voices, "NARRATOR": {"type": kind, "voice": "x", "adapter_id": "x"}}).encode())
        page = app.lists()
        narrator = [line["uid"] for line in app.lines() if line["speaker"] == "NARRATOR"]
        page["uids"] = narrator
        renders = {"render": ("POST", "/api/generate_batch", page), "render fast": ("POST", "/api/generate_batch_fast", page),
                   "render a line": ("POST", f"/api/chunks/{narrator[0]}/generate", {"voice_revision": page["voice_revision"]})}
        reason = "Design a reference" if kind == "design" else f"voice type {kind} is not available in this release"
        check(f"a stored {kind} voice: no render of its lines, which are pending, and its route says why: faults",
              (refused(app, renders, 409, lambda name: reason), reason in app.get("/api/routes")["NARRATOR"]["error"],
               {line["status"] for line in app.lines() if line["speaker"] == "NARRATOR"}), ({}, True, {"pending"}))
    check("requests to the model servers", len(fakes.asked) - asked, 0)


def foreign_reference(check, fakes, work):
    """A reference recorded in the other language, assigned by hand to a speaker of a Russian book."""
    app = App(work / "app", fakes)
    app.upload(RU_BOOK)
    app.make_script()
    app.make_voices()
    app.render(range(12))
    english = app.design("English", language="English")
    app.save_voices({"NARRATOR": english})
    check("the app records the language of the clip", app.json("voice_config.json")["NARRATOR"]["ref_language"], "English")
    narrator = [line["uid"] for line in app.lines() if line["speaker"] == "NARRATOR"]
    others = [line["uid"] for line in app.lines() if line["speaker"] != "NARRATOR"]

    def renders(uids):
        page = {**app.lists(), "uids": uids}
        return {"render": ("POST", "/api/generate_batch", page), "render fast": ("POST", "/api/generate_batch_fast", page),
                "render a line": ("POST", f"/api/chunks/{uids[-1]}/generate", {"voice_revision": page["voice_revision"]})}
    asked, reason = len(fakes.asked), "the reference clip of its voice is English, and the book's language is Russian"
    check("every render of its lines is refused before it starts: faults", refused(app, renders(narrator), 409, lambda n: reason), {})
    mixed = {name: request for name, request in renders([*others, narrator[0]]).items()}
    check("also with lines of other speakers before them: faults", refused(app, mixed, 409, lambda n: reason), {})
    check("requests to Drama 3", len(fakes.asked) - asked, 0)
    app.save_voices({"NARRATOR": {**english, "ref_language": "Russian"}})
    check("a ref_language that a request sends does not count", app.json("voice_config.json")["NARRATOR"]["ref_language"], "English")
    check("and nothing renders the voice", refused(app, renders(narrator), 409, lambda n: reason), {})
    app.save_voices({"NARRATOR": app.design("Russian")})
    app.render()
    check("with a Russian reference every line is rendered", {line["status"] for line in app.lines()}, {"done"})


# What a line is made from, by the topic files (voices-and-rendering.md: "what is not sent makes no clip stale").
def of_all(line):
    return True


def of_clones(line):
    return line["clone"]


def none(line):
    return False


# {setting: (another value, the lines whose clips it makes old)}, for a project whose settings are the defaults.
# A setting that is not here fails the case.
CHANGES = {
    "language": ("English", of_all),
    "llm.base_url": ("http://127.0.0.1:9/v1", none), "llm.api_key": ("other", none), "llm.model_name": ("other", none),
    "tts.url": ("http://127.0.0.1:9", none), "tts.device": ("cuda:0", none),
    "tts.clone_engine": ("qwen", of_clones), "tts.drama3_model": ("other", of_clones),
    "tts.drama3_url": ("http://127.0.0.1:9", none),         # another server with the same model
    "tts.voice_design_engine": ("pytorch", none), "tts.voice_design_url": ("http://127.0.0.1:9", none),
    "tts.voice_design_model": ("other", none), "tts.parallel_workers": (2, none),
    "tts.batch_seed": (7, lambda line: not line["seed"]),   # a voice's own seed goes before it
    "tts.compile_codec": (True, none), "tts.sub_batch_enabled": (False, none), "tts.sub_batch_min_size": (1, none),
    "tts.sub_batch_ratio": (2.0, none), "tts.sub_batch_max_items": (1, none),
    # Preset voices get the direction and the traits in every mode.
    "tts.clone_instruct_mode": ("line_and_traits", lambda line: line["clone"] and line["traits"]),
    "tts.max_chunk_chars": (200, none),                     # of the next lines that are made from a script
    "tts.drama3_max_input_chars": (120, lambda line: line["clone"] and line["chars"] > 120),    # cut into passes elsewhere
    "tts.max_new_tokens": (1024, none), "tts.check_clips": (False, none), "tts.check_retry_passes": (0, none),
    "tts.batch_group_by_type": (False, none),
    "tts.pause_between_speakers_ms": (900, none), "tts.pause_same_speaker_ms": (900, none), "tts.pause_scene_break_ms": (900, none),
    "generation.chunk_size": (2000, none), "generation.max_tokens": (4096, none), "generation.character_guide_section_chars": (5000, none),
    "generation.narrator_voice_description": ("Low.", none), "generation.persona_voice_takes": (1, none),
    "generation.temperature": (0.1, none), "generation.top_p": (0.1, none), "generation.top_k": (1, none), "generation.min_p": (0.1, none),
    "generation.presence_penalty": (0.5, none), "generation.banned_tokens": (["x"], none), "generation.merge_narrators": (True, none),
    "generation.review_batch_size": (5, none), "generation.review_parallel": (2, none),
    "models.text": ("online", none), "models.voice": ("knyholos", none), "models.speech": ("knyholos", none),
    "generation.persona_from_all_lines": (False, none), "generation.persona_batch_size": (5, none),
    "files.audiobook_folder": (os.path.abspath("audiobooks"), none),
    **{f"prompts.{name}": ("My own prompt {chunk}", none) for name in config_store.PromptConfig.model_fields}}
ONE_VALUE = {"tts.mode"}        # nothing else is offered


def voiced_project(app):
    """Book 1 with clones of every kind (with traits and a seed, and the supplied clip without) and a speaker with a preset
    voice. Every line has a clip that was heard; those of the preset voice, which needs a GPU, are put there."""
    app.upload(RU_BOOK)
    app.make_script()
    app.make_voices()
    voices = app.json("voice_config.json")
    of = Counter(line["speaker"] for line in app.lines())
    used = {voice.get("alias_of") for voice in voices.values()}
    preset = max((s for s, v in voices.items() if v.get("seed", -1) > 0 and s not in used | {"NARRATOR"}), key=lambda s: of[s])
    app.save_voices({preset: {"type": "custom", "voice": "Ryan", "character_style": "Low voice."}})
    lines = app.lines()
    app.wait(app.start_render([n for n, line in enumerate(lines) if line["speaker"] != preset]))
    until_heard(app)
    app.kill()
    test_api.render_without_tts(app.root, [n for n, line in enumerate(lines) if line["speaker"] == preset])
    app.start()
    until_heard(app)
    return preset


def until_heard(app):
    """Wait for the clip checks, which go on after a render."""
    until("every clip was heard", lambda: not any(line["check"]["state"] in ("pending", "checking")
                                                  for line in app.lines() if line["status"] == "done"), 60)


def attributes(app):
    """{uid: what the table asks of a line}."""
    voices, found = app.json("voice_config.json"), {}
    for line in app.lines():
        voice = voices[line["speaker"]]
        voice = voices[voice["alias_of"]] if voice.get("alias_of") else voice
        found[line["uid"]] = {"clone": voice["type"] == "clone", "traits": bool(voice.get("character_style")),
                              "seed": (voice.get("seed") or -1) >= 0, "direction": bool(line["instruct"]),
                              "chars": len(drama3_tts.compose_input(line["text"], line["instruct"]))}
    return found


def one_setting(check, fakes, work):
    """Every setting changed alone: the clips that become pending, the count that the page shows before the save, the voices
    that lose their route, the checks and the requests."""
    app = App(work / "app", fakes, check_clips=True)
    voiced_project(app)
    # The app writes the results of checks a minute later, or with the next edit; the case keeps the file.
    app.post(f"/api/chunks/{app.lines()[0]['uid']}", {"pause_after": 300})
    lines, kinds = app.lines(), attributes(app)
    check("the project: lines, and those with a clip", (len(lines), Counter(line["status"] for line in lines)), (73, Counter(done=73)))
    check("it has lines of every kind that the table tells apart",
          {(k, bool(v)) for a in kinds.values() for k, v in {**a, "chars": a["chars"] > 120}.items()},
          {(k, v) for k in ("clone", "traits", "seed", "direction", "chars") for v in (True, False)})
    settings = {f"{section}.{name}" if section else name: value for section, part in
                config_store.AppConfig().model_dump().items() for name, value in (part.items() if isinstance(part, dict) else [("", part)])}
    settings = {name.rstrip("."): value for name, value in settings.items()}
    check("settings of the app that the table does not have", settings.keys() ^ (CHANGES.keys() | ONE_VALUE), set())
    config, rendered = app.get("/api/config"), app.read("chunks.json")
    clones = {line["speaker"] for line in lines if kinds[line["uid"]]["clone"]}
    tried = [*CHANGES.items(), ("tts.clone_instruct_mode", ("reference_only", lambda line: line["clone"] and line["direction"]))]
    for setting, (value, old) in tried:
        section, _, name = setting.partition(".")
        before = config[section][name] if name else config[section]
        uids = {uid for uid, line in kinds.items() if old(line)}
        lost = clones if setting == "language" else set()
        asked, files = (len(fakes.asked), len(fakes.heard)), app.digests()
        impact = app.post("/api/config/impact", nested(setting, value))
        quiet = files == app.digests()
        app.post("/api/config", nested(setting, value))
        after, now = app.lines(), app.digests()
        changed = {rel for rel in files.keys() | now.keys() if files.get(rel) != now.get(rel)}
        found = {"another value": before != value, "impact changes nothing": quiet, "rendered": impact["rendered_lines"],
                 "stale": impact["stale_lines"], "lost routes": set(impact["loses_route"]),
                 "pending": {line["uid"] for line in after if line["status"] == "pending"} ^ uids,
                 "no route": {s for s, route in app.get("/api/routes").items() if "error" in route},
                 "other checks": [line["uid"] for line, was in zip(after, lines) if line["check"] != was["check"]],
                 "other files": changed - {"config.json", "chunks.json"}}
        app.post("/api/config", nested(setting, before))
        # The page says before the save that these clips are to be rendered again, so they stay pending.
        found["set back"] = {line["uid"] for line in app.lines() if line["status"] == "pending"} ^ uids
        until_heard(app)
        app.write("chunks.json", rendered)
        found["requests and hearings"] = (len(fakes.asked) - asked[0], len(fakes.heard) - asked[1])
        expected = {"another value": True, "impact changes nothing": True, "rendered": len(lines), "stale": len(uids), "lost routes": lost,
                    "pending": set(), "no route": lost, "other checks": [], "other files": set(), "set back": set(),
                    "requests and hearings": (0, 0)}
        wrong = {key: found[key] for key in expected if found[key] != expected[key]}
        check(f"{setting} = {str(value)[:40]}: {len(uids)} clips old: faults", wrong, {})


def made_again(check, fakes, work):
    """After a change a render makes the old clips again, no others, with the new settings, and only they are heard."""
    app = App(work / "app", fakes, check_clips=True)
    preset = voiced_project(app)
    kinds = attributes(app)
    check("the heading of the book is spoken as its chapter number",
          [(line["text"], line["spoken"]) for line in app.lines() if line.get("spoken")], [("I", "Глава первая")])

    def said():
        """{uid: what an engine gets and the clip check hears of the line}"""
        return {line["uid"]: line.get("spoken") or line["text"] for line in app.lines()}

    def render(what, uids, language="Russian", **sent):
        """The rest is recorded: Drama 3 gets exactly these lines, and the clip check hears them in this language."""
        asked, heard = len(fakes.asked), len(fakes.heard)
        page, texts = app.lists(), said()
        page["uids"] = [line["uid"] for line in app.lines() if line["status"] == "pending"]
        job = app.wait(app.post("/api/generate_batch", page)["job_id"])
        until_heard(app)
        bodies = [a for a in fakes.asked[asked:] if a["server"] == "drama3" and a["text"] != PROBE]
        needs = [uid for uid in uids if len(re.findall(r"\w+", texts[uid])) > 0]
        check(f"{what}: rendered, with these fields, and exactly these clips heard, in this language",
              (job["state"], Counter(a["text"] for a in bodies) == Counter(texts[uid] for uid in uids),
               {key: {a["body"][key] for a in bodies} for key in sent},
               Counter(h["text"] for h in fakes.heard[heard:]) == Counter(texts[uid] for uid in needs),
               {h["language"] for h in fakes.heard[heard:]}, Counter(line["status"] for line in app.lines())),
              ("succeeded", True, {key: {value} for key, value in sent.items()}, True,
               {config_store.LANGUAGE_CODES[language]}, Counter(done=len(texts))))

    clones = [uid for uid, line in kinds.items() if line["clone"]]
    app.post("/api/config", {"tts": {"drama3_model": "other"}})
    render("another model of Drama 3", clones, model="other")
    check("  the clips of the preset voice are the same files", all(line["audio_path"].startswith("voicelines/_test_")
                                                                  for line in app.lines() if line["speaker"] == preset), True)

    heard = len(fakes.heard)
    app.post("/api/config", {"tts": {"check_clips": False, "clone_instruct_mode": "reference_only"}})
    directed = [uid for uid, line in kinds.items() if line["clone"] and line["direction"]]
    app.render([n for n, line in enumerate(app.lines()) if line["status"] == "pending"])
    check("the checks off: clips that were not heard, and hearings",
          ({line["uid"] for line in app.lines() if line["check"]["state"] == "unverified"} == set(directed), len(fakes.heard) - heard),
          (True, 0))
    texts = said()
    app.post("/api/config", {"tts": {"check_clips": True}})
    until_heard(app)
    check("turned on again: exactly they are heard", {h["text"] for h in fakes.heard[heard:]}, {texts[uid] for uid in directed})

    app.post("/api/config", {"language": "English"})
    asked = len(fakes.asked)
    page = app.lists()
    app.get("/api/text_check")      # it is made anew for the language when it is asked for, by the page or by a render
    speakers = {v["name"] for v in app.get("/api/voices")} - {preset}
    check("the language English: no clip counts, and a render is refused for every clone voice",
          ({line["status"] for line in app.lines()}, refused(app, {"render": ("POST", "/api/generate_batch", page)}, 409,
                                                             lambda n: "the book's language is English"), len(fakes.asked) - asked),
          ({"pending"}, {}, 0))
    app.save_voices({speaker: app.design(f"English {n}") for n, speaker in enumerate(sorted(speakers | {preset}))})
    render("with English references", list(kinds), "English")

    app.post("/api/config", {"tts": {"clone_engine": "qwen"}})
    asked, page = len(fakes.asked), app.lists()
    routes = {(route["engine"], route["provider"]) for route in app.get("/api/routes").values()}
    reply = app.send("POST", "/api/generate_batch", page)
    job = app.wait(reply.json()["job_id"]) if reply.status_code == 200 else None
    check("the engine Qwen on a PC without a GPU: its routes, whether a line was rendered, requests to Drama 3",
          (routes, job and job["state"] == "succeeded", {line["status"] for line in app.lines()} & {"done"}, len(fakes.asked) - asked),
          ({("qwen_base", "local")}, job and False, set(), 0))
    print(f"         (it says: {(reply.text if job is None else job['error'])[:200]})")


# {what changes between two runs of persona generation: (settings, whether the LLM is asked for each persona again,
# whether each voice is designed again)}
PERSONA_CHANGES = {
    "nothing": ({}, False, False),
    "the temperature": ({"generation": {"temperature": 0.1}}, False, False),
    "the model of the renders": ({"tts": {"drama3_model": "other"}}, False, False),
    "the model of voice design": ({"tts": {"voice_design_model": "other"}}, False, True),
    "the takes of a voice": ({"generation": {"persona_voice_takes": 5}}, False, True),
    "the engine, which takes longer references": ({"tts": {"clone_engine": "qwen"}}, False, True),
    "the LLM, which writes the same description": ({"llm": {"model_name": "other"}}, True, False),
    "a prompt, with the same reply": ({"prompts": {"persona_system_prompt": "Describe the voice. Reply with JSON."}}, True, False),
    "the language": ({"language": "English"}, True, True)}


def personas(check, fakes, work):
    """Persona generation again after one change: which personas and references it makes anew."""
    app = App(work / "app", fakes)
    app.upload(RU_BOOK)
    app.make_script()

    def run():
        asked, before = len(fakes.asked), {name: v.get("ref_audio") for name, v in app.json("voice_config.json").items()} if (
            os.path.isfile(app.path("voice_config.json"))) else {}
        app.work("/api/generate_personas", {})
        voices = app.json("voice_config.json")
        made = Counter(a["server"] for a in fakes.asked[asked:])
        return made["llm"], made["design"], sum(v.get("ref_audio") != before.get(name) for name, v in voices.items()), voices
    llm, designed, new, voices = run()
    check("the first run: a persona and a voice for each of the speakers", (llm, designed, new, len(voices)), (8, 8, 8, 8))
    for what, (settings, asks, designs) in PERSONA_CHANGES.items():
        app.post("/api/config", settings)
        llm, designed, new, voices = run()
        check(f"{what}: requests to the LLM, to voice design, new clips", (llm, designed, new), (8 * asks, 8 * designs, 8 * designs))
    check("the references are of the last language, and every voice has a route",
          ({v["ref_language"] for v in voices.values()}, [s for s, r in app.get("/api/routes").items() if "error" in r]), ({"English"}, []))


def servers(check, fakes, work):
    """The language, the engine and the address that the app names, for both languages and engines, and model servers that are
    down, refuse and come back: an error that names the server, no other engine in its place."""
    app = App(work / "app", fakes)
    app.upload(EN_BOOK)
    app.post("/api/config", {"language": "English"})
    app.make_script()
    app.make_voices()
    offered = app.get("/api/capabilities")
    for language in offered["languages"]:
        for engine in offered["clone_engines"]:
            app.post("/api/config", {"language": language, "tts": {"clone_engine": engine}})
            app.save_voices({name: app.design(f"{language} {engine} {n}") for n, name in enumerate(
                v["name"] for v in app.get("/api/voices"))})
            settings, stages = app.get("/api/config"), app.get("/api/runtime")["stages"]
            routes = {(r["engine"], r["language"], r["provider"]) for r in app.get("/api/routes").values()}
            where = {"drama3": ("drama3", language, f"audiocpp:{fakes.url}/drama3"), "qwen": ("qwen_base", language, "local")}
            check(f"{language}, {engine}: the settings, the routes, and the prompts name them",
                  (settings["language"], settings["tts"]["clone_engine"], routes,
                   settings["prompts"] == {k: v for k, v in app.get(f"/api/default_prompts?language={language}").items() if k != "generation"}),
                  (language, engine, {where[engine]}, True))
            check("  without a GPU no local stage has a device, and it says why", (stages["tts"]["device"], bool(stages["tts"]["detail"])),
                  (None, True))

    app.post("/api/config", {"language": "English", "tts": {"clone_engine": "drama3"}})
    app.save_voices({name: app.design(f"last {n}") for n, name in enumerate(v["name"] for v in app.get("/api/voices"))})
    page = app.lists()

    def render(positions, names=("Drama 3",)):
        """(how the render ended, whether what it says names the server by each of `names`)"""
        reply = app.send("POST", "/api/generate_batch", {**page, "uids": [page["uids"][n] for n in positions]})
        if reply.status_code != 200:
            return reply.status_code, all(name in reply.text for name in names)
        job = app.wait(reply.json()["job_id"])
        said = "".join([job["error"] or "", *job["logs"]])
        return job["state"], all(name in said for name in names)
    app.post("/api/config", {"tts": {"drama3_url": "http://127.0.0.1:9"}})
    # Found before the render begins, so it is said of the model and its address.
    check("Drama 3 is not started: the render, and the lines",
          (render(range(3), ("the speech model", "http://127.0.0.1:9")), {line["status"] for line in app.lines()} & {"done"}),
          (("failed", True), set()))
    app.post("/api/config", {"tts": {"drama3_url": f"{fakes.url}/drama3"}})
    fakes.status["drama3"] = 500
    check("Drama 3 refuses", (render(range(3)), {line["status"] for line in app.lines()} & {"done"}), (("failed", True), set()))
    fakes.status.clear()
    check("Drama 3 is there: the same lines", (render(range(3))[0], [line["status"] for line in app.lines()[:4]]),
          ("succeeded", ["done", "done", "done", "pending"]))
    probes = sum(a["text"] == PROBE for a in fakes.asked)
    fakes.status["drama3"] = 503
    render([3])
    fakes.status.clear()
    check("after a restart of the server: the render, and that the reference is sent to it again before the line",
          (render([3])[0], sum(a["text"] == PROBE for a in fakes.asked) > probes), ("succeeded", True))

    lines, voices = app.read("chunks.json"), app.read("voice_config.json")
    fakes.status.update(design=500, llm=500)
    reply = app.send("POST", "/api/voice_design/preview", {"description": "x", "sample_text": "x"})
    check("voice design refuses: a preview", (reply.status_code >= 500, bool(reply.json().get("detail"))), (True, True))
    job = app.wait(app.post("/api/generate_personas", {"speakers": ["JIM"]})["job_id"])
    check("the LLM refuses: a new voice for one speaker, the lines and the voices", (job["state"], app.read("chunks.json") == lines,
                                                                                    app.read("voice_config.json") == voices), ("failed", True, True))
    fakes.status.clear()
    before = app.lines()
    app.restart()
    check("the app itself started again: the lines", app.lines() == before, True)


CASES = {case.__name__: case for case in (refused_values, refused_files, foreign_reference, one_setting, made_again, personas, servers)}

def real(argv):
    """The real part, steps/g2_real.py, with the servers of the notebook in WORK, which are stopped after it."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", type=Path, metavar="WORK", required=True, help="made by notebook_run.py prepare")
    parser.add_argument("--kernel", required=True, help="the Python of the notebook's kernel")
    args = parser.parse_args(argv)
    code = notebook(args.kernel, args.real, HERE / "steps" / "g2_real.py")
    return subprocess.run([args.kernel, "-B", HERE / "notebook_run.py", "stop", args.real]).returncode or code


if __name__ == "__main__":
    sys.exit(real(sys.argv[1:]) if "--real" in sys.argv[1:] else run_cases(CASES))
