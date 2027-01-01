"""Which models have to close before the ones that work needs can open, and why.

A model is "text" (the LLM), "voice" (voice design) or "speech" (Drama 3), each a server of local_models, or "inside":
the Qwen models that run in this process.
"""
import dataclasses

NAMES = {"text": "Text model", "voice": "Voice model", "speech": "Speech model", "inside": "Models inside Knyholos"}
LOW = {"text": "text model", "voice": "voice model", "speech": "speech model", "inside": "models inside Knyholos"}
SERVERS = {"text": "llm", "voice": "design", "speech": "tts"}       # names in local_models
PARTS = {"text": "llm", "voice": "design", "speech": "drama3", "inside": "app models"}   # names in stage_plan


class ModelError(Exception):
    """A model that work needs cannot be there; the text is for the user."""


@dataclasses.dataclass(frozen=True)
class Plan:
    """What the work `needs`, what has to close (in this order) and open for it, and why, in words."""
    needs: tuple[str, ...]
    closes: tuple[str, ...] = ()
    opens: tuple[str, ...] = ()
    why: str = ""


def to_close(needs, open_, gb: dict, total_gb) -> list[str]:
    """The models of `open_` that have to close before `needs` are open, the largest first. `gb`: {model: the GPU
    memory it takes, None when unknown}; `total_gb`: the memory of the card, None when unknown. Others stay as long as
    they fit beside the needs; with an unknown size or card nothing stays."""
    if set(needs) <= set(open_):
        return []
    stays = [model for model in open_ if model not in needs]
    size = lambda model: float("inf") if gb.get(model) is None else gb[model]
    closes = sorted(stays, key=size, reverse=True)
    if total_gb is None or any(gb.get(model) is None for model in [*needs, *stays]):
        return closes
    total = sum(gb[model] for model in [*needs, *stays])
    for count, model in enumerate(closes):
        if total <= total_gb:
            return closes[:count]
        total -= gb[model]
    return closes


def _named(models, gb) -> str:
    return " and ".join(f"the {LOW[model]}" + (f" ({gb[model]:.1f} GB)" if gb is not None else "") for model in models)


def _sentence(text) -> str:
    return text[0].upper() + text[1:]


def reason(opens, closes, stays, gb: dict, total_gb) -> str:
    """Why `closes` close before `opens` open while `stays` stay open; "" when nothing opens or closes."""
    if not opens and not closes:
        return ""
    if not closes:
        if stays:
            both = "Both" if len(stays) + len(opens) == 2 else "All"
            return f"{both} models fit on your graphics card, so nothing is closed."
        return f"This work needs {_named(opens, None)}, and no other model is open."
    if "inside" in [*opens, *closes]:
        return "The models inside Knyholos need the whole graphics card."
    if total_gb is None:
        return "The memory of your graphics card is not known, so only one model is open at a time."
    if unknown := next((model for model in [*closes, *opens, *stays] if gb.get(model) is None), None):
        return f"How much memory the {LOW[unknown]} needs is not known, so only one model is open at a time."
    card = f"the {total_gb:.0f} GB of your graphics card"
    if len(closes) + len(opens) == 2:
        return _sentence(f"{_named([*closes, *opens], gb)} do not fit together in {card}.")
    do = "does" if len(closes) == 1 else "do"
    return _sentence(f"{_named(closes, gb)} {do} not fit beside {_named(opens, gb)} in {card}.")
