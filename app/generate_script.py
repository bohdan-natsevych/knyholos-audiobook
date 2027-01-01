import os
import sys
import json
import re
import argparse
import hashlib
import itertools
from typing import NamedTuple
import config_store
import default_prompts
import failed_parts
import text_integrity
from openai import OpenAI
from book_structure import (HEADING, SCENE_BREAK, chapter_numerals, is_structure, split_book, structure_entry,
                            structure_lines)
from character_guide import guide_label_fixes, load_for
from jobs import stage_run
from paths import config_path, data_dir, data_path
from script_stages import SCRIPT_SOURCES
from speaker_checks import undecided_note
from speaker_names import label_text
from utils import (MULTI_VOICE, ProjectFileError, atomic_json_write, chat_request, clear_lines_or_exit,
                   fix_mixed_script_speakers, get_speaker, lines_lock, read_book, read_json_object, read_or_exit, save_narration,
                   source_id, without_thinking)

# Cap for single-speaker mode: entries at this size pass through
# group_into_chunks (MAX_CHUNK_CHARS=500) as-is without further splitting.
SINGLE_SPEAKER_MAX_CHARS = 500

_JSON_DECODER = json.JSONDecoder(strict=False)
_OPEN_FENCE_RE = re.compile(r'\A```[a-zA-Z0-9_-]*[ \t]*\r?\n')
_CLOSE_FENCE_RE = re.compile(r'\r?\n[ \t]*```\Z')
_CTRL_CHAR_RE = re.compile(r'[\x00-\x1f]')
_CONTROL_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
_REPAIR_STOP_RE = re.compile(r'[",}]')
_ARRAY_STOP_RE = re.compile(r'["\[\]{}]')
_OBJECT_STOP_RE = re.compile(r'["{}]')
_JSON_ARRAY_STARTS = '{"-0123456789tfn'


def _skip_ws(text, pos):
    """Index of the first non-JSON-whitespace character at or after `pos`."""
    n = len(text)
    while pos < n and text[pos] in ' \t\r\n':
        pos += 1
    return pos


def _scan_string_end(text, start):
    """Index right after the closing quote of the JSON string starting at `start`, or -1 if unclosed."""
    i = start + 1
    n = len(text)
    while i < n:
        q = text.find('"', i)
        if q == -1:
            return -1
        bs = q - 1
        while bs >= i and text[bs] == '\\':
            bs -= 1
        if (q - 1 - bs) % 2 == 0:
            return q + 1
        i = q + 1
    return -1


def _escape_control_chars(text):
    """Escape raw ASCII control characters inside double-quoted JSON strings."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        q = text.find('"', i)
        if q == -1:
            out.append(text[i:])
            break
        out.append(text[i:q])
        end = _scan_string_end(text, q)
        if end == -1:
            out.append(text[q:])
            break
        segment = text[q:end]
        if _CTRL_CHAR_RE.search(segment):
            segment = _CTRL_CHAR_RE.sub(
                lambda m: _CONTROL_ESCAPES.get(m.group(0), f"\\u{ord(m.group(0)):04x}"),
                segment,
            )
        out.append(segment)
        i = end
    return "".join(out)


def _repair_outside_strings(text):
    """Repair missing commas between objects and trailing commas strictly outside quoted strings."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        m = _REPAIR_STOP_RE.search(text, i)
        if m is None:
            out.append(text[i:])
            break
        pos = m.start()
        if pos > i:
            out.append(text[i:pos])
        ch = m.group(0)
        if ch == '"':
            end = _scan_string_end(text, pos)
            if end == -1:
                out.append(text[pos:])
                break
            out.append(text[pos:end])
            i = end
        elif ch == ',':
            j = _skip_ws(text, pos + 1)
            if j < n and text[j] in ']}':
                out.append(text[pos + 1:j])
            else:
                out.append(text[pos:j])
            i = j
        else:  # ch == '}'
            j = _skip_ws(text, pos + 1)
            if j < n and text[j] == '{':
                out.append('},')
                out.append(text[pos + 1:j])
            else:
                out.append(text[pos:j])
            i = j
    return "".join(out)


def _scan_array_span(text, start):
    """Scan a JSON array from `start` (`text[start] == '['`) with string-awareness.

    Returns `(end, closed, has_object, scanned)`:
    - Balanced array: `(end, True, has_object, end - start)`
    - Unclosed array: `(last_obj_end, False, last_obj_end != -1, len(text) - start)`
    """
    n = len(text)
    bracket_count = 0
    brace_depth = 0
    has_object = False
    last_obj_end = -1
    i = start
    while i < n:
        m = _ARRAY_STOP_RE.search(text, i)
        if m is None:
            return last_obj_end, False, last_obj_end != -1, n - start
        pos = m.start()
        ch = m.group(0)
        if ch == '"':
            str_end = _scan_string_end(text, pos)
            if str_end == -1:
                return last_obj_end, False, last_obj_end != -1, n - start
            i = str_end
            continue
        if ch == '[':
            bracket_count += 1
        elif ch == ']':
            bracket_count -= 1
            if bracket_count == 0:
                return pos + 1, True, has_object, (pos + 1) - start
        elif ch == '{':
            if bracket_count == 1:
                brace_depth += 1
        else:  # ch == '}'
            if bracket_count == 1 and brace_depth > 0:
                brace_depth -= 1
                if brace_depth == 0:
                    has_object = True
                    last_obj_end = pos + 1
        i = pos + 1
    return last_obj_end, False, last_obj_end != -1, n - start


def _scan_object_span(text, start):
    """Index right after the matching `}` of `{...}` at `start`, or `-1`, plus chars scanned."""
    n = len(text)
    depth = 0
    i = start
    while i < n:
        m = _OBJECT_STOP_RE.search(text, i)
        if m is None:
            return -1, n - start
        pos = m.start()
        ch = m.group(0)
        if ch == '"':
            str_end = _scan_string_end(text, pos)
            if str_end == -1:
                return -1, n - start
            i = str_end
            continue
        if ch == '{':
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return pos + 1, (pos + 1) - start
        i = pos + 1
    return -1, n - start


def _unwrap_outer_fence(text):
    """Strip a single outer markdown code fence wrapping the reply without touching backticks in JSON strings."""
    stripped = text.strip()
    m = _OPEN_FENCE_RE.match(stripped)
    if not m:
        return stripped
    inner = _CLOSE_FENCE_RE.sub("", stripped[m.end():])
    return inner.strip()


def _filter_entries(lst, *, warn=True):
    """Keep only dict entries; LLMs sometimes emit bare strings in the array."""
    filtered = [e for e in lst if isinstance(e, dict)]
    if warn and filtered and len(filtered) < len(lst):
        print(f"  Warning: Dropped {len(lst) - len(filtered)} non-object entries from LLM JSON array")
    return filtered if filtered else None


def _decode_dict_list(json_text, *, warn=True):
    """Decode `json_text` as a JSON list containing at least one dict, or None."""
    try:
        result = _JSON_DECODER.decode(json_text)
    except (json.JSONDecodeError, RecursionError):
        return None
    if isinstance(result, list):
        return _filter_entries(result, warn=warn)
    return None


def _dump_json_array(objs):
    """Serialize salvaged dict entries into a JSON array string, or None on RecursionError."""
    if not objs:
        return None
    try:
        return json.dumps(objs, ensure_ascii=False)
    except RecursionError:
        return None


def _extract_bare_objects_json(text):
    """Wrap bare top-level JSON objects (when the model omitted `[` `]`) into a JSON array string."""
    return _dump_json_array(salvage_json_entries(text))


def clean_json_string(text):
    """The JSON array of an LLM's reply, or None. Of an array that is not closed only the complete entries are
    returned."""
    text = _unwrap_outer_fence(without_thinking(text or ""))
    if '{' not in text or '}' not in text:
        return None

    # CLAUDE CODE: Models sometimes return the entries without the surrounding [ ].
    tried_bare = False
    if text.startswith('{'):
        k_obj = _skip_ws(text, 1)
        if k_obj < len(text) and text[k_obj] == '"':
            tried_bare = True
            bare = _extract_bare_objects_json(text)
            if bare:
                return bare

    n = len(text)
    max_scan = max(n * 4, 65536)
    scanned_total = 0
    best_fallback = None
    best_fallback_score = (-1, -1)

    pos = text.find('[')
    while pos != -1:
        k = _skip_ws(text, pos + 1)
        if k >= n or text[k] not in _JSON_ARRAY_STARTS:
            pos = text.find('[', pos + 1)
            continue
        if text[k] == '{':
            k2 = _skip_ws(text, k + 1)
            if k2 >= n or text[k2] != '"':
                pos = text.find('[', pos + 1)
                continue
        if scanned_total >= max_scan:
            break
        end, closed, has_object, scanned = _scan_array_span(text, pos)
        scanned_total += scanned
        if not has_object:
            next_start = end if (closed and '[' not in text[pos + 1:end]) else pos + 1
            pos = text.find('[', next_start)
            continue
        raw_candidate = text[pos:end] if closed else text[pos:end] + ']'
        candidate = _escape_control_chars(raw_candidate)
        if _decode_dict_list(candidate, warn=False) is not None:
            return candidate
        repaired = _repair_outside_strings(candidate)
        if repaired != candidate and _decode_dict_list(repaired, warn=False) is not None:
            return candidate
        score = (text[k] == '{', closed)
        if score > best_fallback_score:
            best_fallback = raw_candidate
            best_fallback_score = score
        pos = text.find('[', pos + 1)

    if best_fallback:
        salvaged = _dump_json_array(salvage_json_entries(best_fallback))
        if salvaged:
            return salvaged

    return None if (tried_bare or best_fallback == text) else _extract_bare_objects_json(text)


def repair_json_array(json_text):
    """Attempt to repair common JSON array issues from LLM output."""
    if not json_text:
        return None

    # Try parsing as-is first (strict=False tolerates raw control chars if called directly).
    entries = _decode_dict_list(json_text)
    if entries is not None:
        return entries

    # Add missing commas between objects and strip trailing commas strictly outside quoted strings.
    fixed = _repair_outside_strings(json_text)
    if fixed != json_text:
        entries = _decode_dict_list(fixed)
        if entries is not None:
            return entries

    # Close an unclosed array after its last complete top-level object.
    stripped = json_text.lstrip()
    if stripped.startswith('['):
        end, closed, has_object, _ = _scan_array_span(stripped, 0)
        if not closed and has_object:
            truncated = _repair_outside_strings(stripped[:end] + ']')
            entries = _decode_dict_list(truncated)
            if entries is not None:
                return entries

    return salvage_json_entries(json_text)


def salvage_json_entries(json_text):
    """Last resort: extract individual valid JSON objects with string-aware scanning."""
    if not json_text or '{' not in json_text or '}' not in json_text:
        return None
    entries = []
    n = len(json_text)
    last_rbrace = json_text.rfind('}')
    max_failed_scan = max(n * 4, 65536)
    failed_scanned = 0
    pos = json_text.find('{')
    while pos != -1 and pos < last_rbrace:
        k = _skip_ws(json_text, pos + 1)
        if k >= n or json_text[k] != '"':
            pos = json_text.find('{', pos + 1)
            continue
        if failed_scanned >= max_failed_scan:
            break
        obj_end, scanned = _scan_object_span(json_text, pos)
        if obj_end == -1:
            failed_scanned += scanned
            pos = json_text.find('{', pos + 1)
            continue
        segment = json_text[pos:obj_end]
        obj = None
        try:
            obj = _JSON_DECODER.decode(segment)
        except RecursionError:
            failed_scanned += max(4096, n // 2)
        except json.JSONDecodeError:
            repaired = _repair_outside_strings(segment)
            if repaired != segment:
                try:
                    obj = _JSON_DECODER.decode(repaired)
                except RecursionError:
                    failed_scanned += max(4096, n // 2)
                except json.JSONDecodeError:
                    pass
        if isinstance(obj, dict):
            entries.append(obj)
            pos = json_text.find('{', obj_end)
        else:
            failed_scanned += scanned
            pos = json_text.find('{', pos + 1)
    return entries if entries else None


_BLANK_LINES = re.compile(r'\n\s*\n')     # between two blocks of the book


def split_into_chunks(text, max_size):
    """Split text into chunks of at most max_size characters at paragraph/sentence boundaries. A block without
    blank lines that is longer is split between sentences and keeps its own whitespace: single line breaks can be
    the book's paragraphs. Only a sentence longer than max_size makes a longer chunk."""
    paragraphs = _BLANK_LINES.split(text)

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
                # The sentences, and at the odd places the whitespace between them.
                parts = re.split(r'((?<=[.!?])\s+)', para)
                for space, sentence in zip(["", *parts[1::2]], parts[::2]):
                    if len(current_chunk) + len(space) + len(sentence) > max_size:
                        if current_chunk:
                            chunks.append(current_chunk.strip())
                        current_chunk = sentence
                    else:
                        current_chunk += space + sentence if current_chunk else sentence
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
SCRIPT_FORMAT_VERSION = "script-v7"
# CLAUDE CODE: Source text before a chunk (and, for a failed part of one, behind it) that the LLM
# sees as context, so a dialogue that crosses the boundary keeps its speakers.
PREVIOUS_SOURCE_CHARS = 800
SCRIPT_SOURCES_PATH = data_path(SCRIPT_SOURCES)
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


def _source_head(text, max_chars=PREVIOUS_SOURCE_CHARS):
    """The first paragraphs of `text` within max_chars (cut at a sentence end if needed)."""
    text = text.strip()
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    for sep in ("\n\n", "\n", ". ", " "):
        cut = head.rfind(sep)
        if cut != -1:
            return head[:cut + 1].strip()
    return head


def _build_user_prompt(usr_template, chunk, chunk_num, total_chunks, previous_entries, character_guide,
                       previous_source=None, next_source=None):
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

    if chunk_num == 1 and not previous_source:
        context_parts.append("(Beginning of text)")
    elif chunk_num == total_chunks and not next_source:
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
    if next_source:
        context_parts.append(
            "\nSOURCE TEXT JUST AFTER THIS PART (context only, never include it in your output). Use it to tell "
            "who is speaking when the dialogue goes on behind this part:\n" + _source_head(next_source))

    return usr_template.format(context="\n".join(context_parts), chunk=chunk)


def parse_script_reply(text):
    """Entries from an LLM reply, their speakers as label_text has them, or None if no JSON array can
    be read from it."""
    json_text = clean_json_string(text or "")
    if not json_text:
        return None
    entries = repair_json_array(json_text)
    for entry in entries or []:
        if isinstance(entry.get("speaker"), str):
            entry["speaker"] = label_text(entry["speaker"])
    return entries


def process_chunk(client, model_name, chunk, chunk_num, total_chunks, previous_entries=None, max_retries=2,
                  system_prompt=None, user_prompt_template=None, character_guide=None, label=None,
                  previous_source=None, next_source=None, *, language, max_tokens, temperature, top_p, top_k, min_p,
                  presence_penalty, banned_tokens, stats=None, marks=None, part=False, accepted=None):
    """Return script entries for `chunk` that have every word of it (script_check.text_problems,
    `language` = the `language` setting). `stats` (new_stats) counts the replies. `marks`
    are the chunk's (chunk_marks). `part` says `chunk` is a part of a book chunk. `accepted`
    (new_stats) gets the restored runs and repaired words of an accepted reply: they count
    only when its entries are kept.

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
                                     previous_source, next_source)
    label = label or f"{chunk_num}/{total_chunks}"

    last_problems = []
    rejected_reply = None
    for attempt in range(max_retries + 1):
        if attempt:
            stats["retries"] += 1
        try:
            response = client.chat.completions.create(**chat_request(
                client,
                model=model_name,
                messages=attempt_messages(sys_prompt, user_prompt, rejected_reply, last_problems),
                temperature=temperature,
                top_p=top_p,
                presence_penalty=presence_penalty,
                max_tokens=max_tokens,
                extra_body={
                    k: v for k, v in {
                        "top_k": top_k if top_k else None,
                        "min_p": min_p if min_p else None,
                        "banned_tokens": banned_tokens if banned_tokens else None,
                    }.items() if v is not None
                }
            ))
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
                           depth=0, label=None, previous_source=None, next_source=None, marks=None, part=False,
                           **kwargs):
    """process_chunk, retrying a rejected chunk as two smaller halves (recursively). The smallest
    parts that are still rejected are _unscripted_entries."""
    label = label or f"{chunk_num}/{total_chunks}"
    try:
        return process_chunk(client, model_name, chunk, chunk_num, total_chunks,
                             previous_entries=previous_entries, label=label,
                             previous_source=previous_source, next_source=next_source, marks=marks,
                             part=part or depth > 0, **kwargs)
    except ChunkRejected as e:
        halves = split_in_half(chunk) if depth < MAX_SPLIT_DEPTH else None
        if not halves:
            print(f"Error: chunk {label} could not be turned into a script that matches its text ({e}). "
                  f"Its text goes into the script as NARRATOR lines; the run goes on.")
            return _unscripted_entries(chunk)
        print(f"  Chunk {label} was rejected ({e}); retrying it as two smaller parts.")
        behind_first = None if next_source is None else "\n\n".join([halves[1], next_source]).strip()
        first_marks = second_marks = None
        if marks is not None:
            cut = len("".join(halves[0].split()))
            first_marks, second_marks = marks[:cut], marks[cut:]
        first = generate_chunk_entries(client, model_name, halves[0], chunk_num, total_chunks,
                                       previous_entries=previous_entries, depth=depth + 1,
                                       label=f"{label}.1", previous_source=previous_source,
                                       next_source=behind_first, marks=first_marks, **kwargs)
        # Unscripted text would show the LLM its dialogue as narration.
        scripted = [e for e in first if not e.get(_FAILED_MARK)]
        second = generate_chunk_entries(client, model_name, halves[1], chunk_num, total_chunks,
                                        previous_entries=(previous_entries or []) + scripted, depth=depth + 1,
                                        label=f"{label}.2", previous_source=halves[0],
                                        next_source=next_source, marks=second_marks, **kwargs)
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
    of its non-space characters, judged in the book's paragraphs: a chunk can start or end inside one."""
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


SCRIPT_PROGRESS_PATH = data_path(failed_parts.CHECKPOINT)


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
    """Return (completed_items, entries, stats) from the matching checkpoint of an unfinished script,
    else (0, [], None)."""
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
    if progress.get("script_written"):
        return 0, [], None
    return (int(progress.get("completed_items", 0)), list(progress.get("entries", [])),
            {**new_stats(), **progress.get("stats", {})})


def _write_script_output(all_entries, book_content, language, source_chunks, narration, book_id):
    """Write annotated_script.json (with the source chunks its entries' "src" refers to, for
    the review, the source_id of its book, and the project's narration mode, see utils.read_narration), clear stale
    chunks.json and print the comparison of the script with the whole book."""
    output_path = data_path("annotated_script.json")
    chunks_path = data_path("chunks.json")
    with lines_lock(chunks_path):
        # CLAUDE CODE: The old lines go first, since the app can have chunks.json open for a moment: a run that ends
        # here leaves the old script with its lines. The mode changes together with the script, so a run that is
        # refused or fails leaves the old script its mode; before the book passages, since the app can have
        # state.json open for a moment too.
        clear_lines_or_exit(chunks_path)
        save_narration(data_dir(), **narration)
        atomic_json_write({"language": language, "source_id": book_id, "chunks": source_chunks}, SCRIPT_SOURCES_PATH)
        atomic_json_write(all_entries, output_path)

    spoken = [e for e in all_entries if e.get("structure") != SCENE_BREAK]
    speakers = set(entry.get("speaker") or entry.get("type") or "UNKNOWN" for entry in spoken)
    breaks = sum(1 for e in all_entries if e.get("structure") == SCENE_BREAK)
    headings = sum(1 for e in all_entries if e.get("structure") == HEADING)
    print(f"\nGenerated {len(all_entries)} script entries ({headings} headings, {breaks} scene breaks)")
    print(f"Speakers found: {', '.join(sorted(speakers))}")
    print(text_integrity.report(book_content, all_entries, language))
    print(f"Output saved to: {output_path}")


def _book_spans(entries, before, after, chunks, language):
    """[(chunk, start, end)]: the characters of the book's text `chunks` that `entries`, a part of the script
    between `before` and `after`, were made from. None unless the entries have exactly the words there."""
    from script_check import _CLOSING_PUNCTUATION, locate_in_chunks, text_problems, word_spans, words

    located = locate_in_chunks(entries, chunks, before, after, language=language)
    if not located or text_problems(located.source[located.start:located.end], entries, language):
        return None
    source, spans = located.source, word_spans(located.source)

    def border(left, right):
        """Where the text is parted between a word that ends at `left` and the next one, which starts at
        `right`: at a line break, else behind the punctuation that ends the first."""
        gap = source[left:right]
        return left + (gap.index("\n") if "\n" in gap else len(gap) - len(gap.lstrip(_CLOSING_PUNCTUATION)))
    ends = [end for _, end in spans if end <= located.start]
    starts = [start for start, _ in spans if start >= located.end]
    first = border(ends[-1], located.start) if ends else 0
    last = border(located.end, starts[0]) if starts else len(source)
    found, position = [], 0
    for k in range(located.chunk, len(chunks)):
        start, end = max(first - position, 0), min(last - position, len(chunks[k]))
        if start < end and words(chunks[k][start:end]):
            found.append((k, start, end))
        position += len(chunks[k]) + len("\n\n")
    return found


class _Scripter:
    """Asks the LLM for the script of the text `chunks` of a book in `language`. `marks` is chunk_marks of the
    book; `stats` (new_stats) counts the replies; `settings` are the prompts and the sampling of process_chunk."""

    def __init__(self, client, model_name, chunks, marks, character_guide, language, stats, **settings):
        self.client, self.model_name, self.chunks, self.marks = client, model_name, chunks, marks
        self.character_guide, self.language, self.stats, self.settings = character_guide, language, stats, settings

    def _ask(self, k, before, lines, accepted, span=None):
        """The entries of chunk `k`, or of its characters `span` (start, end), a failed part: the LLM gets the
        text behind that too. `before` are the lines before it, `lines` those of the whole script; `accepted`
        see process_chunk."""
        chunk = self.chunks[k]
        start, end = span or (0, len(chunk))
        text, marks = chunk[start:end].strip(), None
        if self.marks:
            first = len("".join(chunk[:start].split()))
            marks = self.marks[k][first:first + len("".join(text.split()))]
        # Unscripted text would show the LLM its dialogue as narration.
        spoken = [line for line in before if not is_structure(line) and not line.get("heading")
                  and not line.get(_FAILED_MARK) and not text_integrity.lost_its_speaker(line)]
        entries = generate_chunk_entries(
            self.client, self.model_name, text, k + 1, len(self.chunks), previous_entries=spoken or None,
            character_guide=self.character_guide, language=self.language, marks=marks, part=span is not None,
            previous_source="\n\n".join([*self.chunks[:k][-1:], chunk[:start]]),
            next_source="\n\n".join([chunk[end:], *self.chunks[k + 1:k + 2]]).strip() if span else None,
            stats=self.stats, accepted=accepted, **self.settings)
        # CLAUDE CODE: Fixed per chunk so a misspelled label is not passed on to
        # later chunks through the "Characters in this book" roster.
        known_labels = {line["speaker"] for line in lines if line.get("speaker")}
        known_labels.update(g["label"] for g in self.character_guide or [])
        for old, new in fix_mixed_script_speakers(entries, known_labels).items():
            print(f"  Fixed mixed-alphabet speaker label: {old!r} -> {new!r}")
        for old, new in guide_label_fixes(entries, self.character_guide).items():
            print(f"  Speaker label {old} -> {new} (character guide)")
        print(f"  Got {len(entries)} entries")
        # CLAUDE CODE: Each entry's "src" is the index of its text chunk in
        # script_sources.json, so the review can show the LLM the source passage.
        for entry in entries:
            entry["src"] = k
        return entries

    def _count(self, accepted):
        for name, count in accepted.items():
            self.stats[name] += count

    def script(self, k, before):
        """The entries of chunk `k`; `before` are those of the chunks before it."""
        accepted = new_stats()
        entries = self._ask(k, before, before, accepted)
        self._count(accepted)
        return entries

    def retry(self, part, around, before, lines):
        """(the entries that replace `part`, consecutive entries without their speaker; why some of its text still
        has none, or None). The first is None when nothing changes: a retry has to leave fewer words without a
        speaker. `around` are the script's entries (before, behind) the part, `before` and `lines` see _ask."""
        from script_check import words

        spans = _book_spans(part, *around, self.chunks, self.language)
        if spans is None:
            return None, "its text is not in the book as it stands in the script"
        entries, accepted = [], new_stats()
        for k, *span in spans:
            entries += self._ask(k, before + entries, lines + entries, accepted, span)
        left = [e for e in entries if e.get(_FAILED_MARK)]
        if sum(len(words(e["text"])) for e in left) >= sum(len(words(e["text"])) for e in part):
            return None, "the LLM's replies did not match the text again"
        self._count(accepted)
        return entries, f"{len(left)} line(s) of it still have no speaker" if left else None


def script_items(client, model_name, items, fingerprint, character_guide, system_prompt,
                 user_prompt_template, sampling, language, marks=None):
    """Script the book's items (book_items) in reading order and return all entries,
    resuming from a matching checkpoint. The checkpoint is saved after every item, one that
    does not match is replaced only when a text chunk is done. `marks` is chunk_marks of
    the book.

    Parts of a chunk that stay rejected do not stop the run: their text becomes NARRATOR
    entries marked _FAILED_MARK, and a later run with the same checkpoint retries only these
    parts (_Scripter.retry). An LLM API error ends the run (exit 1), progress saved. Either way
    the run prints its "Validation stats" (STAT_NAMES).
    """
    chunks = [value for kind, value in items if kind == "text"]
    completed_items, all_entries, stats = _load_script_progress(fingerprint)
    # A checkpoint of other settings, or an unreadable one, stays until a text chunk of this run is done.
    may_save = stats is not None or not os.path.exists(SCRIPT_PROGRESS_PATH)
    stats = stats or new_stats()
    scripter = _Scripter(client, model_name, chunks, marks, character_guide, language, stats,
                         system_prompt=system_prompt, user_prompt_template=user_prompt_template, **sampling)
    if completed_items:
        print(f"Resuming from checkpoint: {completed_items}/{len(items)} parts already done "
              f"({len(all_entries)} entries)")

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

    chunk_num = 0
    try:
        failed = failed_parts.groups(all_entries, lambda e: e.get(_FAILED_MARK))
        if failed:
            print(f"Retrying the {len(failed)} part(s) a previous run could not script")
        moved = 0
        for first, end in failed:
            first, end = first + moved, end + moved
            part, before, behind = all_entries[first:end], all_entries[:first], all_entries[end:]
            chunk_num = part[0]["src"] + 1
            print(f"Retrying a part of chunk {chunk_num}/{len(chunks)}: {failed_parts.quoted(part)}")
            entries, left = scripter.retry(part, (before, behind), before, all_entries)
            if left:
                print(f"  {left}")
            if entries:
                all_entries[first:end] = entries
                moved += len(entries) - len(part)
            save_progress()

        chunk_num = sum(1 for kind, _ in items[:completed_items] if kind == "text")
        numerals = chapter_numerals(items)
        for n, (kind, value) in enumerate(items[completed_items:], completed_items):
            if kind == "text":
                chunk_num += 1
                print(f"Processing chunk {chunk_num}/{len(chunks)} ({len(value)} chars)...")
                all_entries += scripter.script(chunk_num - 1, all_entries)
                may_save = True
            else:
                all_entries.append(structure_entry(kind, value, chapter_numeral=n in numerals))
            completed_items += 1
            save_progress()
    except LLMCallError as e:
        saved = save_progress()
        print(f"Validation stats: {json.dumps(stats)}")
        print(f"Error: the LLM API failed on chunk {chunk_num}/{len(chunks)}: {e}. "
              + ("Progress is saved; run Generate Script again to resume from this chunk." if saved else
                 "Nothing was saved; the earlier checkpoint, which cannot be used here, is kept."))
        sys.exit(1)
    print(f"Validation stats: {json.dumps(stats)}")
    return all_entries


def _as_script(entries):
    """Entries as the script has them: with "fallback" for _FAILED_MARK."""
    return [{**{k: v for k, v in e.items() if k != _FAILED_MARK}, "fallback": True} if e.get(_FAILED_MARK) else e
            for e in entries]


class _Failed(NamedTuple):
    """The failed parts of the finished script of a book, for a retry with some settings (_find_failed)."""
    same_settings: bool     # whether the script was written with these settings and this guide
    guide: list             # the character guide that the retry has
    script: list
    rows: list              # the Editor's
    parts: list             # those to ask for, and
    kept: list              # the rows without their speakers that stay: both as failed_parts.find returns them


def _find_failed(root_dir, config, book_path):
    """The _Failed of the project `root_dir` with these settings (effective), without any lines when its last script
    has no failed parts or is of another book. The app's count of the lines and the retry both use it, so they agree.
    The guide is the saved one: a retry never builds one, which would not be the guide of the script. Raises
    ProjectFileError for a file that cannot be used."""
    generation, book_id = config["generation"], source_id(book_path)
    guide = load_for(root_dir, book_id, generation["character_guide_section_chars"] > 0)
    try:
        book = read_book(book_path)
    except ValueError as e:
        raise ProjectFileError(book_path, str(e)) from e
    fingerprint = _script_fingerprint(book, generation["chunk_size"], config["llm"]["model_name"],
                                      *config_store.stage_prompts(config, default_prompts, log=False),
                                      _sampling(config), guide, config["language"])
    checkpoint = failed_parts.finished_checkpoint(os.path.join(root_dir, failed_parts.CHECKPOINT)) or {}
    same_settings = checkpoint.get("fingerprint") == fingerprint
    if not (same_settings or checkpoint.get("source_id") == book_id):
        return _Failed(False, guide, [], [], [], [])
    script, rows = failed_parts.script_and_rows(root_dir)
    return _Failed(same_settings, guide, script, rows, *failed_parts.find(script, rows))


def failed_lines(root_dir: str, config: dict, book_path: str) -> tuple[int, int, int]:
    """(how many lines without their speakers a retry in the project `root_dir` with these settings (effective)
    asks the LLM for, how many it leaves as they are, how many it would ask for with the settings and the guide
    that the script was written with); the first two are 0 with other ones, else the last. Raises ProjectFileError
    for a file that cannot be used."""
    failed = _find_failed(root_dir, config, book_path)
    asked = sum(part.rows[1] - part.rows[0] if part.rows else
                len(failed_parts.cut(failed.script[slice(*part.entries)], *part.chars)) for part in failed.parts)
    if not failed.same_settings:
        return 0, 0, asked
    return asked, sum(end - first for first, end, _ in failed.kept), 0


def _sampling(config):
    return {name: config["generation"][name] for name in config_store.SAMPLING_SETTINGS}


def retry_finished_script(client, model_name, failed, chunks, marks, system_prompt, user_prompt_template, sampling,
                          language):
    """Ask the LLM again for the parts of the finished script that have no speakers; `failed` is what
    _find_failed returned. The answers go into the checkpoint only: the app puts them into the script and the
    Editor's rows (failed_parts), which nothing else here changes. Exits with 1 when parts are left."""
    checkpoint = {k: v for k, v in failed_parts.finished_checkpoint(SCRIPT_PROGRESS_PATH).items()
                  if k not in ("script", "retried")}
    stats, results = {**new_stats(), **checkpoint["stats"]}, []
    _, guide, script, rows, parts, kept = failed
    scripter = _Scripter(client, model_name, chunks, marks, guide, language, stats,
                         system_prompt=system_prompt, user_prompt_template=user_prompt_template, **sampling)
    print(f"\nThe script is finished, but {len(parts) + len(kept)} part(s) of it have lost their speakers. "
          f"Asking the LLM again for {len(parts)} of them; every other line stays as it is.")
    not_done = [f"{failed_parts.place(rows, first, end)}: {why}" for first, end, why in kept]
    lines, moved = list(rows or script), 0
    for number, part in enumerate(parts, 1):
        run = script[slice(*part.entries)]
        old = failed_parts.cut(run, *part.chars)
        place = (failed_parts.place(rows, *part.rows) if rows else
                 f"part of chunk {old[0].get('src', -1) + 1} ({failed_parts.quoted(old)})")
        print(f"Part {number}/{len(parts)}: {place}")
        around = (script[:part.entries[0]] + failed_parts.cut(run, 0, part.chars[0]),
                  failed_parts.cut(run, part.chars[1]) + script[part.entries[1]:])
        first, end = (position + moved for position in part.rows or part.entries)
        try:
            entries, left = scripter.retry(old, around, lines[:first], lines)
        except LLMCallError as e:
            print(f"Validation stats: {json.dumps(stats)}")
            print(f"Error: the LLM API failed on {place}: {e}. The parts before it are done; retry the others with "
                  "Generate Script (same settings).")
            sys.exit(1)
        if left:
            not_done.append(f"{place}: {left}")
        if entries:
            lines[first:end] = entries
            moved += len(entries) - (end - first)
            results.append(failed_parts.result(part, rows, _as_script(entries)))
        stats["unscripted_chunks"] = len({e["src"] for e in failed_parts.put_into_script(script, results)
                                          if text_integrity.lost_its_speaker(e)})
        atomic_json_write({**checkpoint, "stats": stats,
                           **({"script": failed_parts.digest(script), "retried": results} if results else {})},
                          SCRIPT_PROGRESS_PATH)
    print(f"Validation stats: {json.dumps(stats)}")
    if not_done:
        print(f"\nPARTIAL SCRIPT: {len(not_done)} part(s) are left without speakers:")
        for line in not_done:
            print(f"  {line}")
        print("Give these lines their speakers in the Editor or mark Speaker is fine, or retry those that a reply "
              "was rejected for with Generate Script (same settings). See logs/llm_responses.log for the rejected "
              "replies.")
        sys.exit(1)


def run_single_speaker(book_content, speaker_name, instruct, language, chunk_size, book_id):
    """Bypass the LLM and emit one entry per text segment, all attributed
    to a single speaker. Used for first-person memoirs, non-fiction, etc.,
    where character detection is unnecessary."""
    speaker_name = get_speaker({"speaker": speaker_name}) or "Narrator"
    entries, source_chunks = [], []
    items = book_items(book_content, chunk_size, language)
    numerals = chapter_numerals(items)
    for n, (kind, value) in enumerate(items):
        if kind == "text":
            # CLAUDE CODE: The lines go to the TTS as they are: no line breaks or indents of the file inside a block.
            spoken = "\n\n".join(" ".join(block.split()) for block in _BLANK_LINES.split(value))
            entries.extend({"speaker": speaker_name, "text": segment, "instruct": instruct, "src": len(source_chunks)}
                           for segment in split_into_chunks(spoken, max_size=SINGLE_SPEAKER_MAX_CHARS))
            source_chunks.append(value)
        else:
            entries.append(structure_entry(kind, value, speaker=speaker_name, chapter_numeral=n in numerals))
    print(f"Split into {sum(1 for e in entries if not is_structure(e))} narration segments "
          f"at paragraph/sentence boundaries")

    if not any(e.get("text") for e in entries):
        print("Error: No script entries generated (input text is empty?)")
        sys.exit(1)

    _write_script_output(entries, book_content, language, source_chunks,
                         {"mode": "single", "narrator": speaker_name}, book_id)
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
    parser.add_argument("--only-failed", action="store_true",
                        help="Ask the LLM only for the failed parts of the finished script instead of writing a new "
                             "script; exit with 1 when there are none.")
    args = parser.parse_args()

    app_config_path = config_path()
    config = read_or_exit(config_store.effective, app_config_path)
    read_or_exit(read_json_object, data_path("state.json"))     # the script's narration mode is saved in it

    input_file_path = args.input_file_path
    print(f"Processing book from: {input_file_path}")

    if not os.path.exists(input_file_path):
        print(f"Error: Input file not found: {input_file_path}")
        sys.exit(1)

    book_content, book_id = read_book(input_file_path), source_id(input_file_path)

    print(f"Read {len(book_content)} characters")

    language = config["language"]
    if args.single_speaker:
        print(f"Single-speaker mode: attributing all narration to '{args.speaker_name}'")
        run_single_speaker(book_content, args.speaker_name, args.instruct, language,
                           config["generation"]["chunk_size"], book_id)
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
    sampling = _sampling(config)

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

    if note := undecided_note(book_content, language):
        print(note)

    # Split into chunks at natural boundaries; scene breaks and headings become
    # structure records that are not sent to the LLM.
    items = book_items(book_content, chunk_size, language)
    chunks = [value for kind, value in items if kind == "text"]
    print(f"Split into {len(chunks)} chunks at paragraph/sentence boundaries "
          f"and {len(items) - len(chunks)} scene breaks/headings")
    marks = chunk_marks(book_content, items, language)

    if args.only_failed:
        failed = read_or_exit(_find_failed, data_dir(), config, input_file_path)
        if not (failed.same_settings and (failed.parts or failed.kept)):
            print("Error: the script has no failed parts that can be asked for alone: none are left, or the book, the "
                  "settings or the character guide are no longer those it was written with. It stays as it is.")
            sys.exit(1)
        print(f"Using the character guide of the script ({len(failed.guide)} characters)." if failed.guide else
              "The script was written without a character guide.")
        retry_finished_script(client, model_name, failed, chunks, marks, system_prompt, user_prompt_template,
                              sampling, language)
        return

    character_guide = None
    guide_section_chars = generation_config["character_guide_section_chars"]
    if guide_section_chars > 0:
        from character_guide import GuideSectionFailed, build_character_guide
        try:
            character_guide = build_character_guide(
                client, model_name, book_id, book_content, split_into_chunks,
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
                               system_prompt, user_prompt_template, sampling, language, marks=marks)

    if not any(not is_structure(e) for e in all_entries):
        print("Error: No script entries generated")
        sys.exit(1)

    failed = sorted({e["src"] + 1 for e in all_entries if e.get(_FAILED_MARK)})
    _write_script_output(_as_script(all_entries), book_content, language, chunks, MULTI_VOICE, book_id)
    if failed:
        # CLAUDE CODE: Only now, since the entries are nowhere else before. After a stop in between, the next
        # run asks for the failed parts of these entries and writes the script again.
        stats = _load_script_progress(fingerprint)[2]
        atomic_json_write({"fingerprint": fingerprint, "source_id": book_id, "script_written": True,
                           "stats": stats}, SCRIPT_PROGRESS_PATH)
        print(f"\nPARTIAL SCRIPT: {len(failed)} of {len(chunks)} chunks have parts that could not be turned into a "
              f"script that matches their text: chunk(s) {', '.join(map(str, failed))}. The text of these parts is "
              f"in the script as NARRATOR lines.")
        print("Generate Script (same settings) can retry only these parts: every other line stays as it is then. "
              "See logs/llm_responses.log for the rejected replies.")
        sys.exit(1)
    os.remove(SCRIPT_PROGRESS_PATH)


if __name__ == '__main__':
    with stage_run("script"):
        main()
