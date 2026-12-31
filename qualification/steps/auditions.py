"""Step file of notebook_run.py: an audition of every preset voice in the language of the choice, whose book is one sentence.
For each voice it runs run_choice (choice.py) with that preset, as a person who tries one after the other: the run replaces the
voice that it gave before, renders and checks the line and makes the MP3. The clips go to WORK/auditions/<language>/<voice>.wav.
Fails when a voice is not made or the line is not rendered by it. Each language needs a WORK of its own."""
import shutil

kept = ROOT.parent / "auditions" / LANGUAGE
kept.mkdir(parents=True, exist_ok=True)
for name in stage_plan.PRESET_VOICES:
    print(f"\n==== {LANGUAGE}: {name}")
    CHOICE["preset_voice"] = name
    if not run_choice(CHOICE):
        break
    lines, voices = runner().get("/api/chunks"), runner().get("/api/voices")
    engines = [route.get("engine") for route in runner().get("/api/routes").values()]
    if len(lines) != 1 or engines != ["qwen_custom"] or [voice["config"].get("voice") for voice in voices] != [name]:
        raise RuntimeError(f"{name}: {len(lines)} lines, engines {engines}, voices {voices}")
    shutil.copyfile(ROOT / lines[0]["audio_path"], kept / f"{name}.wav")
    print(f"{name}: check {lines[0]['check']['state']}, heard: {lines[0]['check']['heard']}")
