"""Which engine renders a voice, and the rules that come with it.

resolve() is the only place that decides it. Every render (one line, a batch, a retry in halves),
the length of the lines, the render signature, the clip check, the API and the TTS engine ask it.
This module loads no engine and no torch.
"""
import os
from dataclasses import dataclass
from typing import Literal

from paths import data_path

QWEN_BASE_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
QWEN_CUSTOM_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
QWEN_DESIGN_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"


@dataclass(frozen=True)
class Route:
    engine: Literal["drama3", "qwen_base", "qwen_custom", "qwen_design"]
    provider: str                               # "audiocpp:<url>", or "local": in this process
    language: str
    max_input_chars: int | None                 # one generation pass of the engine; None: no limit of its own
    check: Literal["whole_line", "ending"]      # what the clip check hears (clip_check.py)
    model_id: str


class RouteError(Exception):
    """No engine renders the lines of `speaker`; `reason` says why."""

    def __init__(self, speaker: str, reason: str):
        super().__init__(f"{speaker or '(no speaker)'}: {reason}")
        self.speaker, self.reason = speaker, reason


def canonical_speaker(speaker: str, voice_config: dict) -> str:
    """The speaker whose voice `speaker` uses: the end of its chain of aliases. Raises RouteError
    for a chain that has none."""
    chain = [speaker]
    while True:
        entry = voice_config.get(chain[-1]) or {}
        alias = entry.get("alias_of") or entry.get("alias")
        if not isinstance(alias, str) or not alias.strip() or alias == chain[-1]:
            return chain[-1]
        if alias in chain:
            raise RouteError(speaker, f"its aliases lead in a circle: {' -> '.join([*chain, alias])}")
        chain.append(alias)


def resolve(speaker: str, voice_config: dict, config: dict) -> Route:
    """The route of `speaker`'s lines for these voice settings (voice_config.json) and settings
    (config_store.effective). Raises RouteError when nothing can render them: no other engine or
    voice stands in."""
    canonical = canonical_speaker(speaker, voice_config)
    if config["tts"]["mode"] != "local":
        raise RouteError(speaker, "an external TTS server is not available in this release: "
                                  "set TTS Mode to Local Model in Setup")
    voice = voice_config.get(canonical) or {}
    voice_type = voice.get("type")

    if voice_type == "clone":
        reference = voice.get("ref_audio")
        if not reference or not voice.get("ref_text"):
            raise RouteError(speaker, "its clone voice has no reference clip with a transcript: set both in the Voices tab")
        if not os.path.isfile(data_path(reference)):
            raise RouteError(speaker, f"the reference clip of its voice is missing: {reference}")
        return clone_route(config)
    if voice_type == "custom" and voice.get("voice"):
        return Route("qwen_custom", "local", config["language"], None, "ending", QWEN_CUSTOM_MODEL)
    if voice_type == "design" and (voice.get("description") or "").strip():
        return design_route(config)
    if voice_type in (None, "custom", "design"):
        raise RouteError(speaker, "no voice: choose one in the Voices tab" if canonical == speaker
                         else f"no voice: it is an alias of {canonical}, which has none")
    raise RouteError(speaker, f"voice type {voice_type} is not available in this release: choose another voice")


def clone_route(config: dict) -> Route:
    """The route of every clone voice, also of one that is not made yet."""
    tts = config["tts"]
    if tts["clone_engine"] == "drama3":
        return Route("drama3", f"audiocpp:{tts['drama3_url']}", config["language"], tts["drama3_max_input_chars"],
                     "whole_line", tts["drama3_model"])
    return Route("qwen_base", "local", config["language"], None, "ending", QWEN_BASE_MODEL)


def design_route(config: dict) -> Route:
    """The route of voice design: the lines of design voices, the reference clips of personas and
    the Designer."""
    tts = config["tts"]
    if tts["voice_design_engine"] == "audiocpp":
        return Route("qwen_design", f"audiocpp:{tts['voice_design_url']}", config["language"], None, "ending",
                     tts["voice_design_model"])
    return Route("qwen_design", "local", config["language"], None, "ending", QWEN_DESIGN_MODEL)
