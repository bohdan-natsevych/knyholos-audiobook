"""Step file of notebook_run.py for a narrator with a typed name, which the choice cannot express: uploads BOOK and
makes the script with one narrator called NARRATOR_NAME (both from the choice file), through the app's API as 2. Script does.
run_choice goes on with these lines and gives this narrator the choice's voice."""
start_app()
save_choice(CHOICE)
book = stage_runner.http_upload(f"{APP_URL}/api/upload", CHOICE["book"])
started = http_json(f"{APP_URL}/api/generate_script", {"source_id": book["source_id"], "only_failed": False,
                                                       "single_speaker": True, "speaker_name": NARRATOR_NAME}, timeout=60)
job = runner().follow(started["job_id"])
if job is None or job["state"] != "succeeded":
    raise RuntimeError(f"The script of the narrator {NARRATOR_NAME} was not made: {job and job_end(job)}")
