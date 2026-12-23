"""The prompts of script generation: prompts/<language>/default_prompts.txt."""
from utils import read_prompt_file

# The settings (config_store.PromptConfig) that replace the prompts, in the order of load().
SETTINGS = ("system_prompt", "user_prompt")


def load(language: str) -> tuple[str, str]:
    """The prompts for a book in `language` (a name in config_store.CAPABILITIES)."""
    return read_prompt_file("default_prompts", language, len(SETTINGS))
