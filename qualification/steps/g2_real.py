"""Step file of notebook_run.py, the real part of G2 (g2_settings.py --real runs it): one Russian line by Drama 3 and one
English line by Qwen3-TTS Base, both with the supplied references, each after a cold start of its model and after a reload.
Capabilities, settings, routes, /api/runtime, the check of the clip and the logs must name the same language, engine and
device, and TinyASR must hear the words of the line. A stopped Drama 3 must fail the render by name. Needs Step 1 and Step 3.
The results go to WORK/g2_real.json; it fails when a check failed."""
import hashlib
import re

BOOKS = Path(__file__).resolve().parents[1]
checks, clips = [], []


def check(what, found, expected=True):
    checks.append({"what": what, "found": found, "expected": expected, "ok": found == expected})
    print(f"  {'ok ' if found == expected else 'BAD'} {what}: {found!r}" + ("" if found == expected else f", expected {expected!r}"))


def words(text):
    return re.findall(r"\w+", text.lower().replace("ё", "е"))


def log_of(path, start=0):
    return path.read_text(encoding="utf-8", errors="replace")[start:]


def make_line(language):
    """A project of one line, the book of the auditions, whose narrator has the supplied reference of this language."""
    code = {"Russian": "ru", "English": "en"}[language]
    book = stage_runner.http_upload(f"{APP_URL}/api/upload", BOOKS / "books" / f"audition_{code}.txt")
    job = runner().follow(runner().post("/api/generate_script", {
        "source_id": book["source_id"], "only_failed": False, "single_speaker": True, "speaker_name": "NARRATOR"})["job_id"])
    if job["state"] != "succeeded" or len(runner().get("/api/chunks")) != 1:
        raise RuntimeError(f"The line was not made: {job['state']} {job['error']}")
    clip = stage_runner.http_upload(f"{APP_URL}/api/clone_voices/upload", BOOKS / "voices" / f"{code}.wav")["filename"]
    text = json.loads((BOOKS / "voices" / f"{code}.json").read_text(encoding="utf-8"))["transcript"]
    runner().post("/api/save_voice_config", {
        "revision": runner()._revision("/api/voices", "X-Voices-Revision"),
        "voices": {"NARRATOR": {"type": "clone", "ref_audio": f"clone_voices/{clip}", "ref_text": text}}})


def render():
    """The job of a new take of the line."""
    line = runner().get("/api/chunks")[0]
    return runner().follow(runner().post(f"/api/chunks/{line['uid']}/generate", {
        "voice_revision": runner()._revision("/api/voices", "X-Voices-Revision")})["job_id"])


def check_line(what, language, engine, policy):
    """The line is rendered, and what the app says of it."""
    before, app_log = runner().get("/api/chunks")[0].get("clip_version"), len(log_of(APP_LOG))
    began, job = time.time(), render()
    seconds, line = round(time.time() - began), runner().get("/api/chunks")[0]
    check(f"{what}: the render, and a new clip", (job["state"], line["status"], line.get("clip_version") != before),
          ("succeeded", "done", True))
    verdict = line["check"]
    check(f"{what}: its check", [verdict.get(key) for key in ("state", "language", "policy")], ["passed", language, policy])
    said, heard = words(line["text"]), words(verdict.get("heard") or "")
    missing = [word for word in said if word not in heard]
    check(f"{what}: TinyASR heard the words of the line, but for one at most ({missing})", len(missing) <= 1)
    if line.get("audio_path"):
        clip = (ROOT / line["audio_path"]).read_bytes()
        kept = ROOT.parent / "g2_real" / f"{len(clips)}_{language}_{engine}.wav"
        kept.parent.mkdir(exist_ok=True)
        kept.write_bytes(clip)
        clips.append({"what": what, "file": kept.name, "sha256": hashlib.sha256(clip).hexdigest(), "seconds": seconds,
                      "text": line["text"], "heard": verdict.get("heard")})
    return log_of(APP_LOG, app_log)


def check_names(language, engine, route_engine, model_id, provider):
    """Every place that names the language, the engine and the model."""
    offered, settings = runner().get("/api/capabilities"), runner().get("/api/config")
    route = runner().get("/api/routes")["NARRATOR"]
    check(f"{language}, {engine}: offered, set, and the route",
          (language in offered["languages"], engine in offered["clone_engines"], settings["language"], settings["tts"]["clone_engine"],
           route["language"], route["engine"], route["model_id"], route["provider"]),
          (True, True, language, engine, language, route_engine, model_id, provider))


start_app()
print("\n==== Russian, Drama 3")
stop_tts()
save_settings({**CHOICE, "language": "Russian", "clone_engine": "drama3"})
make_line("Russian")
check_names("Russian", "drama3", "drama3", "drama-3", f"audiocpp:{DRAMA3_URL}")
job = render()
check("Drama 3 is stopped: the render, and whether it names the server", (job["state"], "Drama 3" in str(job["error"]) + "".join(job["logs"])),
      ("failed", True))
for what in ("a cold start of Drama 3", "Drama 3 started again"):
    start_tts()
    log = check_line(what, "Russian", "drama3", "whole_line")
    check(f"{what}: the log of the app names the engine", ("TTS [Drama 3] 'NARRATOR'" in log, "Loading Qwen" in log), (True, False))
    stage = runner().get("/api/runtime")["stages"]["drama3"]
    check(f"{what}: /api/runtime has the server's process and card", (stage["process"]["pid"] == server_process.listeners().get(DRAMA3_PORT),
                                                                    (stage["device"] or {}).get("kind")), (True, "cuda"))
    check(f"{what}: the log of the server names the card", "CUDA devices" in log_of(TTS_LOG)[:5000])
    print(f"  {stage}")
    stop_tts()

print("\n==== English, Qwen3-TTS Base")
save_settings({**CHOICE, "language": "English", "clone_engine": "qwen"})
make_line("English")
check_names("English", "qwen", "qwen_base", "Qwen/Qwen3-TTS-12Hz-1.7B-Base", "local")
for what in ("a cold start of Qwen Base", "Qwen Base loaded again"):
    log = check_line(what, "English", "qwen", "ending")
    loaded = re.search(r"Loading \S*Qwen3-TTS\S*-Base[^\n]* on (\S+) \(", log)
    check(f"{what}: the log of the app names the model and the card, and no Drama 3", (loaded and loaded[1], "Drama 3" in log), ("cuda:0", False))
    stage = runner().get("/api/runtime")["stages"]["tts"]
    check(f"{what}: /api/runtime has the app's process, the card and a precision",
          (stage["process"]["pid"] == server_process.listeners().get(APP_PORT), (stage["device"] or {}).get("kind"),
           bool(stage["precision"])), (True, "cuda", True))
    print(f"  {stage}")
    runner().post("/api/unload", {})
    check(f"{what}: unloaded, no precision", runner().get("/api/runtime")["stages"]["tts"]["precision"], None)

bad = [entry["what"] for entry in checks if not entry["ok"]]
(ROOT.parent / "g2_real.json").write_text(json.dumps({"checks": checks, "clips": clips}, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"\n{len(checks) - len(bad)} of {len(checks)} checks ok; the clips are in {ROOT.parent / 'g2_real'}")
if bad:
    raise RuntimeError(f"failed: {'; '.join(bad)}")
