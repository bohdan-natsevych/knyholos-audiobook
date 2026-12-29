"""Step file of notebook_run.py: makes the supplied references of qualification/voices with the voice design server and hears
each with Whisper as the app does (CPU). A voice that is not 20-30 s long or that the app would refuse fails the step.
It writes into qualification/voices beside this file, in the checkout that it is started from and not in the run's WORK, and
replaces the committed references there."""
import hashlib
import json
import shutil
from pathlib import Path

VOICES = {
    "ru": ("Russian", "A man of about fifty with a low, clear voice, a calm storyteller who reads slowly and evenly.",
           "Утром над рекой долго стоял туман. Рыбаки вытащили лодки на берег и развели небольшой костёр, чтобы согреться. "
           "Старший из них рассказывал, как в прошлом году вода поднялась до самых крайних домов и как всей деревней носили "
           "мешки с песком. Слушали его молча, пока не выглянуло солнце."),
    "en": ("English", "A woman of about thirty with a warm, clear voice who speaks calmly at an unhurried pace.",
           "The market opened early that morning, and by seven o'clock the square was already full of people. A baker set out "
           "warm loaves on a wooden table, while two children argued about which basket of apples looked better. Nobody seemed "
           "to be in a hurry. Later the clouds came over the hills, and the sellers began to cover their goods."),
}
HEAR = """import json, sys
sys.path.append(".")
import config_store, ref_check
path, language, text = sys.argv[1:]
heard = ref_check.transcribe(path, config_store.LANGUAGE_CODES[language])
print(json.dumps({"heard": heard, "match": ref_check.text_match(text, heard, language)}))
"""

folder = Path(__file__).resolve().parents[1] / "voices"
folder.mkdir(exist_ok=True)
start_app()
save_settings()
start_designer()
for name, (language, description, text) in VOICES.items():
    preview = http_json(f"{APP_URL}/api/voice_design/preview",
                        {"description": description, "sample_text": text, "language": language}, timeout=1800)
    if preview.get("warning"):
        raise RuntimeError(preview["warning"])
    target = folder / f"{name}.wav"
    shutil.copyfile(ROOT / "designed_voices" / "previews" / preview["audio_url"].rsplit("/", 1)[-1], target)
    (folder / f"{name}.json").write_text(json.dumps(
        {"language": language, "transcript": text, "description": description,
         "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8", newline="\n")
    heard = subprocess.run([str(VENV_PY), "-B", "-c", HEAR, str(target), language, text], cwd=APP_DIR,
                           env={**os.environ, "HF_HOME": str(HF_HOME), "PYTHONUTF8": "1"}, capture_output=True,
                           text=True, encoding="utf-8")
    if heard.returncode:
        raise RuntimeError(heard.stderr)
    result = json.loads(heard.stdout.strip().splitlines()[-1])
    print(f"{target.name}: {preview['duration']} s, text match {result['match']:.3f}\n  heard: {result['heard']}")
    if not 20 <= preview["duration"] <= 30:
        raise RuntimeError(f"{target.name} is {preview['duration']} s long: a reference has 20-30 s. Run the step again.")
