import os
import sys
import json
import re
import argparse
import hashlib
import itertools
import config_store
import default_prompts
import text_integrity
from openai import OpenAI
from book_structure import HEADING, SCENE_BREAK, is_structure, split_book, structure_entry, structure_lines
from character_guide import guide_label_fixes
from paths import config_path, data_dir, data_path
from utils import (MULTI_VOICE, atomic_json_write, fix_mixed_script_speakers, get_speaker, is_gemini_model, read_book,
                   read_json_object, read_or_exit, save_narration, source_id)

# Cap for single-speaker mode: entries at this size pass through
# group_into_chunks (MAX_CHUNK_CHARS=500) as-is without further splitting.
SINGLE_SPEAKER_MAX_CHARS = 500

def clean_json_string(text):
    """Clean and extract valid JSON array from LLM response."""
    # Remove thinking tags (various formats used by different models)
    # GLM, DeepSeek, Qwen, etc. use different thinking tag formats
    text = re.sub(r'<think>[\s\S]*?</think>', '', text)
    text = re.sub(r'<thinking>[\s\S]*?</thinking>', '', text)
    text = re.sub(r'<reflection>[\s\S]*?</reflection>', '', text)
    text = re.sub(r'<reasoning>[\s\S]*?</reasoning>', '', text)
    # Handle unclosed thinking tags (model started thinking but didn't close)
    text = re.sub(r'<think>[\s\S]*$', '', text)
    text = re.sub(r'<thinking>[\s\S]*$', '', text)

    # Remove markdown code blocks
    if "```" in text:
        # Find content between ```json and ``` or just ``` and ```
        match = re.search(r'```(?:json)?\s*([\s\S]*?)```', text)
        if match:
            text = match.group(1).strip()

    # CLAUDE CODE: Models sometimes return the entries without the surrounding
    # [ ]. Wrap them; repair_json_array adds any missing commas between objects.
    stripped = text.strip()
    if stripped.startswith('{'):
        text = '[' + stripped + ']'

    # Find the JSON array - match from first [ to its closing ]
    # Use a bracket counter to find the correct closing bracket
    start = text.find('[')
    if start == -1:
        return None

    bracket_count = 0
    end = -1
    in_string = False
    escape_next = False

    for i, char in enumerate(text[start:], start):
        if escape_next:
            escape_next = False
            continue
        if char == '\\':
            escape_next = True
            continue
        if char == '"' and not escape_next:
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == '[':
            bracket_count += 1
        elif char == ']':
            bracket_count -= 1
            if bracket_count == 0:
                end = i + 1
                break

    if end == -1:
        # No closing bracket found, try to salvage
        last_complete = text.rfind('},')
        if last_complete > start:
            return text[start:last_complete+1] + ']'
        return None

    json_text = text[start:end]

    # Clean control characters inside strings (common LLM issue)
    # Replace literal newlines/tabs inside JSON strings with escaped versions
    def fix_control_chars(match):
        s = match.group(0)
        # Replace unescaped control characters
        s = s.replace('\n', '\\n')
        s = s.replace('\r', '\\r')
        s = s.replace('\t', '\\t')
        return s

    # Fix control characters inside string values
    json_text = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"', fix_control_chars, json_text)

    return json_text


def repair_json_array(json_text):
    """Attempt to repair common JSON array issues from LLM output."""
    if not json_text:
        return None

    def _filter_entries(lst):
        """Keep only dict entries; LLMs sometimes emit bare strings in the array."""
        filtered = [e for e in lst if isinstance(e, dict)]
        if len(filtered) < len(lst):
            print(f"  Warning: Dropped {len(lst) - len(filtered)} non-object entries from LLM JSON array")
        return filtered if filtered else None

    # Try parsing as-is first
    try:
        result = json.loads(json_text)
        if isinstance(result, list):
            return _filter_entries(result)
    except json.JSONDecodeError:
        pass

    # Fix 1: Add missing commas between objects (}\s*{" -> },\n{")
    fixed = re.sub(r'\}\s*\{', '},\n{', json_text)
    try:
        result = json.loads(fixed)
        if isinstance(result, list):
            return _filter_entries(result)
    except json.JSONDecodeError:
        pass

    # Fix 2: Remove trailing commas before ]
    fixed = re.sub(r',\s*\]', ']', fixed)
    try:
        result = json.loads(fixed)
        if isinstance(result, list):
            return _filter_entries(result)
    except json.JSONDecodeError:
        pass

    # Fix 3: Try to extract individual entries and rebuild
    entries = []
    # Match individual JSON objects
    pattern = r'\{\s*"speaker"\s*:\s*"[^"]*"\s*,\s*"text"\s*:\s*"(?:[^"\\]|\\.)*"\s*,\s*"instruct"\s*:\s*"(?:[^"\\]|\\.)*"\s*\}'
    matches = re.findall(pattern, json_text, re.DOTALL)

    for match in matches:
        try:
            entry = json.loads(match)
            entries.append(entry)
        except json.JSONDecodeError:
            continue

    if entries:
        return entries

    # Fix 4: Last resort - find last complete entry and truncate
    last_complete = json_text.rfind('},')
    if last_complete > 0:
        try:
            truncated = json_text[:last_complete+1] + ']'
            # Ensure it starts with [
            if not truncated.strip().startswith('['):
                truncated = '[' + truncated
            result = json.loads(truncated)
            if isinstance(result, list):
                return _filter_entries(result)
        except json.JSONDecodeError:
            pass

    return None

def salvage_json_entries(json_text):
    """Last resort: extract individual valid entries with regex."""
    entries = []
    # Match individual JSON objects with speaker, text, instruct fields
    pattern = r'\{\s*"speaker"\s*:\s*"([^"]*)"\s*,\s*"text"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"instruct"\s*:\s*"((?:[^"\\]|\\.)*)"\s*\}'
    matches = re.finditer(pattern, json_text, re.DOTALL)

    for match in matches:
        try:
            entry = {
                "speaker": match.group(1),
                "text": match.group(2).replace('\\"', '"').replace('\\n', '\n'),
                "instruct": match.group(3).replace('\\"', '"').replace('\\n', '\n')
            }
            entries.append(entry)
        except Exception:
            continue

    return entries if entries else None


def split_into_chunks(text, max_size):
    """Split text into chunks at paragraph/sentence boundaries."""
    paragraphs = re.split(r'\n\s*\n', text)

    chunks = []
    current_chunk = ""

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        if len(current_chunk) + len(para) + 2 > max_size:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            if len(para) > max_size:
                sentences = re.split(r'(?<=[.!?])\s+', para)
                for sentence in sentences:
                    if len(current_chunk) + len(sentence) + 1 > max_size:
                        if current_chunk:
                            chunks.append(current_chunk.strip())
                        current_chunk = sentence
                    else:
                        current_chunk += " " + sentence if current_chunk else sentence
            else:
                current_chunk = para
        else:
            current_chunk += "\n\n" + para if current_chunk else para

    if current_chunk:
        chunks.append(current_chunk.strip())

    return chunks


class LLMCallError(Exception):
    """The LLM API call itself kept failing (network, quota, server error)."""


class ChunkRejected(Exception):
    """Every reply for a chunk was cut off, unreadable or did not match the chunk text."""


# CLAUDE CODE: A chunk whose replies are all rejected is retried as two halves,
# down to this many levels (at most 2**3 = 8 parts per chunk).
MAX_SPLIT_DEPTH = 3
SCRIPT_FORMAT_VERSION = "script-v5"
# CLAUDE CODE: Source text before a chunk that the LLM sees as context, so a
# dialogue that crosses the chunk boundary keeps its speakers.
PREVIOUS_SOURCE_CHARS = 800
SCRIPT_SOURCES_PATH = data_path("script_sources.json")
# CLAUDE CODE: What a run counts about the LLM's replies; kept in the script checkpoint.
STAT_NAMES = ("replies", "accepted_first_try", "retries", "rejected_text", "rejected_format", "cut_off",
              "restored_runs", "repaired_words", "unscripted_chunks")


def new_stats():
    return dict.fromkeys(STAT_NAMES, 0)


def _source_tail(text, max_chars=PREVIOUS_SOURCE_CHARS):
    """The last paragraphs of `text` within max_chars (the last one is cut at a sentence start if needed)."""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text
    tail = text[-max_chars:]
    for sep in ("\n\n", "\n", ". ", " "):
        cut = tail.find(sep)
        if cut != -1:
            return tail[cut + len(sep):].strip()
    return tail


def _build_user_prompt(usr_template, chunk, chunk_num, total_chunks, previous_entries, character_guide,
                       previous_source=None):
    context_parts = []

    # CLAUDE CODE: The guide is built from the whole book before the first chunk,
    # so this chunk knows who unnamed references ("мальчик") really are. It comes
    # first because it is the same for every chunk: the LLM server reuses the work
    # on a prompt's start that the previous request had (llama.cpp prompt cache).
    if character_guide:
        from character_guide import format_guide_for_chunk
        guide_text = format_guide_for_chunk(character_guide)
        if guide_text:
            context_parts.append(
                "CHARACTER GUIDE (built from the whole book). Use these labels as \"speaker\"; "
                "\"also called\" lists other ways the text refers to that person:\n" + guide_text
            )

    if chunk_num == 1:
        context_parts.append("(Beginning of text)")
    elif chunk_num == total_chunks:
        context_parts.append("(End of text)")
    else:
        context_parts.append(f"(Part {chunk_num} of {total_chunks})")

    if previous_entries:
        # Build character roster for name consistency across chunks
        characters_seen = sorted(set(
            entry.get("speaker", "") for entry in previous_entries
            if entry.get("speaker", "") and entry.get("speaker", "") != "NARRATOR"
        ))
        if characters_seen:
            context_parts.append(f"Characters in this book: {', '.join(characters_seen)}")

        # Include last few entries so the model can maintain style and tone continuity
        tail = previous_entries[-3:]
        context_parts.append("\nPrevious section ended with:")
        for entry in tail:
            context_parts.append(json.dumps(
                {k: entry.get(k) for k in ("speaker", "text", "instruct")}, ensure_ascii=False))

    if previous_source:
        context_parts.append(
            "\nSOURCE TEXT JUST BEFORE THIS PART (already converted; context only, never include it in "
            "your output). Use it to tell who is speaking when dialogue continues into this part:\n"
            + _source_tail(previous_source))

    return usr_template.format(context="\n".join(context_parts), chunk=chunk)


def parse_script_reply(text):
    """Entries from an LLM reply, their speakers without outer spaces, or None if no JSON array can
    be read from it."""
    json_text = clean_json_string(text or "")
    if not json_text:
        return None
    entries = repair_json_array(json_text) or salvage_json_entries(json_text)
    for entry in entries or []:
        if isinstance(entry.get("speaker"), str):
            entry["speaker"] = entry["speaker"].strip()
    return entries


def process_chunk(client, model_name, chunk, chunk_num, total_chunks, previous_entries=None, max_retries=2,
                  system_prompt=None, user_prompt_template=None, character_guide=None, label=None,
                  previous_source=None, *, language, max_tokens, temperature, top_p, top_k, min_p,
                  presence_penalty, banned_tokens, stats=None, marks=None, part=False, accepted=None):
    """Return script entries for `chunk` that have every word of it (script_check.text_problems,
    `language` = the `language` setting). `stats` (new_stats) counts the replies. `marks`
    are the chunk's (chunk_marks). `part` says `chunk` is a part of a book chunk. `accepted`
    (new_stats) gets the restored runs and repaired words of an accepted reply: they count
    only once the whole book chunk is accepted.

    Raises LLMCallError when the API keeps failing and ChunkRejected when every
    reply was cut off, unreadable, missing a field or not a word-for-word copy
    of the chunk.
    """
    from script_check import (attempt_messages, count_restored_runs, entry_problems, repair_changed_words,
                              restore_missing_text, text_problems, words)

    stats = new_stats() if stats is None else stats
    sys_prompt = system_prompt or default_prompts.load(language)[0]
    usr_template = user_prompt_template or default_prompts.load(language)[1]
    user_prompt = _build_user_prompt(usr_template, chunk, chunk_num, total_chunks, previous_entries, character_guide,
                                     previous_source)
    label = label or f"{chunk_num}/{total_chunks}"

    last_problems = []
    rejected_reply = None
    for attempt in range(max_retries + 1):
        if attempt:
            stats["retries"] += 1
        try:
            response = client.chat.completions.create(
                model=model_name,
                messages=attempt_messages(sys_prompt, user_prompt, rejected_reply, last_problems),
                temperature=temperature,
                top_p=top_p,
                presence_penalty=presence_penalty,
                max_tokens=max_tokens,
                extra_body={} if is_gemini_model(model_name) else {
                    k: v for k, v in {
                        "top_k": top_k if top_k else None,
                        "min_p": min_p if min_p else None,
                        "banned_tokens": banned_tokens if banned_tokens else None,
                    }.items() if v is not None
                }
            )
        except Exception as e:
            print(f"Error calling LLM API (attempt {attempt + 1}): {e}")
            # CLAUDE CODE: The rejected reply may have made the prompt too long for
            # the server's context; the next attempt sends the plain prompt.
            rejected_reply = None
            if attempt < max_retries:
                continue
            raise LLMCallError(str(e)) from e

        stats["replies"] += 1
        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        finish_reason = choice.finish_reason
        usage = getattr(response, 'usage', None)

        # Log raw response for debugging
        log_dir = data_path("logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "llm_responses.log")
        with open(log_path, "a", encoding="utf-8") as lf:
            lf.write(f"\n{'=' * 80}\n")
            lf.write(f"CHUNK {label} | attempt {attempt + 1} | finish_reason={finish_reason}\n")
            if usage:
                lf.write(f"tokens: prompt={getattr(usage, 'prompt_tokens', '?')} completion={getattr(usage, 'completion_tokens', '?')}\n")
            lf.write(f"{'-' * 80}\n")
            lf.write(text)
            lf.write(f"\n{'=' * 80}\n")

        print(f"  finish_reason={finish_reason}", end="")
        if usage:
            print(f" | tokens: prompt={getattr(usage, 'prompt_tokens', '?')} completion={getattr(usage, 'completion_tokens', '?')}", end="")
        print()

        # CLAUDE CODE: A cut-off reply is never used, not even its complete
        # entries: the rest of the chunk would be missing from the book.
        if finish_reason == "length":
            stats["cut_off"] += 1
            last_problems = [f"reply cut off at max_tokens={max_tokens}"]
            rejected_reply = None
        else:
            entries = parse_script_reply(text)
            last_problems = entry_problems(entries) if entries else ["no JSON array in the reply"]
            if last_problems:
                stats["rejected_format"] += 1
            else:
                reply_entries, repairs = repair_changed_words(chunk, entries, language, marks)
                entries, restored = restore_missing_text(chunk, reply_entries, language, marks=marks)
                last_problems = text_problems(chunk, entries, language)
                if not last_problems:
                    repaired = sum(len(words(book)) for _, book in repairs)
                    if accepted is not None:
                        accepted["restored_runs"] += count_restored_runs(reply_entries, entries)
                        accepted["repaired_words"] += repaired
                    if attempt > 0:
                        print(f"  Succeeded on retry {attempt + 1}")
                    elif not part:
                        stats["accepted_first_try"] += 1
                    if restored:
                        print(f"  Restored {len(restored)} passage(s) the reply left out, as narration: "
                              + "; ".join(repr(t[:60]) for t in restored))
                    if repairs:
                        print(f"  Put back {repaired} word(s) of the book that the reply had changed: "
                              + "; ".join(f"«{changed}» -> «{book}»" for changed, book in repairs))
                    return entries
                stats["rejected_text"] += 1
            rejected_reply = text

        print(f"  Reply for chunk {label} rejected (attempt {attempt + 1} of {max_retries + 1}):")
        for problem in last_problems[:5]:
            print(f"    - {problem}")
        if attempt < max_retries:
            print("  Retrying...")
    raise ChunkRejected("; ".join(last_problems[:3]))


def split_in_half(text):
    """Two parts of `text` of about equal size, split between blank-line paragraphs or else
    between sentences; None if it is a single sentence."""
    text = text.strip()
    for separator in (r'\n\s*\n', r'(?<=[.!?…])\s+'):
        cut = min(re.finditer(separator, text), key=lambda m: abs(m.start() - (len(text) - m.end())), default=None)
        if cut:
            return text[:cut.start()], text[cut.end():].strip()
    return None


# CLAUDE CODE: Marks, in the checkpoint, the entries of text the LLM could not script; in the
# script they have "fallback" instead.
_FAILED_MARK = "_script_failed"


def _unscripted_entries(text):
    """A text as NARRATOR entries marked _FAILED_MARK, one per paragraph, so none of it is lost."""
    return [{"speaker": "NARRATOR", "text": p.strip(), "instruct": "", _FAILED_MARK: True}
            for p in text.split("\n") if p.strip()]


def generate_chunk_entries(client, model_name, chunk, chunk_num, total_chunks, previous_entries=None,
                           depth=0, label=None, previous_source=None, marks=None, **kwargs):
    """process_chunk, retrying a rejected chunk as two smaller halves (recursively). The smallest
    parts that are still rejected are _unscripted_entries."""
    label = label or f"{chunk_num}/{total_chunks}"
    try:
        return process_chunk(client, model_name, chunk, chunk_num, total_chunks,
                             previous_entries=previous_entries, label=label,
                             previous_source=previous_source, marks=marks, part=depth > 0, **kwargs)
    except ChunkRejected as e:
        halves = split_in_half(chunk) if depth < MAX_SPLIT_DEPTH else None
        if not halves:
            print(f"Error: chunk {label} could not be turned into a script that matches its text ({e}). "
                  f"Its text goes into the script as NARRATOR lines; the run goes on.")
            return _unscripted_entries(chunk)
        print(f"  Chunk {label} was rejected ({e}); retrying it as two smaller parts.")
        first_marks = second_marks = None
        if marks is not None:
            cut = len("".join(halves[0].split()))
            first_marks, second_marks = marks[:cut], marks[cut:]
        first = generate_chunk_entries(client, model_name, halves[0], chunk_num, total_chunks,
                                       previous_entries=previous_entries, depth=depth + 1,
                                       label=f"{label}.1", previous_source=previous_source,
                                       marks=first_marks, **kwargs)
        # Unscripted text would show the LLM its dialogue as narration.
        scripted = [e for e in first if not e.get(_FAILED_MARK)]
        second = generate_chunk_entries(client, model_name, halves[1], chunk_num, total_chunks,
                                        previous_entries=(previous_entries or []) + scripted, depth=depth + 1,
                                        label=f"{label}.2", previous_source=halves[0],
                                        marks=second_marks, **kwargs)
        return first + second


def book_items(book_content, chunk_size, language):
    """A book in `language` as LLM text chunks and structure records, in reading order.

    Returns a list of ("text", chunk) and (kind, heading_or_None) tuples, where
    kind is book_structure.SCENE_BREAK or HEADING. Text chunks never span a
    scene break or heading.
    """
    items = []
    for kind, value in split_book(book_content, language):
        if kind == "text":
            items.extend(("text", chunk) for chunk in split_into_chunks(value, max_size=chunk_size))
        else:
            items.append((kind, value))
    return items


def chunk_marks(book_content, items, language):
    """For each text chunk of `items` (book_items of book_content in `language`), the script_check.book_marks
    of its non-space characters, judged in the book's paragraphs: split_into_chunks joins the
    sentences of a long block with spaces."""
    from script_check import book_marks

    if language == "English":
        # CLAUDE CODE: The whole book, as the speaker checks read it: a quotation can go on behind a scene break.
        every, marks = iter(book_marks(book_content, language)), []
        for line, kind, _ in structure_lines(book_content, language):
            of_line = list(itertools.islice(every, len("".join(line.split()))))
            marks += of_line if kind == "text" else []
    else:
        marks = [mark for kind, value in split_book(book_content, language) if kind == "text"
                 for mark in book_marks(value, language)]
    result, start = [], 0
    for kind, chunk in items:
        if kind == "text":
            end = start + len("".join(chunk.split()))
            result.append(marks[start:end])
            start = end
    return result


SCRIPT_PROGRESS_PATH = data_path("script_progress.json")


def _script_fingerprint(book_content, chunk_size, model_name, system_prompt, user_prompt_template,
                        sampling, character_guide, language):
    """Identify everything a script checkpoint depends on: the book, its chunking,
    the model, prompts, sampling settings, output format, reply check (with its language) and
    character guide."""
    from script_check import CHECK_VERSION

    payload = json.dumps({
        "format": SCRIPT_FORMAT_VERSION,
        "check": CHECK_VERSION,
        "language": language,
        "chunk_size": chunk_size,
        "model": model_name,
        "system_prompt": system_prompt,
        "user_prompt": user_prompt_template,
        "sampling": sampling,
        "guide": character_guide or [],
        "book": book_content,
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_script_progress(fingerprint):
    """Return (completed_items, entries, stats) from a matching checkpoint, else (0, [], None)."""
    if not os.path.exists(SCRIPT_PROGRESS_PATH):
        return 0, [], None
    try:
        with open(SCRIPT_PROGRESS_PATH, "r", encoding="utf-8") as f:
            progress = json.load(f)
    except (json.JSONDecodeError, ValueError, OSError) as e:
        print(f"Warning: ignoring unreadable script checkpoint ({e})")
        return 0, [], None
    if progress.get("fingerprint") != fingerprint:
        print("Ignoring script checkpoint made from a different book, model, prompt or settings.")
        return 0, [], None
    return (int(progress.get("completed_items", 0)), list(progress.get("entries", [])),
            {**new_stats(), **progress.get("stats", {})})


def _write_script_output(all_entries, book_content, language, source_chunks, narration):
    """Write annotated_script.json (with the source chunks its entries' "src" refers to, for
    the review, and the project's narration mode, see utils.read_narration), clear stale
    chunks.json and print the comparison of the script with the whole book."""
    output_path = data_path("annotated_script.json")
    # CLAUDE CODE: The mode changes together with the script, so a run that is refused or
    # fails leaves the old script its mode. First, since the app can have state.json open for a
    # moment: the old script then keeps its book passages too.
    save_narration(data_dir(), **narration)
    atomic_json_write({"chunks": source_chunks}, SCRIPT_SOURCES_PATH)
    atomic_json_write(all_entries, output_path)

    chunks_path = data_path("chunks.json")
    if os.path.exists(chunks_path):
        os.remove(chunks_path)
        print("Cleared old chunks.json")

    spoken = [e for e in all_entries if e.get("structure") != SCENE_BREAK]
    speakers = set(entry.get("speaker") or entry.get("type") or "UNKNOWN" for entry in spoken)
    breaks = sum(1 for e in all_entries if e.get("structure") == SCENE_BREAK)
    headings = sum(1 for e in all_entries if e.get("structure") == HEADING)
    print(f"\nGenerated {len(all_entries)} script entries ({headings} headings, {breaks} scene breaks)")
    print(f"Speakers found: {', '.join(sorted(speakers))}")
    print(text_integrity.report(book_content, all_entries, language))
    print(f"Output saved to: {output_path}")


def _unscripted_words(entries):
    from script_check import words
    return sum(len(words(e["text"])) for e in entries if e.get(_FAILED_MARK))


def script_items(client, model_name, items, fingerprint, character_guide, system_prompt,
                 user_prompt_template, sampling, language, marks=None):
    """Script the book's items (book_items) in reading order and return all entries,
    resuming from a matching checkpoint. The checkpoint is saved after every item, one that
    does not match is replaced only when a text chunk is done. `marks` is chunk_marks of
    the book.

    Parts of a chunk that stay rejected do not stop the run: their text becomes NARRATOR
    entries marked _FAILED_MARK, and a later run with the same checkpoint retries only the
    chunks that have them. A retry that leaves as many words of its chunk unscripted changes
    nothing. An LLM API error ends the run (exit 1), progress saved. Either way the run prints
    its "Validation stats" (STAT_NAMES).
    """
    total_chunks = sum(1 for kind, _ in items if kind == "text")
    completed_items, all_entries, stats = _load_script_progress(fingerprint)
    # A checkpoint of other settings, or an unreadable one, stays until a text chunk of this run is done.
    may_save = stats is not None or not os.path.exists(SCRIPT_PROGRESS_PATH)
    stats = stats or new_stats()
    retry = {e["src"] + 1 for e in all_entries if e.get(_FAILED_MARK)}
    if completed_items:
        print(f"Resuming from checkpoint: {completed_items}/{len(items)} parts already done "
              f"({len(all_entries)} entries)")
    if retry:
        print(f"Retrying the {len(retry)} chunk(s) a previous run could not script completely: "
              + ", ".join(map(str, sorted(retry))))

    def save_progress():
        """Save the checkpoint when may_save; returns whether it did."""
        if not may_save:
            return False
        stats["unscripted_chunks"] = len({e["src"] for e in all_entries if e.get(_FAILED_MARK)})
        atomic_json_write({
            "fingerprint": fingerprint,
            "total_items": len(items),
            "completed_items": completed_items,
            "entries": all_entries,
            "stats": stats,
        }, SCRIPT_PROGRESS_PATH)
        return True

    def print_stats():
        print(f"Validation stats: {json.dumps(stats)}")

    chunk_num = 0
    previous_source = None
    for i, (kind, value) in enumerate(items, 1):
        if kind == "text":
            chunk_num += 1
        retrying = kind == "text" and chunk_num in retry
        if i <= completed_items and not retrying:
            if kind == "text":
                previous_source = value
            continue

        if kind != "text":
            entries = [structure_entry(kind, value)]
        else:
            print(f"Processing chunk {chunk_num}/{total_chunks} ({len(value)} chars)...")
            # CLAUDE CODE: Each entry's "src" is the index of its text chunk in
            # script_sources.json, so the review can show the LLM the source passage.
            # Unscripted text would show the LLM its dialogue as narration.
            spoken = [e for e in all_entries if not is_structure(e) and not e.get(_FAILED_MARK)
                      and e.get("src", -1) < chunk_num - 1]
            accepted = new_stats()
            try:
                entries = generate_chunk_entries(
                    client, model_name, value, chunk_num, total_chunks,
                    previous_entries=spoken or None,
                    system_prompt=system_prompt,
                    user_prompt_template=user_prompt_template,
                    character_guide=character_guide,
                    previous_source=previous_source,
                    language=language,
                    **sampling,
                    stats=stats,
                    marks=marks[chunk_num - 1] if marks else None,
                    accepted=accepted,
                )
            except LLMCallError as e:
                saved = save_progress()
                print_stats()
                print(f"Error: the LLM API failed on chunk {chunk_num}/{total_chunks}: {e}. "
                      + ("Progress is saved; run Generate Script again to resume from this chunk." if saved else
                         "Nothing was saved; the earlier checkpoint, which cannot be used here, is kept."))
                sys.exit(1)
            complete = not any(e.get(_FAILED_MARK) for e in entries)
            if complete:
                for name, count in accepted.items():
                    stats[name] += count
            # CLAUDE CODE: Fixed per chunk so a misspelled label is not passed on to
            # later chunks through the "Characters in this book" roster.
            known_labels = {e.get("speaker") for e in all_entries if e.get("speaker")}
            known_labels.update(g["label"] for g in character_guide or [])
            for old, new in fix_mixed_script_speakers(entries, known_labels).items():
                print(f"  Fixed mixed-alphabet speaker label: {old!r} -> {new!r}")
            for old, new in guide_label_fixes(entries, character_guide).items():
                print(f"  Speaker label {old} -> {new} (character guide)")
            print(f"  Got {len(entries)} entries")
            for entry in entries:
                entry["src"] = chunk_num - 1
            previous_source = value

        if retrying:
            positions = [k for k, e in enumerate(all_entries) if e.get("src") == chunk_num - 1]
            earlier = all_entries[positions[0]:positions[-1] + 1]
            if not complete and _unscripted_words(earlier) <= _unscripted_words(entries):
                print("  The retry has no fewer words without a speaker; the lines of the earlier run stay.")
            else:
                all_entries[positions[0]:positions[-1] + 1] = entries
        else:
            all_entries.extend(entries)
        completed_items = max(completed_items, i)
        may_save = may_save or kind == "text"
        save_progress()
    print_stats()
    return all_entries


def run_single_speaker(book_content, speaker_name, instruct, language, chunk_size):
    """Bypass the LLM and emit one entry per text segment, all attributed
    to a single speaker. Used for first-person memoirs, non-fiction, etc.,
    where character detection is unnecessary."""
    speaker_name = get_speaker({"speaker": speaker_name}) or "Narrator"
    entries, source_chunks = [], []
    for kind, value in book_items(book_content, chunk_size, language):
        if kind == "text":
            entries.extend({"speaker": speaker_name, "text": segment, "instruct": instruct, "src": len(source_chunks)}
                           for segment in split_into_chunks(value, max_size=SINGLE_SPEAKER_MAX_CHARS))
            source_chunks.append(value)
        else:
            entries.append(structure_entry(kind, value, speaker=speaker_name))
    print(f"Split into {sum(1 for e in entries if not is_structure(e))} narration segments "
          f"at paragraph/sentence boundaries")

    if not any(e.get("text") for e in entries):
        print("Error: No script entries generated (input text is empty?)")
        sys.exit(1)

    _write_script_output(entries, book_content, language, source_chunks,
                         {"mode": "single", "narrator": speaker_name})
    if os.path.exists(SCRIPT_PROGRESS_PATH):
        os.remove(SCRIPT_PROGRESS_PATH)


def main():
    parser = argparse.ArgumentParser(description="Generate annotated audiobook script.")
    parser.add_argument("input_file_path", help="Path to the input text/markdown/EPUB text file.")
    parser.add_argument("--single-speaker", action="store_true",
                        help="Skip LLM and attribute the whole text to one speaker.")
    parser.add_argument("--speaker-name", default="Narrator",
                        help="Speaker name used in single-speaker mode (default: Narrator).")
    parser.add_argument("--instruct", default="Neutral narration.",
                        help="Voice direction used in single-speaker mode.")
    args = parser.parse_args()

    app_config_path = config_path()
    config = read_or_exit(config_store.effective, app_config_path)
    read_or_exit(read_json_object, data_path("state.json"))     # the script's narration mode is saved in it

    input_file_path = args.input_file_path
    print(f"Processing book from: {input_file_path}")

    if not os.path.exists(input_file_path):
        print(f"Error: Input file not found: {input_file_path}")
        sys.exit(1)

    book_content = read_book(input_file_path)

    print(f"Read {len(book_content)} characters")

    language = config["language"]
    if args.single_speaker:
        print(f"Single-speaker mode: attributing all narration to '{args.speaker_name}'")
        run_single_speaker(book_content, args.speaker_name, args.instruct, language,
                           config["generation"]["chunk_size"])
        return

    if not os.path.exists(app_config_path):
        print("Warning: config.json not found. Using defaults.")

    llm_config = config["llm"]
    base_url = llm_config["base_url"]
    api_key = llm_config["api_key"]
    model_name = llm_config["model_name"]

    system_prompt, user_prompt_template = read_or_exit(config_store.stage_prompts, config, default_prompts)

    # Load generation settings
    generation_config = config["generation"]
    chunk_size = generation_config["chunk_size"]
    sampling = {name: generation_config[name] for name in config_store.SAMPLING_SETTINGS}

    print(f"Connecting to: {base_url}")
    print(f"Using model: {model_name}")
    print(f"Chunk size: {chunk_size} chars, Max tokens: {sampling['max_tokens']}")
    if sampling["banned_tokens"]:
        print(f"Banned tokens: {sampling['banned_tokens']}")

    # Create OpenAI client with custom base URL
    client = OpenAI(
        base_url=base_url,
        api_key=api_key
    )

    # Split into chunks at natural boundaries; scene breaks and headings become
    # structure records that are not sent to the LLM.
    items = book_items(book_content, chunk_size, language)
    total_chunks = sum(1 for kind, _ in items if kind == "text")
    print(f"Split into {total_chunks} chunks at paragraph/sentence boundaries "
          f"and {len(items) - total_chunks} scene breaks/headings")

    character_guide = None
    guide_section_chars = generation_config["character_guide_section_chars"]
    if guide_section_chars > 0:
        from character_guide import GuideSectionFailed, build_character_guide
        try:
            character_guide = build_character_guide(
                client, model_name, source_id(input_file_path), book_content, split_into_chunks, clean_json_string,
                section_chars=guide_section_chars, max_tokens=sampling["max_tokens"],
                language=language,
            )
        except GuideSectionFailed as e:
            print(f"Error: {e}")
            sys.exit(1)
    else:
        print("Character guide is off (character_guide_section_chars = 0).")

    fingerprint = _script_fingerprint(book_content, chunk_size, model_name, system_prompt,
                                      user_prompt_template, sampling, character_guide, language)
    all_entries = script_items(client, model_name, items, fingerprint, character_guide,
                               system_prompt, user_prompt_template, sampling,
                               language, marks=chunk_marks(book_content, items, language))

    if not any(not is_structure(e) for e in all_entries):
        print("Error: No script entries generated")
        sys.exit(1)

    failed = sorted({e["src"] + 1 for e in all_entries if e.get(_FAILED_MARK)})
    script = [{**{k: v for k, v in e.items() if k != _FAILED_MARK}, "fallback": True} if e.get(_FAILED_MARK) else e
              for e in all_entries]
    _write_script_output(script, book_content, language, [value for kind, value in items if kind == "text"],
                         MULTI_VOICE)
    if failed:
        # The checkpoint stays, with the failed chunks marked, so the next run retries only them.
        print(f"\nPARTIAL SCRIPT: {len(failed)} of {total_chunks} chunks have parts that could not be turned into a "
              f"script that matches their text: chunk(s) {', '.join(map(str, failed))}. The text of these parts is "
              f"in the script as NARRATOR lines.")
        print("Run Generate Script again (same settings) to retry only these chunks. See logs/llm_responses.log "
              "for the rejected replies.")
        sys.exit(1)
    os.remove(SCRIPT_PROGRESS_PATH)


if __name__ == '__main__':
    main()
