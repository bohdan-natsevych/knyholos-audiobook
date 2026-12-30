"""Checks for reference clips: whether an engine can use one, trim silent edges, hear what was said.

CLAUDE CODE: A clone voice copies its reference clip and assumes the clip says
exactly ref_text. VoiceDesign sometimes drops, repeats or changes words, so
persona generation makes several takes and keeps the one whose speech
recognition transcript matches ref_text best.
"""

import difflib
import functools
import os
import re
import threading

import config_store
import devices
import spoken_forms

ASR_MODEL = "openai/whisper-large-v3-turbo"
# On CPU, because during persona generation the GPU already holds the
# VoiceDesign model and part of the LLM, and during rendering the TTS model.
ASR_DEVICE = devices.CPU

# CLAUDE CODE: The stress marks of a Cyrillic word, which are no letters of it, and the letters that a grave
# accent makes of "е" and "и" in composed text.
STRESS = "\u0300\u0301"
WITHOUT_STRESS = str.maketrans("\u0450\u045d", "еи", STRESS)

_asr = None  # (processor, model, settings of model.generate that allow digits, those that spell numbers out)
_asr_lock = threading.Lock()


def spelled_numbers(tokenizer, default):
    """The settings of model.generate that make Whisper spell numbers out; `default`: the token ids it suppresses anyway.

    CLAUDE CODE: Whisper writes spoken numbers as digits ("426-й"), while script
    text spells them out ("четыреста двадцать шестой"). Suppressing every token
    with a digit makes it spell numbers out too (WhisperX's suppress_numerals
    does the same). The signs of numbers (spoken_forms.NUMBER_SIGNS) go with the
    digits: left with the sign alone, Whisper writes "$ate dollars" for "$8" or
    loops on "$.". The tokens are bytes (in the characters of bytes_to_unicode),
    so a sign can be written by the tokens of its bytes, with or without the
    space before it: those are parts of other characters too, so only each such
    sequence is forbidden.
    """
    from transformers.models.whisper.tokenization_whisper import bytes_to_unicode

    vocab, table = tokenizer.get_vocab(), bytes_to_unicode()
    unwanted = set(default)
    for token, i in vocab.items():
        if any(ch.isdigit() or ch in spoken_forms.NUMBER_SIGNS for ch in tokenizer.convert_tokens_to_string([token])):
            unwanted.add(i)

    def ways(text):
        """Every sequence of tokens that writes `text` without one of the unwanted."""
        if not text:
            yield []
        for end in range(1, len(text) + 1):
            i = vocab.get(text[:end])
            if i is not None and i not in unwanted:
                yield from ([i, *rest] for rest in ways(text[end:]))

    signs = ("".join(table[byte] for byte in (space + sign).encode("utf-8"))
             for sign in sorted(spoken_forms.NUMBER_SIGNS) for space in ("", " "))
    return {"suppress_tokens": sorted(unwanted), "bad_words_ids": [ids for text in signs for ids in ways(text)]}


def _get_asr():
    # CLAUDE CODE: The model is called directly rather than through a
    # transformers pipeline, whose audio preprocessing imports torchcodec, and
    # torchcodec builds that do not match the installed torch fail to load.
    global _asr
    with _asr_lock:
        if _asr is None:
            import torch

            with devices.loading_a_model:
                from transformers import WhisperForConditionalGeneration, WhisperProcessor

                print(f"Loading speech recognition ({ASR_MODEL}, {ASR_DEVICE.torch_name}) to check clips...")
                processor = WhisperProcessor.from_pretrained(ASR_MODEL)
                model = WhisperForConditionalGeneration.from_pretrained(
                    ASR_MODEL, dtype=getattr(torch, devices.precision(ASR_DEVICE)))
            # suppress_tokens replaces the model's default list (non-speech symbols), so keep it.
            default = sorted(set(model.generation_config.suppress_tokens or []))
            _asr = (processor, model.to(ASR_DEVICE.torch_name).eval(), {"suppress_tokens": default},
                    spelled_numbers(processor.tokenizer, default))
    return _asr


def is_loaded():
    """Whether this process has loaded Whisper."""
    return _asr is not None


_default_threads = None     # PyTorch's own number, before set_cpu_threads changed it


def set_cpu_threads(threads):
    """Set PyTorch's CPU threads for the following transcriptions (0: PyTorch's default, one per physical core);
    PyTorch also applies it to threads started later.

    CLAUDE CODE: Measured 2026-12-10 on 40 lines with Drama 3 keeping 30 expert layers
    in RAM (6-core CPU): Whisper on PyTorch's default 6 threads slowed the render 25%;
    on 2 threads 7%, and the checks still kept up, so the lines were done 13% sooner."""
    import torch

    global _default_threads
    if _default_threads is None:
        _default_threads = torch.get_num_threads()
    threads = threads or _default_threads
    if torch.get_num_threads() != threads:
        torch.set_num_threads(threads)


# CLAUDE CODE: Whisper hears at most 30 s at a time, so a longer clip is heard in
# windows cut at the quietest 50 ms frame (a pause between words) of each span.
_WINDOW_FRAME_SECONDS = 0.05


def speech_windows(audio, sr, max_seconds=28.0, min_seconds=18.0):
    """Sample ranges [(start, end), ...] that cover `audio`, each at most max_seconds
    long; every cut is at the quietest frame between min_seconds and max_seconds
    after the previous cut."""
    import numpy as np

    n, start, windows = len(audio), 0, []
    frame = max(1, int(_WINDOW_FRAME_SECONDS * sr))
    while n - start > int(max_seconds * sr):
        lo, hi = start + int(min_seconds * sr), start + int(max_seconds * sr)
        frames = audio[lo:hi - (hi - lo) % frame].reshape(-1, frame)
        quietest = int(np.argmin(np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))))
        cut = lo + quietest * frame + frame // 2
        windows.append((start, cut))
        start = cut
    windows.append((start, n))
    return windows


# CLAUDE CODE: The decoding settings of a hearing (model.generate): "default" for the first hearing of a clip, "second"
# for the hearing of a clip that the first one heard wrong (clip_check.ClipChecker). The second ones were chosen by
# measurement on the clips accepted by hand on 2026-12-10 (production/evidence/clip_checks/README.md).
DECODINGS = {"default": {}, "second": {"num_beams": 5}}


def transcribe(wav_path, language=None, last_seconds=None, digits=False, decoding="default"):
    """What Whisper hears in the clip: the whole clip (heard in windows, see
    speech_windows), or only its last `last_seconds`. `language` is the language's
    code (config_store.LANGUAGE_CODES); without it Whisper detects the language.
    Numbers come out spelled as words, unless `digits` lets Whisper write them as digits.
    `decoding`: a key of DECODINGS.

    CLAUDE CODE: Made to spell out a code such as "KRRJ-1211" or "AL-141-0-CVI-55",
    Whisper loops on it ("ПЯТЬ-ПЯТЬ-ПЯТЬ..."); with digits allowed it writes the code."""
    import soundfile as sf
    import torch
    import torchaudio

    processor, model, with_digits, spelled = _get_asr()
    numbers = with_digits if digits else spelled
    audio, sr = sf.read(wav_path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if last_seconds:
        audio = audio[-int(last_seconds * sr):]
    rate = processor.feature_extractor.sampling_rate
    texts = []
    for start, end in speech_windows(audio, sr):
        waveform = torch.from_numpy(audio[start:end].copy())
        if sr != rate:
            waveform = torchaudio.functional.resample(waveform, sr, rate)
        features = processor(waveform.numpy(), sampling_rate=rate, return_tensors="pt").input_features
        with torch.inference_mode():
            ids = model.generate(features.to(ASR_DEVICE.torch_name), language=language, task="transcribe",
                                 **numbers, **DECODINGS[decoding])
        texts.append(processor.batch_decode(ids, skip_special_tokens=True)[0].strip())
    return " ".join(t for t in texts if t)


# CLAUDE CODE: Whisper spells numbers out (see spelled_numbers), so digits in the
# text are spelled out too before the two are compared.
# A number with an optional written suffix: "426-\u0439", "5-\u0442\u0438", "21st".
NUMBER = re.compile(r"(\d+)(?:-?([^\W\d_]+))?")
# A number written in groups of three digits ("40,000", "200 000"); it is read as one number.
DIGIT_GROUPS = re.compile(r"(?<![\d,.])([1-9]\d{0,2})((?:[, \u00a0\u202f]\d{3})+)(?!\d|[,.]\d)")
# Suffixes that make the number an ordinal (Russian: every suffix except the
# cardinal case endings, as in "2-\u0445", "5-\u0442\u0438", "7-\u043c\u0438").
EN_ORDINAL_SUFFIXES = {"st", "nd", "rd", "th"}
_RU_CARDINAL_SUFFIXES = {"\u0445", "\u0443\u0445", "\u0435\u0445", "\u0451\u0445", "\u0442\u0438", "\u043c\u0438", "\u043c\u044f"}
# Russian number endings have at most 3 letters ("-\u043e\u0433\u043e", "-\u044b\u043c\u0438"); more letters glued to a
# number are a word of their own. Such a number is usually read as an ordinal: a
# heading that lost its line break ("\u0413\u043b\u0430\u0432\u0430 23\u0420\u0410\u0421\u0421\u0412\u0415\u0422", read "\u0434\u0432\u0430\u0434\u0446\u0430\u0442\u044c \u0442\u0440\u0435\u0442\u044c\u044f"), a year that lost its space.
RU_MAX_SUFFIX_LETTERS = 3
CYRILLIC = re.compile(r"[\u0400-\u04ff]")


def spell_numbers(text, language):
    """`text` with its numbers written as words in `language` (the setting's name; None leaves them).

    Words come in their base form ("426-\u0439" -> "\u0447\u0435\u0442\u044b\u0440\u0435\u0441\u0442\u0430 \u0434\u0432\u0430\u0434\u0446\u0430\u0442\u044c \u0448\u0435\u0441\u0442\u043e\u0439" even
    where the sentence needs "\u0448\u0435\u0441\u0442\u043e\u043c"); the comparisons are fuzzy enough for that.
    """
    if language is None:
        return text
    lang = config_store.LANGUAGE_CODES[language]
    from num2words import num2words

    def spell(match):
        digits, suffix = match.group(1), (match.group(2) or "").lower()
        number = int(digits)
        if lang == "ru" and suffix and not CYRILLIC.search(suffix):
            # A code such as "0-CVI": the letters are no Russian ending.
            return f" {spell(NUMBER.match(digits))} {match.group(2)} "
        # Leading zeros are read one by one, as in a code: "0023" -> "zero zero twenty-three".
        rest = digits.lstrip("0") or "0"
        if len(rest) < len(digits) and not suffix:
            spoken = [num2words(0, lang=lang)] * (len(digits) - len(rest)) + [num2words(int(rest), lang=lang)]
            return " " + " ".join(spoken) + " "
        if lang == "ru" and len(suffix) > RU_MAX_SUFFIX_LETTERS:
            return f" {num2words(number, lang=lang, to='ordinal')} {match.group(2)} "
        if lang == "ru":
            ordinal = bool(suffix) and suffix not in _RU_CARDINAL_SUFFIXES
        else:
            ordinal = suffix in EN_ORDINAL_SUFFIXES
        words = num2words(number, lang=lang, to="ordinal" if ordinal else "cardinal")
        keep = "" if ordinal or lang == "ru" or not suffix else " " + match.group(2)
        return f" {words}{keep} "

    def spell_or_keep(match):
        try:
            return spell(match)
        # Too many digits: for num2words in this language, or for int().
        except (KeyError, OverflowError, NotImplementedError, ValueError):
            return match.group(0)

    text = DIGIT_GROUPS.sub(lambda m: m.group(1) + re.sub(r"\D", "", m.group(2)), str(text or ""))
    return NUMBER.sub(spell_or_keep, text)


# CLAUDE CODE: Whisper writes the Latin words of a Russian clip in Cyrillic ("Pax Imperialis" ->
# "пакс империалис"), so Latin letters in Russian text are compared as Russian usually reads
# them. The comparisons are fuzzy, so a close reading is enough.
_LATIN_SOUNDS = {"sch": "ш", "tch": "ч", "sh": "ш", "ch": "х", "ph": "ф", "th": "т", "qu": "кв", "ck": "к",
                 "zh": "ж", "kh": "х", "ts": "ц", "ee": "и", "oo": "у", "ou": "у", "ae": "е", "oe": "е",
                 "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и",
                 "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
                 "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з"}
_LATIN_SOUND = re.compile("|".join(sorted(_LATIN_SOUNDS, key=len, reverse=True)))
# Latin and Cyrillic letters glued together ("называлосьcruciamen") are two words.
_ALPHABET_CHANGE = re.compile(r"(?<=[а-я])(?=[a-z])|(?<=[a-z])(?=[а-я])")


def latin_to_cyrillic(text):
    """Lowercase `text` with its Latin letters written in Cyrillic."""
    text = _ALPHABET_CHANGE.sub(" ", text)

    def sound(match):
        letters, after = match.group(0), text[match.end():match.end() + 1]
        if letters == "c" and after in ("e", "i", "y") and after:
            return "ц"
        if letters == "e" and (match.start() == 0 or not text[match.start() - 1].isalpha()):
            return "э"
        return _LATIN_SOUNDS[letters]

    return _LATIN_SOUND.sub(sound, text)


def _normalize(text, language=None, spell=True):
    """Lowercase words of `text` without punctuation and stress marks, Latin letters in Cyrillic for Russian; `spell`:
    numbers spelled out in `language` (spell_numbers)."""
    text = spell_numbers(text, language) if language and spell else str(text or "")
    text = text.lower().replace("\u0451", "\u0435").replace("+", "").translate(WITHOUT_STRESS)
    # CLAUDE CODE: An apostrophe inside a word (a stress mark in invented names,
    # "Винде'канна") joins it; Whisper writes such a word as one.
    text = re.sub(r"(?<=\w)['\u2019\u02bc](?=\w)", "", text)
    if language == "Russian":
        text = latin_to_cyrillic(text)
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


def text_match(expected, heard, language=None):
    """Similarity of two texts from 0 to 1, ignoring case, punctuation, stress marks
    and e/yo; with `language`, numbers written as digits match their spoken words."""
    # autojunk would ignore the most frequent characters of a text of 200+ characters
    # (spaces, common letters) and score small differences as large ones.
    return difflib.SequenceMatcher(None, _normalize(expected, language), _normalize(heard, language),
                                   autojunk=False).ratio()


def contains_text(haystack_lines, text):
    """True when `text` appears word for word (ignoring punctuation and case) in the lines."""
    needle = _normalize(text)
    return bool(needle) and needle in _normalize(" ".join(haystack_lines))


def _loud_range(audio, sr, threshold_db=-42.0):
    """(start, end) in samples of what is between the silent edges, None for a clip that is silent."""
    import numpy as np

    mono = audio.mean(axis=1) if audio.ndim > 1 else audio
    frame = max(1, int(sr * 0.01))
    frames = len(mono) // frame
    if frames == 0:
        return None
    rms = np.sqrt(np.mean(mono[:frames * frame].reshape(frames, frame) ** 2, axis=1) + 1e-12)
    loud = np.nonzero(20 * np.log10(rms) > threshold_db)[0]
    return (loud[0] * frame, (loud[-1] + 1) * frame) if len(loud) else None


@functools.lru_cache(maxsize=1024)
def _clip_facts(path, size, mtime_ns):
    """(seconds, whether it has any sound) of an audio file; its size and time keep the cache right.
    Raises what soundfile raises for a file it cannot decode."""
    import soundfile as sf

    audio, sr = sf.read(path, dtype="float32")
    return len(audio) / sr, _loud_range(audio, sr) is not None


def audible_seconds(path):
    """The length of a WAV that an engine made. Raises ValueError when nobody can hear it."""
    import soundfile as sf

    try:
        kind, stat = sf.info(path).format, os.stat(path)
        seconds, has_sound = _clip_facts(path, stat.st_size, stat.st_mtime_ns)
    except (OSError, RuntimeError) as e:    # soundfile's errors are RuntimeErrors
        raise ValueError(f"its file cannot be read as audio ({getattr(e, 'error_string', e)})") from e
    if not kind.startswith("WAV"):
        raise ValueError(f"its file is {kind} and not WAV")
    if not seconds:
        raise ValueError("its file has no audio")
    if not has_sound:
        raise ValueError("its file is silent")
    return seconds


def reference_problems(path, transcript, route):
    """Why the audio file `path` cannot be the reference clip of a clone voice whose engine is `route`
    (routing.clone_route), [] when it can. `transcript` is what the clip says, None when that is not known yet.
    The one check of every way a clip gets to a voice, and of every render. It changes nothing and hears no
    words. The language of a clip is no part of it: routing.resolve refuses the lines."""
    problems = []
    try:
        stat = os.stat(path)
        seconds, has_sound = _clip_facts(path, stat.st_size, stat.st_mtime_ns)
    except FileNotFoundError:
        problems.append("the reference clip is missing")
    except (OSError, RuntimeError) as e:    # soundfile's errors are RuntimeErrors
        problems.append(f"the reference clip cannot be read as audio ({getattr(e, 'error_string', e)})")
    else:
        if not has_sound:
            problems.append("the reference clip has no speech: it is silent")
        if route.max_ref_seconds is not None and seconds > route.max_ref_seconds:
            problems.append(f"the reference clip is {seconds:.2f} s long, and the engine of clone voices takes at most "
                            f"{route.max_ref_seconds:.0f} s")
    if transcript is not None and not transcript.strip():
        problems.append("the reference clip has no transcript: write what it says as its reference text")
    return problems


def trim_silent_edges(wav_path, keep_seconds=0.1):
    """Cut leading and trailing silence in place, keeping keep_seconds of it on each side."""
    import soundfile as sf

    audio, sr = sf.read(wav_path, dtype="float32")
    loud = _loud_range(audio, sr)
    if loud is None:
        return
    keep = int(sr * keep_seconds)
    start = max(0, loud[0] - keep)
    end = min(len(audio), loud[1] + keep)
    if start > 0 or end < len(audio):
        sf.write(wav_path, audio[start:end], sr)
