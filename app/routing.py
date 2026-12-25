"""Which engine renders a voice, and the rules that come with it.

resolve() is the only place that decides it. Every render (one line, a batch, a retry in halves),
the length of the lines, the render signature, the clip check, the API and the TTS engine ask it.
This module loads no engine and no torch.
"""
import os
from dataclasses import dataclass
from typing import Literal

import config_store
from paths import data_path

QWEN_BASE_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
QWEN_CUSTOM_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
QWEN_DESIGN_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
# CLAUDE CODE: Fish Audio recommends 10-30 s of reference audio.
DRAMA3_MAX_REF_SECONDS = 30.0
NO_SPEAKER = "(no speaker)"


@dataclass(frozen=True)
class Route:
    engine: Literal["drama3", "qwen_base", "qwen_custom", "qwen_design"]
    provider: str                               # "audiocpp:<url>", or "local": in this process
    language: str
    max_input_chars: int | None                 # one generation pass of the engine; None: no limit of its own
    check: Literal["whole_line", "ending"]      # what the clip check hears (clip_check.py)
    model_id: str
    max_ref_seconds: float | None = None        # the longest reference clip of a clone voice; None: no limit
    sends_direction: bool = True                # whether the engine gets the line's instruct
    sends_traits: bool = True                   # whether it gets the voice's character_style
    default_direction: str = ""                 # what a line without an instruct is sent with
    one_seed_per_call: bool = False             # one call of the model renders several lines, with one seed


class RouteError(Exception):
    """No engine renders the lines of `speaker` (NO_SPEAKER for lines without one); `reason` says why."""

    def __init__(self, speaker: str, reason: str):
        self.speaker, self.reason = speaker or NO_SPEAKER, reason
        super().__init__(f"{self.speaker}: {reason}")


def canonical_speaker(speaker: str, voice_config: dict) -> str:
    """The speaker whose voice `speaker` uses: the end of its chain of aliases. Spaces around a label
    are not part of it. Raises RouteError for a chain that has no end."""
    chain = [speaker.strip()]
    while True:
        entry = voice_config.get(chain[-1]) or {}
        alias = entry.get("alias_of") or entry.get("alias")
        alias = alias.strip() if isinstance(alias, str) else ""
        if not alias or alias == chain[-1]:
            return chain[-1]
        if alias in chain:
            raise RouteError(chain[0], f"its aliases lead in a circle: {' -> '.join([*chain, alias])}")
        chain.append(alias)


_VOICE_CHOICE = {"custom": "voice", "clone": "ref_audio"}


def chosen_voice(speaker: str, voice_config: dict) -> dict | None:
    """The settings of the voice that `speaker` uses, None while none is chosen. Nothing may render it
    all the same: resolve() says that."""
    try:
        voice = voice_config.get(canonical_speaker(speaker, voice_config)) or {}
    except RouteError:
        return None
    return voice if voice.get(_VOICE_CHOICE.get(voice.get("type"), "type")) else None


def refused_type(voice_type) -> str | None:
    """Why no voice of this type is rendered, None for a type that this release offers and for no type."""
    if voice_type is None or voice_type in config_store.CAPABILITIES["voice_types"]:
        return None
    return (config_store.instead_of("voice_types", voice_type)
            or config_store.not_available(f"voice type {voice_type}") + ": choose another voice")


def _is_seed(seed) -> bool:
    try:
        return -1 <= int(str(seed)) <= config_store.MAX_SEED
    except ValueError:
        return False


def resolve(speaker: str, voice_config: dict, config: dict) -> Route:
    """The route of `speaker`'s lines for these voice settings (voice_config.json) and settings
    (config_store.effective). Raises RouteError when nothing can render them: no other engine or
    voice stands in."""
    speaker = speaker.strip()
    if not speaker:
        raise RouteError(speaker, "the line has no speaker: give it one in the Editor")
    canonical = canonical_speaker(speaker, voice_config)
    voice = voice_config.get(canonical) or {}
    voice_type = voice.get("type")

    if reason := refused_type(voice_type):
        raise RouteError(speaker, reason)
    if voice_type and not _is_seed(voice.get("seed", -1)):
        raise RouteError(speaker, f"the seed of its voice is no whole number from -1 to {config_store.MAX_SEED}: "
                                  "save its voice again")
    if voice_type == "clone":
        reference = voice.get("ref_audio")
        if not reference or not voice.get("ref_text"):
            raise RouteError(speaker, "its clone voice has no reference clip with a transcript: set both in the Voices tab")
        if not os.path.isfile(data_path(reference)):
            raise RouteError(speaker, f"the reference clip of its voice is missing: {reference}")
        # The designer and the upload record it; the language of any other clip is not known.
        spoken = voice.get("ref_language")
        if spoken and spoken != config["language"]:
            raise RouteError(speaker, f"the reference clip of its voice is {spoken}, and the book's language is "
                                      f"{config['language']}: design or upload a reference in {config['language']}")
        return clone_route(config)
    if voice_type == "custom" and voice.get("voice"):
        return custom_route(config)
    raise RouteError(speaker, "no voice: choose one in the Voices tab" if canonical == speaker
                     else f"no voice: it is an alias of {canonical}, which has none")


def custom_route(config: dict) -> Route:
    """The route of every voice that uses a preset voice of Qwen."""
    return Route("qwen_custom", "local", config["language"], None, "ending", QWEN_CUSTOM_MODEL,
                 default_direction="neutral", one_seed_per_call=True)


def clone_route(config: dict) -> Route:
    """The route of every clone voice, also of one that is not made yet."""
    tts = config["tts"]
    sends = {"sends_direction": tts["clone_instruct_mode"] != "reference_only",
             "sends_traits": tts["clone_instruct_mode"] == "line_and_traits"}
    if tts["clone_engine"] == "drama3":
        return Route("drama3", f"audiocpp:{tts['drama3_url']}", config["language"], tts["drama3_max_input_chars"],
                     "whole_line", tts["drama3_model"], DRAMA3_MAX_REF_SECONDS, **sends)
    return Route("qwen_base", "local", config["language"], None, "ending", QWEN_BASE_MODEL, one_seed_per_call=True, **sends)


def design_route(config: dict) -> Route:
    """The route of voice design: the reference clips of personas and the Designer. No line has it."""
    tts = config["tts"]
    if tts["voice_design_engine"] == "audiocpp":
        return Route("qwen_design", f"audiocpp:{tts['voice_design_url']}", config["language"], None, "ending",
                     tts["voice_design_model"])
    return Route("qwen_design", "local", config["language"], None, "ending", QWEN_DESIGN_MODEL)


def common_check(config: dict) -> str | None:
    """Route.check of every voice with these settings; None when it depends on the voice."""
    checks = {route(config).check for route in (custom_route, clone_route)}
    return checks.pop() if len(checks) == 1 else None
