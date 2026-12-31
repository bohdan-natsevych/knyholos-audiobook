"""Step file of notebook_run.py: the choice of a run, and the run itself. The values of the choice file replace those here.
"py:run_choice(CHOICE)" makes the whole audiobook with app/stage_runner.py. Needs Step 1."""
BOOK = ""                       # a path relative to WORK/alexandria; "" = the book that Alexandria has
LANGUAGE = "Russian"
NARRATION = "multi"
VOICE_SOURCE = "personas"
CLONE_ENGINE = "drama3"
REVIEW = "contextual"
RESUME = True                   # False: start over with a new script

PRESET_VOICE = "Ryan"
CLIP = ""                       # manual_clone: a recording of 20-30 s
TRANSCRIPT = ""                 # manual_clone: what is said in it, word for word
DESCRIPTION = ""                # designed_once: the voice, in English
SAMPLE = ""                     # designed_once: 260-340 characters in the language of the book
SAVED_VOICE = "ask"             # single, a voice that was chosen in 3. Voices: "ask" (stop), "keep" or "replace"

CHOICE = {"book": BOOK, "language": LANGUAGE, "narration": NARRATION, "voice_source": VOICE_SOURCE,
          "clone_engine": CLONE_ENGINE, "review": REVIEW, "resume": RESUME, "preset_voice": PRESET_VOICE,
          "clip": CLIP, "transcript": TRANSCRIPT, "description": DESCRIPTION, "sample": SAMPLE,
          "saved_voice": SAVED_VOICE}


def save_choice(choice):
    """Save the settings of the notebook, and the language and clone engine of the choice, in the running Alexandria.
    While a task runs nothing is changed."""
    save_settings()
    wanted = {"language": choice["language"], "tts": {"clone_engine": choice["clone_engine"]}}
    if not stage_plan.settings_changes(app_config(), wanted):
        return
    for task in ("script", "review", "persona", "audio", "line", "clip_check", "m4b_export", "audacity_export"):
        if http_json(f"{APP_URL}/api/status/{task}")["running"]:
            raise RuntimeError(f"Nothing was saved: a task runs in Alexandria ({task}).")
    http_json(f"{APP_URL}/api/config", wanted, timeout=60)


def run_choice(choice):
    """Everything from the book to the final MP3. True when it is made."""
    if stage_plan.choice_problems(choice):      # run names them
        return runner().run(choice)
    ensure_app()
    save_choice(choice)
    return runner().run(choice, stage_plan.required_settings(choice, SERVER_SETTINGS))
