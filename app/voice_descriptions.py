"""voice_descriptions.json: how each speaker's voice should sound and what the sample of it says, as
{speaker: {"description", "ref_text", "voice_traits", "edited", "by_model"}}. "by_model" has the "description" and
"ref_text" that the model wrote, null for texts that only the user wrote; "edited" says that the texts are not those."""
import contextlib
import os

import utils

FILE = "voice_descriptions.json"


def usable(path: str, descriptions: dict) -> dict:
    """`descriptions`, the object that the file at `path` holds. Raises ProjectFileError when an entry cannot be used."""
    for speaker, entry in descriptions.items():
        if not (isinstance(entry, dict) and isinstance(entry.get("by_model"), (dict, type(None)))
                and all(isinstance(entry.get(name), str) for name in ("description", "ref_text", "voice_traits"))):
            raise utils.ProjectFileError(path, f"the description of {speaker} cannot be used")
    return descriptions


def read(root: str) -> dict:
    """The descriptions of the project at `root`, {} without the file. Raises ProjectFileError when it cannot be used."""
    path = os.path.join(root, FILE)
    try:
        descriptions = utils.read_json(path)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise utils.ProjectFileError(path, str(e)) from e
    if not isinstance(descriptions, dict):
        raise utils.ProjectFileError(path, "not an object")
    return usable(path, descriptions)


@contextlib.contextmanager
def changed(root: str, timeout: float = 10):
    """The dict of read(), to change in place; it is saved at the end, unless that raises. One holder at a time, of all
    threads and processes. Raises TimeoutError and what read() raises."""
    path = os.path.join(root, FILE)
    with utils.file_lock(path, timeout):
        descriptions = read(root)
        yield descriptions
        utils.atomic_json_write(descriptions, path)


def by_model(persona: dict) -> dict:
    """The entry of a persona {"description", "voice_traits", "ref_text"} that the model wrote."""
    texts = {"description": persona["description"], "ref_text": persona["ref_text"]}
    return {**texts, "voice_traits": persona.get("voice_traits", ""), "edited": False, "by_model": texts}


def edited(entry: dict | None, description: str, ref_text: str) -> dict:
    """The entry with these texts of the user; the traits and what the model wrote stay."""
    entry = entry or {"voice_traits": "", "by_model": None}
    texts = {"description": description, "ref_text": ref_text}
    return {**texts, "voice_traits": entry["voice_traits"], "edited": texts != entry["by_model"],
            "by_model": entry["by_model"]}


def text_of(speaker: str, descriptions: dict, voices: dict) -> dict | None:
    """The speaker's entry; without one, what the speaker's voice was made from; None when neither is there."""
    if speaker in descriptions:
        return descriptions[speaker]
    voice = voices.get(speaker) or {}
    if not (voice.get("description") and voice.get("ref_text")):
        return None
    return {"description": voice["description"], "ref_text": voice["ref_text"],
            "voice_traits": voice.get("character_style") or "", "edited": False, "by_model": None}
