"""Step file of notebook_run.py for a supplied voice for one speaker, which the choice cell cannot express: gives
SUPPLIED_SPEAKER the clip SUPPLIED_VOICE (both from the choice file; its transcript is in the .json beside it) through the
app's API as 3. Voices does. After the voices are designed and before the render."""
import json
from pathlib import Path

voices = [voice["name"] for voice in runner().get("/api/voices")]
if SUPPLIED_SPEAKER not in voices:
    raise RuntimeError(f"There is no speaker {SUPPLIED_SPEAKER!r}. Set SUPPLIED_SPEAKER to one of: {', '.join(voices)} "
                       "(a py: step before this one).")
transcript = json.loads(Path(SUPPLIED_VOICE).with_suffix(".json").read_text(encoding="utf-8"))["transcript"]
clip = stage_runner.http_upload(f"{APP_URL}/api/clone_voices/upload", SUPPLIED_VOICE)["filename"]
voice = {**dict.fromkeys(stage_runner._VOICE_FIELDS), "type": "clone", "ref_audio": f"clone_voices/{clip}",
         "ref_text": transcript}
runner().post("/api/save_voice_config", {"revision": runner()._revision("/api/voices", "X-Voices-Revision"),
                                         "voices": {SUPPLIED_SPEAKER: voice}})
route = runner().get("/api/routes")[SUPPLIED_SPEAKER]
if "error" in route:
    raise RuntimeError(f"{SUPPLIED_SPEAKER}: {route['error']}")
print(f"{SUPPLIED_SPEAKER} has the supplied voice {clip}, rendered by {route['engine']}.")
