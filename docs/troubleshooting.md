# Troubleshooting

Back to [README](../README.md).

## Script generation fails
- Check that the LLM server is running (with the notebook: `.local_run/llama_server.log`)
- Verify model name matches what's loaded
- Try a different model - some struggle with JSON output

## Model download fails or is very slow
- The models download from Hugging Face on first use
- If downloads are slow or fail due to network restrictions (common in mainland China), set the environment variable `HF_ENDPOINT=https://hf-mirror.com` before you start the app
- If you hit rate limits, create a free [Hugging Face account](https://huggingface.co/join) and set `HF_TOKEN` to your access token
- Downloads resume automatically if interrupted — just restart the app

## TTS generation fails
- Read the log of the render on the page, and the app's log
- For clone voices with Drama 3, its server must run: `GET /api/readiness?features=drama3` says whether it does
- Close other programs that use the GPU
- A speaker without a usable voice is refused before the render, with the reason. For a clone voice, check the reference clip and its transcript

## Slow batch generation
- Increase **Max Items/Batch** if VRAM allows
- Render with **Render Pending**, not one line at a time

## Out of memory errors
- Reduce **Max Items/Batch**; a line that runs out of memory alone needs a shorter text or a lower **Max New Tokens**
- Close other GPU-intensive applications

## An MP3 or M4B export fails
ffmpeg needs the encoders `libmp3lame` and `aac`. Conda's ffmpeg on Windows often lacks the first; the notebook's Step 2 installs one that has both. `GET /api/readiness?features=export` checks it.

## Audio quality issues
- Use a clear reference clip without background noise (up to 30 s for Drama 3)
- Try different seeds for custom voices

## Mojibake characters in output
- The system automatically fixes common encoding issues
- If problems persist, ensure your input text is UTF-8 encoded
