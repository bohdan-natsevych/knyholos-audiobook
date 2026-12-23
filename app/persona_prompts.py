"""The prompts of persona generation: prompts/<language>/persona_prompts.txt."""
from utils import read_prompt_file

# The settings (config_store.PromptConfig) that replace the prompts, in the order of load().
SETTINGS = ("persona_system_prompt", "persona_user_prompt", "persona_advanced_prompt")


def load(language: str) -> tuple[str, str, str]:
    """The prompts for a book in `language` (a name in config_store.CAPABILITIES)."""
    return read_prompt_file("persona_prompts", language, len(SETTINGS))
