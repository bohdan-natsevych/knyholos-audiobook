# LLM Models, Script Format, and Prompts

Back to [README](../README.md).

## LLM Models

Tested: **Qwen4-35B-A3B** (Unsloth UD-Q4_K_M) with llama.cpp, thinking off, as the notebook starts it. Non-thinking models work best. These are not tested with this release:

- **Qwen3-next** (80B-A3B-instruct)
- **Gemma3** (27B)
- **Qwen2.5**, **Qwen3** (non-thinking variant)
- **Llama 3.1/3.2**
- **Mistral/Mixtral**

**Thinking models** (DeepSeek-R1, GLM4-air, etc.) can interfere with JSON output. If you must use one, add `<think>` to the **Banned Tokens** field in Setup to disable thinking mode.

## Script Format

The generated script is a JSON array with `speaker`, `text`, and `instruct` fields:

```json
[
  {"speaker": "NARRATOR", "text": "The door creaked open slowly.", "instruct": "Calm, even narration."},
  {"speaker": "ELENA", "text": "Ah! Who's there?", "instruct": "Startled and fearful, sharp whispered question, voice cracking with panic."},
  {"speaker": "MARCUS", "text": "Haha... did you miss me?", "instruct": "Menacing confidence, low smug drawl with a dark chuckle, savoring the moment."}
]
```

- **`instruct`** — 2-3 sentence TTS voice direction sent directly to the engine. Set tone, describe delivery, then give specific references. Example: "Devastated by grief, Sniffing between words and pausing to collect herself, end with a wracking sob."

### Non-verbal Sounds
Vocalizations are written as real pronounceable text that the TTS speaks directly — no bracket tags or special tokens. The LLM generates natural onomatopoeia with short instruct directions:
- Gasps: "Ah!", "Oh!" with instruct like "Fearful, sharp gasp."
- Sighs: "Haah...", "Hff..."
- Laughter: "Haha!", "Ahaha..."
- Crying: "Hic... sniff..."
- Exclamations: "Mmm...", "Hmm...", "Ugh..."

## Prompt Customization

LLM prompts are stored in plain-text files, one folder per book language (`prompts/English/`, `prompts/Russian/`), split into system prompt and user prompt sections by a `---SEPARATOR---` delimiter. Both ask for the same result, but each has rules and examples of its own, such as how speech is marked (quotation marks in English, dialogue dashes in Russian) and how names are spelled:

- **`default_prompts.txt`** — Prompts for script generation (annotation)
- **`review_prompts.txt`** — Prompts for script review (error correction)
- **`persona_prompts.txt`** — Prompts for persona generation

**How it works:**
- **Language** in Setup (the book's language) chooses the folder. Each run's log names the file of every prompt it uses
- `app/default_prompts.py`, `app/review_prompts.py` and `app/persona_prompts.py` read their respective files
- Prompts hot-reload from disk on every request, so edits take effect immediately without restarting the app
- `config.json` stores user overrides for generation prompts — when its prompt fields are empty, the file defaults are used. **Save Configuration** leaves a prompt empty when it equals the one shipped for any language, so only prompts you changed are stored. After editing a prompt file, reload the page (or click "Reset to Defaults") before you save: a prompt field that still shows the old text would be stored as your own
- The "Reset to Defaults" button in the Web UI fetches the latest file defaults of the selected language via `/api/default_prompts`

**To customize prompts:**
1. **Temporary (per-session):** Edit generation prompts directly in the Setup tab's Prompt Customization section
2. **Permanent (all sessions):** Edit the files in `prompts/<language>/` directly — changes are picked up on the next request
