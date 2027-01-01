"""config.json: every setting with its default, and the only code that reads or writes them.
CAPABILITIES says which languages, engines and voice types this release offers.

The app, the TTS engine and the stage scripts take their settings from effective(), which has
every field, so a reader never needs a default of its own.
"""
import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Annotated, List, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, ValidationInfo
from pydantic_core import PydanticCustomError

import default_prompts
import persona_prompts
import review_prompts
from utils import ProjectFileError, atomic_json_write, read_config

# CLAUDE CODE: The only list of what this release offers. The settings, the voices and the routes are checked
# against it, and the page builds its choices from it (GET /api/capabilities).
CAPABILITIES = {
    "languages": ["English", "Russian"],
    "clone_engines": ["drama3", "qwen"],
    "voice_types": ["custom", "clone"],
    "tts_modes": ["local"],
}
# The codes of the languages, as TinyASR and num2words take them.
LANGUAGE_CODES = {"English": "en", "Russian": "ru"}
MAX_SEED = 2**31 - 1    # of a batch and of a voice; the smallest is -1: a new seed for each render


# What to do instead of a value that this release does not offer: the whole reason why it is refused.
_INSTEAD = {"voice_types": {"design": "Design a reference and save it as a clone voice."}}


def not_available(feature: str) -> str:
    return f"{feature} is not available in this release"


def instead_of(capability: str, value) -> str | None:
    """The reason to give for this refused value, None when there is none better than not_available()."""
    return _INSTEAD.get(capability, {}).get(str(value))


def is_device(setting: str) -> bool:
    """Whether tts.device may be `setting`: "auto", or "cuda:<index>" for a card that need not be there
    (devices.resolve says so before a render)."""
    return re.fullmatch(r"auto|cuda:(0|[1-9][0-9]*)", setting) is not None


_KEEP_DEFAULTS = "keep defaults that are not offered"   # validation context of _usable_part


def _refusal(value: str, reason: str | None = None) -> PydanticCustomError:
    shown = value if len(value) <= 60 else value[:60] + "..."
    return PydanticCustomError("not_available", "{problem}", {"problem": reason or not_available(shown or '""')})


def offered(capability: str) -> AfterValidator:
    """For a model's field: its value must be one that CAPABILITIES[capability] names."""
    def check(value: str, info: ValidationInfo) -> str:
        if value not in CAPABILITIES[capability] and info.context != _KEEP_DEFAULTS:
            raise _refusal(value, instead_of(capability, value))
        return value
    return AfterValidator(check)


def _known_device(value: str) -> str:
    if not is_device(value):
        raise _refusal(value)
    return value


def _full_path(folder: str) -> str:
    if folder and not Path(folder).is_absolute():
        raise _refusal(folder, "give the full path of a folder, such as D:\\Audiobooks")
    return folder


def can_open_models() -> bool:
    """Whether Knyholos can open model servers itself: the programs that it opens are Windows programs."""
    return sys.platform == "win32"


def _default_place() -> str:
    return "knyholos" if can_open_models() else "self"


def _openable(place: str) -> str:
    if place == "knyholos" and not can_open_models():
        raise _refusal(place, "Knyholos opens models itself only on Windows: choose another place")
    return place


class _Settings(BaseModel):
    # CLAUDE CODE: JSON replies cannot hold NaN or infinity, which Python reads from a file. The input
    # of a ValidationError can hold an API key (see _problems). A default is checked too, since
    # CAPABILITIES may not offer it.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, hide_input_in_errors=True, validate_default=True)


class LLMConfig(_Settings):
    base_url: str = "http://127.0.0.1:8080/v1"
    api_key: str = "local"
    model_name: str = "qwen4-35b-a3b"


AUTO_BATCH_LINES = 16       # the most lines of a call with tts.sub_batch_max_items 0


class TTSConfig(_Settings):
    mode: Annotated[str, offered("tts_modes")] = "local"
    url: str = "http://127.0.0.1:7860"  # "external" mode only
    # CLAUDE CODE: What Qwen models in Knyholos run on: "cuda:<index>", or "auto" for the first usable GPU (devices.py).
    device: Annotated[str, AfterValidator(_known_device)] = "auto"
    # CLAUDE CODE: Engine for clone voices, in every language. "drama3": Fish Audio Drama 3
    # on the audio.cpp server at drama3_url (drama3_tts.py), reading plain text and performing each
    # line's instruct as a "[direction]"; the server renders one line at a time. "qwen": Qwen3-TTS
    # Base, which follows each line's instruct.
    clone_engine: Annotated[str, offered("clone_engines")] = "drama3"
    drama3_url: str = Field(default="http://127.0.0.1:8035", min_length=1)
    drama3_model: str = Field(default="drama-3", min_length=1)
    # CLAUDE CODE: Where Qwen3-TTS VoiceDesign runs (persona reference clips, Designer previews):
    # "audiocpp" on the audio.cpp server at voice_design_url (audiocpp_design.py), "pytorch" in this process.
    voice_design_engine: Literal["audiocpp", "pytorch"] = "audiocpp"
    voice_design_url: str = Field(default="http://127.0.0.1:8036", min_length=1)
    voice_design_model: str = Field(default="qwen3-tts-voicedesign", min_length=1)
    # Requests of /api/generate_batch at the same time. Drama 3 and the models in this process still render one by one.
    parallel_workers: int = Field(default=16, ge=1)
    batch_seed: Optional[int] = Field(default=None, strict=True, ge=-1, le=MAX_SEED)  # Single seed for batch mode, None/-1 = random
    compile_codec: bool = False  # torch.compile the codec for ~3-4x batch throughput (slow first run)
    sub_batch_enabled: bool = True  # also split the calls by text length, to reduce padding waste
    sub_batch_min_size: int = Field(default=4, ge=1)  # minimum chunks per sub-batch before allowing a split
    sub_batch_ratio: float = Field(default=5.0, ge=1)  # max longest/shortest length ratio before splitting
    # The most lines in one call of a Qwen model in this process, 0 for as many as fit the GPU memory (batch_lines at
    # most). Fewer when fewer fit (tts.effective_batch_cap). 12 fits a 12 GB GPU.
    sub_batch_max_items: int = Field(default=12, ge=0)
    # CLAUDE CODE: How local Qwen and Drama 3 clone voices use instructs: the line's instruct plus the voice's
    # stable traits, the line's instruct only, or none (reference clip only). Switch it to A/B the delivery.
    clone_instruct_mode: Literal["line_and_traits", "line_only", "reference_only"] = "line_only"
    max_chunk_chars: int = Field(default=500, ge=50, le=2000)  # longest chunk sent to TTS; applies when chunks are rebuilt from the script
    # CLAUDE CODE: The Drama 3 server's characters per generation pass (its text_chunk_size request option;
    # the notebook's start_tts() sets 300); chunks are built so each line's input, direction included, fits
    # one pass. Applies when chunks are rebuilt. Longer input is rendered in several passes: in example1.txt,
    # lines over 350 characters failed their clip check 8-11% of the time, against about 2% up to 300.
    drama3_max_input_chars: int = Field(default=300, ge=50, le=2000)
    max_new_tokens: int = Field(default=2048, ge=256, le=8192)  # Qwen codec tokens per line (~12.5 per second of audio)
    # CLAUDE CODE: TinyASR (on the CPU) checks that each rendered line is spoken to its end. Lines that end
    # early are re-rendered after the others, up to check_retry_passes times (the last time in halves).
    check_clips: bool = True
    check_retry_passes: int = Field(default=3, ge=0, le=3)
    batch_group_by_type: bool = True  # group chunks by voice type: one model call per voice instead of per mixed batch
    pause_between_speakers_ms: int = Field(default=500, ge=0)  # silence (ms) between different speakers during merge
    pause_same_speaker_ms: int = Field(default=250, ge=0)  # silence (ms) when same speaker continues during merge
    pause_scene_break_ms: int = Field(default=1500, ge=0)  # silence (ms) at a scene break ("***" in the book) during merge

    @property
    def batch_lines(self) -> int:
        """How many lines a batch render gives the engine at a time, and so the most that one call can get."""
        return self.sub_batch_max_items or AUTO_BATCH_LINES


class GenerationConfig(_Settings):
    chunk_size: int = Field(default=3000, ge=500)
    max_tokens: int = Field(default=8192, ge=256)  # must stay below the llama-server context
    character_guide_section_chars: int = Field(default=110000, ge=0)  # whole-book character guide section size; 0 = off
    narrator_voice_description: str = ""  # for NARRATOR and the one narrator of a converted book, instead of asking the LLM; "" = LLM
    # Reference clips designed per persona; the one whose speech matches its text best is kept
    persona_voice_takes: int = Field(default=3, ge=1, le=10)
    # Describing the voices reads every line of each speaker, this many per LLM call; else only the lines around them
    persona_from_all_lines: bool = True
    persona_batch_size: int = Field(default=40, ge=1, le=200)
    temperature: float = Field(default=0.6, ge=0, le=2)
    top_p: float = Field(default=0.8, ge=0, le=1)
    top_k: int = Field(default=20, ge=0, le=200)
    min_p: float = Field(default=0.0, ge=0, le=1)
    presence_penalty: float = Field(default=0.0, ge=-2, le=2)
    banned_tokens: List[str] = []
    merge_narrators: bool = False
    review_batch_size: int = Field(default=25, ge=1, le=200)  # script entries per review LLM call
    # CLAUDE CODE: review batches sent to the LLM at once (contextual review only); llama-server needs as many slots (-np)
    review_parallel: int = Field(default=1, ge=1, le=8)


# CLAUDE CODE: The settings of an LLM request, the same for the script and its review.
SAMPLING_SETTINGS = ("max_tokens", "temperature", "top_p", "top_k", "min_p", "presence_penalty", "banned_tokens")


class PromptConfig(_Settings):
    """The user's own prompts. An empty one means the prompt shipped for the book's language."""
    system_prompt: Optional[str] = None
    user_prompt: Optional[str] = None
    review_system_prompt: Optional[str] = None
    review_user_prompt: Optional[str] = None
    persona_system_prompt: Optional[str] = None
    persona_user_prompt: Optional[str] = None
    persona_advanced_prompt: Optional[str] = None


class ModelsConfig(_Settings):
    """Where each model runs. "knyholos": Knyholos opens and closes its server on this PC; "self": the user opens it
    and Knyholos uses it; "online": a text model that does not run on this PC."""
    text: Annotated[Literal["knyholos", "self", "online"], AfterValidator(_openable)] = Field(default_factory=_default_place)
    voice: Annotated[Literal["knyholos", "self"], AfterValidator(_openable)] = Field(default_factory=_default_place)
    speech: Annotated[Literal["knyholos", "self"], AfterValidator(_openable)] = Field(default_factory=_default_place)


class FilesConfig(_Settings):
    # Where the copies of the finished files go: a full path, or "" for audiobooks/ in the data root
    audiobook_folder: Annotated[str, AfterValidator(_full_path)] = ""


class AppConfig(_Settings):
    # The book's language: for the prompts, the comparison with the book, the speaker checks, speech,
    # speech recognition and the reference clips
    language: Annotated[str, offered("languages")] = "Russian"
    # CLAUDE CODE: A missing section is validated as an empty one, so that a problem names its section.
    llm: LLMConfig = Field(default_factory=dict)
    tts: TTSConfig = Field(default_factory=dict)
    generation: GenerationConfig = Field(default_factory=dict)
    prompts: PromptConfig = Field(default_factory=dict)
    models: ModelsConfig = Field(default_factory=dict)
    files: FilesConfig = Field(default_factory=dict)


class ConfigError(ProjectFileError):
    """config.json cannot be used. `problems` names each reason. `usable` is the AppConfig that
    a save starts from, or None for a damaged file, which no save replaces."""

    def __init__(self, path: str, message: str, problems: list[str], usable: AppConfig | None = None):
        Exception.__init__(self, message)
        self.path, self.problems, self.usable = path, problems, usable


class InvalidSettings(ConfigError):
    """The settings given to a save are invalid; the file was not touched."""


def load(path: str) -> AppConfig:
    """The settings in config.json, with defaults for those it does not have (all of them
    without a file). Raises ConfigError for a file that cannot be used."""
    try:
        stored = read_config(path)
    except ProjectFileError as e:
        raise ConfigError(path, str(e), [str(e)]) from e
    try:
        return AppConfig.model_validate(stored)
    except ValidationError as e:
        problems = _problems(e)
        raise ConfigError(path, f"{os.path.basename(path)} is invalid: {'; '.join(problems)}. Save Settings again.",
                          problems, _usable_part(stored, e)) from e


def effective(path: str) -> dict:
    """load(path) as a dict that has every setting."""
    return load(path).model_dump()


def limits() -> dict[str, dict]:
    """{"section.name": {"min": ..., "max": ...}} of every number of the settings that has a limit, for the page. The
    limits are the `ge` and `le` of the fields; a limit that there is none of has no key."""
    found = {}
    for section, field in AppConfig.model_fields.items():
        model = field.annotation
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            continue
        for name, info in model.model_fields.items():
            bounds = {}
            for constraint in info.metadata:
                if hasattr(constraint, "ge"):
                    bounds["min"] = constraint.ge
                if hasattr(constraint, "le"):
                    bounds["max"] = constraint.le
            if bounds:
                found[f"{section}.{name}"] = bounds
    return found


def shipped_prompts(language: str) -> dict[str, str]:
    """{setting: prompt} of every prompt shipped for `language`."""
    return {setting: prompt for module in (default_prompts, review_prompts, persona_prompts)
            for setting, prompt in zip(module.SETTINGS, module.load(language))}


def stage_prompts(config: dict, module, log: bool = True) -> tuple[str, ...]:
    """The prompts of a stage with these settings (effective), whose prompt module is `module`: the user's own,
    else those of the book's language. Prints where each one is from, unless `log` is off."""
    language, own = config["language"], config["prompts"]
    if log:
        print("Prompts: " + "; ".join(
            f"{setting} from {'the settings' if own[setting] else f'prompts/{language}/{module.__name__}.txt'}"
            for setting in module.SETTINGS))
    return tuple(own[setting] or prompt for setting, prompt in zip(module.SETTINGS, module.load(language)))


def _without_shipped_prompts(config: AppConfig) -> AppConfig:
    """`config` with only the user's own prompts. The page sends the text of every prompt field, and a saved
    copy of a shipped prompt would stay when the language changes."""
    shipped = [shipped_prompts(language) for language in CAPABILITIES["languages"]]
    own = {}
    for setting, prompt in config.prompts:
        text = (prompt or "").replace("\r\n", "\n").strip()
        own[setting] = prompt if text and all(text != prompts[setting] for prompts in shipped) else None
    return config.model_copy(update={"prompts": PromptConfig(**own)})


def after_save(path: str, partial: dict) -> AppConfig:
    """What save(path, partial) would write; raises as it does."""
    try:
        current = load(path)
    except ConfigError as e:
        if e.usable is None:
            raise
        current = e.usable
    try:
        return _without_shipped_prompts(AppConfig.model_validate(_merge(current.model_dump(), partial)))
    except ValidationError as e:
        problems = _problems(e)
        raise InvalidSettings(path, f"The settings are invalid: {'; '.join(problems)}.", problems) from e


def save(path: str, partial: dict) -> AppConfig:
    """Write config.json with the settings in `partial` (sections may be partial too); the
    others keep their values. Over an invalid file these are its valid ones. Raises
    InvalidSettings for `partial` and ConfigError for a damaged file, and then writes nothing."""
    config = after_save(path, partial)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    atomic_json_write(config.model_dump(), path)
    return config


def _merge(current: dict, partial: dict) -> dict:
    merged = dict(current)
    for name, value in partial.items():
        both_sections = isinstance(value, dict) and isinstance(merged.get(name), dict)
        merged[name] = _merge(merged[name], value) if both_sections else value
    return merged


def _problems(error: ValidationError) -> list[str]:
    """One line for each invalid setting: `tts.check_retry_passes: <reason> (value: 99)`.

    CLAUDE CODE: Problems go to the log files and to every client, so a value that can be or hold an
    API key is left out: that of an unknown setting, of an LLM setting, and an object or a list."""
    problems = []
    for e in error.errors():
        name, value = ".".join(map(str, e["loc"])), e["input"]
        if e["type"] == "extra_forbidden":
            problems.append(f"{name}: unknown setting")
        elif e["type"] == "not_available" or e["loc"][0] == "llm" or e["type"] == "model_type" or isinstance(value, (dict, list)):
            problems.append(f"{name}: {e['msg']}")
        else:
            text = json.dumps(value, ensure_ascii=False, default=str)
            problems.append(f"{name}: {e['msg']} (value: {text if len(text) <= 60 else text[:60] + '...'})")
    return problems


def _usable_part(stored: dict, error: ValidationError) -> AppConfig:
    """AppConfig of the settings in `stored` that are known and valid on their own, with the defaults for
    the others. A default that is not offered stays in it, so a save has to choose another value."""
    kept = copy.deepcopy(stored)
    for e in error.errors():
        *section, name = e["loc"][:2]
        (kept.get(section[0], {}) if section else kept).pop(name, None)
    return AppConfig.model_validate(kept, context=_KEEP_DEFAULTS)
