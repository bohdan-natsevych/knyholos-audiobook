"""The voices that the app itself makes from the descriptions (voice_descriptions.json): a first voice for a speaker
without one that can be used, else a new version beside the voice, which the user can use or drop.

A version is the settings of a clone voice without "type" and "seed", plus "id" and "made_at", in "version" of the
voice's settings.
"""
import datetime
import os
import uuid

import generate_personas
import jobs
import voice_assets
import voice_descriptions
from utils import ProjectFileError, atomic_json_write, file_lock, read_voices

VOICES = "voice_config.json"


def _designed(root, paths):
    """Those of `paths` among the designed voices. Never a clip in clone_voices/: that is the user's own recording."""
    return [p for p in paths if voice_assets.clip_key(root, p).startswith(f"{voice_assets.DESIGNED}/")]


def make(root, config, engine, speakers, job) -> dict:
    """Make a voice for each of these speakers, who all have a description (voice_descriptions.text_of), and save it at
    once. Returns {"made": [speaker with a first voice], "versions": [speaker with a version], "failed": {speaker:
    why}}; JobFailed with these when a speaker failed, JobCancelled when `job` was cancelled."""
    path = os.path.join(root, VOICES)
    descriptions = voice_descriptions.read(root)
    at_start = read_voices(path)
    first = {s for s in speakers if voice_assets.voice_problems(s, at_start, config)}
    result = {"made": [], "versions": [], "failed": {}}
    job.report("voices", 0, len(speakers))
    for number, speaker in enumerate(speakers, 1):
        if job.cancel.is_set():
            raise jobs.JobCancelled(result)
        try:
            text = voice_descriptions.text_of(speaker, descriptions, at_start)
            voice = generate_personas.design_clip(root, engine, speaker, {"voice_traits": "", **text}, config, job.log)
            # CLAUDE CODE: A voice that the user chose or changed while this run worked stays.
            try:
                made = _save(root, speaker, voice, at_start.get(speaker), speaker in first, job)
            except Exception:
                for clip in voice_assets.voice_files(voice):    # those of a voice that was saved stay
                    voice_assets.delete_if_unused(root, clip)
                raise
            result[made].append(speaker)
        except jobs.JobCancelled:
            raise jobs.JobCancelled(result)
        except Exception as e:
            result["failed"][speaker] = str(e)
            job.log(f"No voice for {speaker}: {e}")
        job.report("voices", number, len(speakers))
    if result["failed"]:
        why = "; ".join(f"{speaker}: {reason}" for speaker, reason in result["failed"].items())
        raise jobs.JobFailed(f"{len(result['failed'])} of {len(speakers)} voices could not be made: {why}", result)
    return result


def _save(root, speaker, voice, at_start, first, job) -> str:
    """Put a new voice (generate_personas.design_clip) into the voices as they are now: as the voice when the speaker
    needs a first one and its settings are still those `at_start`, else as the version beside it. Returns "made" or
    "versions"."""
    path = os.path.join(root, VOICES)
    with file_lock(path, timeout=10):
        voices = read_voices(path)
        current = voices.get(speaker)
        entry = dict(current or {})
        if first and current == at_start:
            released = _designed(root, voice_assets.voice_files({**entry, "version": None}))
            entry.pop("ref_check", None)
            entry.update(voice)
            made = "made"
        else:
            released = _designed(root, voice_assets.voice_files(entry.get("version")))
            entry["version"] = {**{k: v for k, v in voice.items() if k not in ("type", "seed")}, "id": uuid.uuid4().hex,
                                "made_at": datetime.datetime.now().isoformat(timespec="seconds")}
            made = "versions"
        voices[speaker] = entry
        atomic_json_write(voices, path)
    if made == "made":
        released += library_entry(root, speaker, voice, job.log)
    else:
        job.log(f"A new version of the voice of {speaker} waits beside it.")
    for old in released:
        voice_assets.delete_if_unused(root, old)
    return made


def library_entry(root, speaker, voice, log) -> list:
    """The entry of the library of designed voices for the clip that `speaker` has now. Returns the clips of the entries
    that it replaces (generate_personas._put_in_library). Call it when the voice is saved."""
    try:
        return generate_personas._put_in_library(
            root, speaker, voice["ref_audio"], name=speaker, description=voice.get("description") or "",
            sample_text=voice.get("ref_text") or "", language=voice.get("ref_language"))
    except (ProjectFileError, OSError) as e:
        log(f"Warning: the voice of {speaker} is not in the library of designed voices: {e}")
        return []


def _version(voices, speaker, version_id) -> tuple[dict, dict]:
    """(a copy of the settings of `speaker`, its version); ValueError when it has no version `version_id`."""
    entry = dict(voices.get(speaker) or {})
    version = entry.get("version")
    if not isinstance(version, dict) or version.get("id") != version_id:
        raise ValueError(f"{speaker} has no such version (any more)")
    return entry, version


def use_version(root, voices, speaker, version_id) -> list:
    """The version becomes the voice of `speaker`, in `voices`, also when it has an alias by now. Returns the files that the voice had and may go: call
    voice_assets.delete_if_unused and library_entry after the voices are saved. ValueError without that version."""
    entry, version = _version(voices, speaker, version_id)
    del entry["version"]
    released = _designed(root, voice_assets.voice_files(entry))
    entry.pop("ref_check", None)
    entry.update({k: v for k, v in version.items() if k not in ("id", "made_at")})
    entry["type"] = "clone"
    entry.pop("alias_of", None)
    voices[speaker] = entry
    return released


def drop_version(voices, speaker, version_id) -> list:
    """Take the version of `speaker` out of `voices`. Returns its files, which may go after the voices are saved.
    ValueError without that version."""
    entry, version = _version(voices, speaker, version_id)
    del entry["version"]
    voices[speaker] = entry
    return voice_assets.voice_files(version)
