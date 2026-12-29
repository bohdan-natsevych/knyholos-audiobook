"""What an engine gets for a line, whichever way the line is rendered.

render_request() is the only place that decides it: one line, a batch, a retry and a retry in parts all
ask it, and the engines (tts.py) send it as it is. segments_for() cuts the text of a line that is too long
for one pass of the engine. What a voice's engine can use says its routing.Route.
Loads no engine and no torch.
"""
import random
import re
from dataclasses import dataclass, replace
from typing import Literal

import config_store
import drama3_tts
import routing
import spoken_forms


# CLAUDE CODE: The least that a direction must leave of one pass for the text: shorter pieces of a line sound cut up.
MIN_TEXT_CHARS = 40
# CLAUDE CODE: A piece cut at a space ends with a word of at least this many letters when it can:
# shorter words (и, к, of, the) belong to the next phrase, and a piece ending in one made Drama 3
# add a junk word to finish it.
CUT_WORD_LETTERS = 4
# Sentence ends, clause punctuation, spaces.
_CUT_PATTERNS = (r"[.!?…][\"'»”)]*\s", r"[,;:–—]\s", r"\s")


class DirectionTooLong(routing.RouteError):
    """The direction of a line leaves too little of one pass of the engine for its text."""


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
    """The request for the whole text of a line (`row`: its text, instruct and chapter_numeral) in `voice`, which `route`
    renders: the text as it is spoken (spoken_forms.spoken_text). Attempts after the first get a random seed,
    whatever the settings say. `drawn_seed` is the seed to use instead of a new random one."""
    seed, source = configured_seed(voice, batch_seed) if attempt == 0 else (-1, "retry")
    if seed < 0:
        seed = draw_seed() if drawn_seed is None else drawn_seed
    direction = (row.get("instruct") or route.default_direction) if route.sends_direction else ""
    traits = (voice.get("character_style") or voice.get("default_style") or "") if route.sends_traits else ""
    return RenderRequest(spoken_forms.spoken_text(row, route.language), direction, traits, seed, source)


def engine_input(request: RenderRequest, route: routing.Route) -> tuple[str, str]:
    """(text, instruct) exactly as they are sent to the engine of `route`."""
    if route.engine == "drama3":
        return drama3_tts.compose_input(request.text, request.direction, request.traits), ""
    return request.text, f"{request.direction.strip()} {request.traits}".strip()


def text_budget(request: RenderRequest, route: routing.Route) -> int | None:
    """How long the text beside the direction and traits of `request` may be for one pass of the engine; None: no limit."""
    if route.max_input_chars is None:
        return None
    return route.max_input_chars - len(engine_input(replace(request, text=""), route)[0])


def segments_for(request: RenderRequest, route: routing.Route, speaker: str) -> list[str]:
    """The text of `request` in pieces that each fit one pass of the engine (split_long_text). Raises DirectionTooLong
    for the line of `speaker`, however short its text is."""
    budget = text_budget(request, route)
    if budget is None:
        return [request.text]
    if budget < MIN_TEXT_CHARS:
        raise DirectionTooLong(speaker, _too_long(request, route, MIN_TEXT_CHARS - budget))
    return [request.text] if len(request.text) <= budget else split_long_text(request.text, budget)


def _too_long(request, route, excess):
    without = text_budget(replace(request, direction=""), route)
    what = "the direction (Emotion / Style) and the traits of the voice are" if request.traits else \
        "the direction (Emotion / Style) is"
    advice = f"shorten the direction by at least {excess} characters" if without >= MIN_TEXT_CHARS else \
        "choose \"Line emotion only\" for Clone Voice Instructions in Setup"
    return (f"{what} too long: at least {MIN_TEXT_CHARS} of the {route.max_input_chars} characters that the engine reads "
            f"in one pass must be left for the text: {advice}")


def _cuts(text, end=None):
    """The places in text[:end] where `text` can be cut, by kind, the best kind first: sentence ends, clause punctuation,
    spaces after a word of CUT_WORD_LETTERS letters, any spaces. There is a letter or digit on both sides of each:
    an engine makes up speech for a piece without one."""
    first = next((n for n, ch in enumerate(text) if ch.isalnum()), len(text))
    last = next((n for n in range(len(text) - 1, -1, -1) if text[n].isalnum()), -1)
    cuts = [[m.end() for m in re.finditer(pattern, text[:end]) if first < m.end() <= last] for pattern in _CUT_PATTERNS]
    spaces = cuts.pop()
    long_words = [cut for cut in spaces
                  if sum(ch.isalpha() for ch in text[:cut].rsplit(None, 1)[-1]) >= CUT_WORD_LETTERS]
    return [*cuts, long_words, spaces]


def split_long_text(text: str, max_chars: int) -> list[str]:
    """`text` in pieces of at most max_chars, each as long as the best kind of cut (_cuts) allows. A text without any
    is cut hard."""
    text, pieces = text.strip(), []
    while len(text) > max_chars:
        cut = next((cuts[-1] for cuts in _cuts(text, max_chars + 1) if cuts), max_chars)
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    return [*pieces, text] if text else pieces


def split_in_two(text: str) -> list[str]:
    """`text` as two pieces, cut at the place nearest its middle: the best kind of cut (_cuts) in the middle half of the
    text, else any space; [text] when there is no place to cut."""
    text = text.strip()
    *kinds, spaces = _cuts(text)
    in_middle = [[cut for cut in cuts if len(text) / 4 <= cut <= len(text) * 3 / 4] for cuts in kinds]
    for cuts in (*in_middle, spaces):
        if cuts:
            cut = min(cuts, key=lambda c: abs(c - len(text) / 2))
            return [text[:cut].strip(), text[cut:].strip()]
    return [text]
