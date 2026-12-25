"""What an engine gets for a line, whichever way the line is rendered.

render_request() is the only place that decides it: one line, a batch, a retry and a retry in parts all
ask it, and the engines (tts.py) send it as it is. What a voice's engine can use says its routing.Route.
Loads no engine and no torch.
"""
import random
from dataclasses import dataclass
from typing import Literal

import config_store
import drama3_tts
import routing


@dataclass(frozen=True)
class RenderRequest:
    text: str
    direction: str      # how the line is to be said, "" for nothing
    traits: str         # what is always true of the voice, "" for nothing
    seed: int
    seed_source: Literal["voice", "batch", "random", "retry"]


def configured_seed(voice: dict, batch_seed: int | None) -> tuple[int, str]:
    """(the seed that the settings give the lines of a voice, where it is from): that of the voice, else that of
    all lines (tts.batch_seed); -1: a new one for each render."""
    for seed, source in ((voice.get("seed"), "voice"), (batch_seed, "batch")):
        if seed is not None and int(seed) >= 0:
            return int(seed), source
    return -1, "random"


def draw_seed() -> int:
    return random.randint(0, config_store.MAX_SEED)


def render_request(row: dict, voice: dict, route: routing.Route, batch_seed: int | None, attempt: int = 0,
                   drawn_seed: int | None = None) -> RenderRequest:
    """The request for the whole text of a line (`row`: its text and instruct) in `voice`, which `route` renders.
    Attempts after the first get a random seed, whatever the settings say. `drawn_seed` is the seed to use instead
    of a new random one."""
    seed, source = configured_seed(voice, batch_seed) if attempt == 0 else (-1, "retry")
    if seed < 0:
        seed = draw_seed() if drawn_seed is None else drawn_seed
    direction = (row.get("instruct") or route.default_direction) if route.sends_direction else ""
    traits = (voice.get("character_style") or voice.get("default_style") or "") if route.sends_traits else ""
    return RenderRequest(row.get("text") or "", direction, traits, seed, source)


def engine_input(request: RenderRequest, route: routing.Route) -> tuple[str, str]:
    """(text, instruct) exactly as they are sent to the engine of `route`."""
    if route.engine == "drama3":
        return drama3_tts.compose_input(request.text, request.direction, request.traits), ""
    return request.text, f"{request.direction.strip()} {request.traits}".strip()
