"""CLAUDE CODE: How the written forms of a text can be spoken, by language: the readings of numbers (years, digit by
digit, in pairs, ordinals, decimals, ranges, percents), of acronyms, and of titles and abbreviations.

The clip checks (clip_check) compare a line with what Whisper heard. The line has what the book writes ("1941",
"Dr.", «т. е.»), Whisper writes what was said ("nineteen forty-one", "Doctor", "то есть"), and it may write an
abbreviation for words that the book spells out. A reading here is only the same words said another way, so a check
may take it instead of the written form but never leaves out a word for it.

Every rule is found by the form of the text and by the profile of the book's language (PROFILES), never by a word of
a particular book.
"""
import re
from dataclasses import dataclass

import config_store
import ref_check

# CLAUDE CODE: Readings of a range are made from a few readings of each of its numbers, so they stay a short list.
_RANGE_SIDE_READINGS = 4


@dataclass(frozen=True)
class Profile:
    """What a language says for written forms. `abbreviations`: (pattern, readings in base form); `letters`: the
    spoken name of each letter, by alphabet; `zero`: the words for the digit 0; `percent`: the words for "%";
    `ranges`: readings of a range, with {lo} and {hi}; `half`: readings of a number and a half, with {n};
    `decimal_comma`: whether "1,5" is a decimal; `pairs`: whether a number may be read in two-digit pairs
    ("two fourteen", "nineteen forty-one"); `plural_decades`: whether "1960s" is read "nineteen sixties"."""
    code: str
    abbreviations: tuple
    letters: dict
    zero: tuple
    percent: tuple
    ranges: tuple
    half: tuple
    number_sign: tuple
    decimal_comma: bool
    pairs: bool
    plural_decades: bool


_EN_LETTERS = {"a": "ay", "b": "bee", "c": "see", "d": "dee", "e": "ee", "f": "eff", "g": "gee", "h": "aitch",
               "i": "eye", "j": "jay", "k": "kay", "l": "el", "m": "em", "n": "en", "o": "oh", "p": "pee", "q": "cue",
               "r": "ar", "s": "ess", "t": "tee", "u": "you", "v": "vee", "w": "double you", "x": "ex", "y": "why",
               "z": "zee"}
# How Russian names Latin letters (as in «Би-би-си») and its own letters in an acronym (as in «эф-эс-бэ»).
_RU_LATIN_LETTERS = {"a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф", "g": "джи", "h": "эйч",
                     "i": "ай", "j": "джей", "k": "кей", "l": "эл", "m": "эм", "n": "эн", "o": "оу", "p": "пи",
                     "q": "кью", "r": "ар", "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл ю", "x": "экс",
                     "y": "уай", "z": "зед"}
_RU_LETTERS = {"а": "а", "б": "бэ", "в": "вэ", "г": "гэ", "д": "дэ", "е": "е", "ё": "ё", "ж": "жэ", "з": "зэ",
               "и": "и", "й": "й", "к": "ка", "л": "эл", "м": "эм", "н": "эн", "о": "о", "п": "пэ", "р": "эр",
               "с": "эс", "т": "тэ", "у": "у", "ф": "эф", "х": "ха", "ц": "цэ", "ч": "че", "ш": "ша", "щ": "ща",
               "ъ": "твердый знак", "ы": "ы", "ь": "мягкий знак", "э": "э", "ю": "ю", "я": "я"}


def _abbreviations(entries):
    """(compiled pattern, readings) of `entries` (written form, readings): the dots of the written form may have a
    space after them, and it stands as a word of its own."""
    out = []
    for written, readings in entries:
        body = r"\.\s?".join(re.escape(part) for part in written.rstrip(".").split("."))
        dot = r"\." if written.endswith(".") else r"(?!\w)"
        out.append((re.compile(rf"(?<![\w.]){body}{dot}"), tuple(readings)))
    # The longest written forms first: «и т. д.» before «т.», "e.g." before "e".
    return tuple(sorted(out, key=lambda entry: -len(entry[0].pattern)))


PROFILES = {
    "en": Profile(
        code="en",
        abbreviations=_abbreviations([
            ("Dr.", ("doctor", "drive")), ("St.", ("saint", "street")), ("Mr.", ("mister",)),
            ("Mrs.", ("missus", "misses")), ("Ms.", ("miz",)), ("Prof.", ("professor",)), ("Jr.", ("junior",)),
            ("Sr.", ("senior",)), ("Mt.", ("mount",)), ("Ave.", ("avenue",)), ("Rd.", ("road",)),
            ("Capt.", ("captain",)), ("Lt.", ("lieutenant",)), ("Sgt.", ("sergeant",)), ("Col.", ("colonel",)),
            ("Gen.", ("general",)), ("Gov.", ("governor",)), ("Rev.", ("reverend",)), ("vs.", ("versus",)),
            ("etc.", ("et cetera",)), ("e.g.", ("for example",)), ("i.e.", ("that is",)), ("a.m.", ("a m",)),
            ("p.m.", ("p m",)), ("approx.", ("approximately",))]),
        letters={"latin": _EN_LETTERS},
        zero=("zero", "oh"), percent=("percent", "per cent"), number_sign=("number",),
        ranges=("{lo} to {hi}", "from {lo} to {hi}", "{lo} through {hi}"), half=("{n} and a half",),
        decimal_comma=False, pairs=True, plural_decades=True),
    "ru": Profile(
        code="ru",
        abbreviations=_abbreviations([
            ("т. е.", ("то есть",)), ("т. д.", ("так далее",)), ("т. п.", ("тому подобное",)),
            ("т. к.", ("так как",)), ("н. э.", ("нашей эры",)), ("г.", ("год", "город")), ("гг.", ("годы",)),
            ("в.", ("век",)), ("вв.", ("века",)), ("др.", ("другие",)), ("см.", ("смотри",)),
            ("стр.", ("страница",)), ("ул.", ("улица",)), ("д.", ("дом",)), ("кв.", ("квартира",)),
            ("тыс.", ("тысяч", "тысяча")), ("млн", ("миллион", "миллионов")), ("млрд", ("миллиард", "миллиардов")),
            ("руб.", ("рублей", "рубль")), ("коп.", ("копеек",)), ("км", ("километров", "километр")),
            ("кг", ("килограммов", "килограмм")), ("ч.", ("час", "часть")), ("мин.", ("минут",)),
            ("сек.", ("секунд",)), ("им.", ("имени",)), ("св.", ("святой",)), ("проф.", ("профессор",)),
            ("акад.", ("академик",)), ("ст.", ("станция", "статья", "старший")), ("обл.", ("область",)),
            ("оз.", ("озеро",)), ("р.", ("река", "рубль")), ("напр.", ("например",)), ("рис.", ("рисунок",))]),
        letters={"latin": _RU_LATIN_LETTERS, "cyrillic": _RU_LETTERS},
        zero=("ноль", "нуль"), percent=("процентов", "процента", "процент"), number_sign=("номер",),
        ranges=("от {lo} до {hi}", "с {lo} по {hi}"), half=("{n} с половиной",),
        decimal_comma=True, pairs=True, plural_decades=False),
}


def profile(language):
    """The profile of the `language` setting's name (config_store.LANGUAGE_CODES), None for none."""
    return PROFILES.get(config_store.LANGUAGE_CODES.get(language))


@dataclass(frozen=True)
class Form:
    """A written form at text[start:end] and its readings; readings[0] is the written text itself."""
    start: int
    end: int
    readings: tuple


# An acronym: 2-5 capital letters of one alphabet, a word of its own.
_ACRONYM = re.compile(r"(?<![\w.])(?:[A-Z]{2,5}|[А-ЯЁ]{2,5})(?![\w])")
# A range of two whole numbers ("10-12", "1941–1945"); the first must be the smaller (see _is_range).
_RANGE = re.compile(r"(?<![\w.,\-–—])(\d+)\s?[-–—]\s?(\d+)(?![\w\-–—]|[.,]\d)")
_DECIMAL = {True: re.compile(r"(?<![\w.,])(\d+)[.,](\d+)(?![\w]|[.,]\d)"),
            False: re.compile(r"(?<![\w.,])(\d+)\.(\d+)(?![\w]|[.,]\d)")}
_PERCENT = re.compile(r"\s?%")
_NUMBER_SIGN = re.compile(r"№\s?$")


def is_range(lo, hi):
    """Whether two numbers joined by a dash are a range: no leading zero, and the first is the smaller. Other digit
    groups joined by a dash ("12-12", "05-12") are a code (clip_check.find_identifiers)."""
    return not (len(lo) > 1 and lo[0] == "0") and not (len(hi) > 1 and hi[0] == "0") and int(lo) < int(hi)


def forms(text, language, skip=()):
    """The written forms of `text` that have other readings in `language` (a setting's name), in order: numbers,
    acronyms, titles and abbreviations. `skip`: spans (start, end) to leave out, such as identifiers."""
    prof = profile(language)
    if prof is None:
        return []
    taken = list(skip)
    found = []

    def free(start, end):
        return all(end <= s or start >= e for s, e in taken)

    def add(start, end, readings):
        if free(start, end):
            taken.append((start, end))
            unique = list(dict.fromkeys(r for r in readings if r))
            found.append(Form(start, end, tuple(unique)))

    for pattern, readings in prof.abbreviations:
        for m in pattern.finditer(text):
            add(m.start(), m.end(), (m.group(), *readings))
    for m in _ACRONYM.finditer(text):
        add(m.start(), m.end(), (m.group(), *_spelled(m.group(), prof)))
    for m in ref_check.DIGIT_GROUPS.finditer(text):
        add(*_with_signs(text, m.start(), m.end(), re.sub(r"\D", "", m.group()), language, prof))
    for m in _DECIMAL[prof.decimal_comma].finditer(text):
        add(*_with_signs(text, m.start(), m.end(), None, language, prof, decimal=(m.group(1), m.group(2))))
    for m in _RANGE.finditer(text):
        if is_range(m.group(1), m.group(2)):
            add(m.start(), m.end(), (m.group(), *_range_readings(m.group(1), m.group(2), language, prof)))
    for m in ref_check.NUMBER.finditer(text):
        add(*_with_signs(text, m.start(), m.end(), m.group(1), language, prof, suffix=m.group(2) or ""))
    return sorted(found, key=lambda form: form.start)


def _with_signs(text, start, end, digits, language, prof, suffix="", decimal=None):
    """(start, end, readings) of a number with a "%" after it or a "№" before it taken in."""
    readings = list(_decimal_readings(*decimal, language, prof) if decimal
                    else _number_readings(digits, suffix, language, prof))
    percent = _PERCENT.match(text, end)
    if percent:
        end = percent.end()
        readings += [f"{r} {word}" for r in readings for word in prof.percent]
    sign = _NUMBER_SIGN.search(text, 0, start)
    if sign:
        start = sign.start()
        readings += [f"{word} {r}" for r in readings for word in prof.number_sign]
    return start, end, (text[start:end], *readings)


def _spelled(acronym, prof):
    """The acronym spelled letter by letter with the names that the language gives the letters."""
    names = prof.letters["latin"] if acronym.isascii() else prof.letters.get("cyrillic")
    if not names:
        return ()
    return (" ".join(names[letter] for letter in acronym.lower() if letter in names),)


def _words(number, lang, to="cardinal"):
    from num2words import num2words
    return num2words(number, lang=lang, to=to)


def _digit_words(digits, lang, zero):
    """`digits` read one by one, with `zero` for 0."""
    return " ".join(zero if d == "0" else _words(int(d), lang) for d in digits)


def _number_readings(digits, suffix, language, prof):
    """Readings of a whole number written as `digits` with the letters `suffix` glued to it ("21st", "5-ти"), its
    written form (ref_check.spell_numbers) first."""
    lang = prof.code
    written = ref_check.spell_numbers(digits + (f"-{suffix}" if suffix else ""), language).strip()
    try:
        number = int(digits)
        cardinal, ordinal = _words(number, lang), _words(number, lang, "ordinal")
    except (OverflowError, NotImplementedError, ValueError, KeyError):
        return (written,)
    readings = [written, ordinal, cardinal, cardinal.replace(" and ", " ")]
    if lang == "ru" and cardinal.startswith(("одна тысяча", "один миллион")):
        readings.append(cardinal.split(" ", 1)[1])
    if prof.pairs and 100 <= number <= 9999 and len(digits) in (3, 4):
        readings.append(_words(number, lang, "year"))
    if len(digits) >= 2:
        readings += [_digit_words(digits, lang, zero) for zero in prof.zero]
        if len(digits) >= 3 and prof.pairs:
            readings += _pair_readings(digits, lang, prof)
    if suffix and prof.plural_decades and suffix.lower() == "s":
        readings += [_plural(r) for r in readings[1:]]
    elif suffix and not _is_ending(suffix, lang):
        # A word glued to the number ("Глава 4ТУМАН", "5km") is said after it in every reading.
        readings[1:] = [f"{r} {suffix}" for r in readings[1:]]
    return tuple(readings)


def _is_ending(suffix, lang):
    """Whether letters glued to a number are its ending ("-й", "-ти", "st") rather than a word of their own, as
    ref_check.spell_numbers reads them."""
    if lang == "ru":
        return len(suffix) <= ref_check.RU_MAX_SUFFIX_LETTERS and bool(ref_check.CYRILLIC.search(suffix))
    return suffix.lower() in ref_check.EN_ORDINAL_SUFFIXES


def _pair_readings(digits, lang, prof):
    """`digits` read in two-digit groups after a first group of one or two digits, as a phone number or a year
    ("двадцать пятьдесят один" for 2051); a group with a leading zero is read digit by digit."""
    first = len(digits) % 2 or 2
    groups = [digits[:first]] + [digits[i:i + 2] for i in range(first, len(digits), 2)]
    out = []
    for zero in prof.zero:
        out.append(" ".join(_digit_words(g, lang, zero) if g[0] == "0" else _words(int(g), lang) for g in groups))
    return out


def _plural(reading):
    """An English number reading made plural, as a decade ("nineteen sixties")."""
    head, _, last = reading.rpartition(" ")
    last = last[:-1] + "ies" if last.endswith("y") else last + "s"
    return f"{head} {last}".strip()


def _decimal_readings(whole, fraction, language, prof):
    """Readings of the decimal number whole.fraction, its written form first."""
    from decimal import Decimal
    lang = prof.code
    sep = "," if prof.decimal_comma else "."
    written = ref_check.spell_numbers(f"{whole}{sep}{fraction}", language).strip()
    try:
        value = Decimal(f"{whole}.{fraction}")
        readings = [written, _words(value, lang)]
        if prof.decimal_comma:
            readings.append(f"{_words(int(whole), lang)} запятая {_digit_words(fraction, lang, prof.zero[0])}")
        if fraction == "5":
            if lang == "ru" and whole == "1":
                readings += ["полтора", "полторы"]
            readings += [template.format(n=_words(int(whole), lang)) for template in prof.half]
    except (OverflowError, NotImplementedError, ValueError, KeyError, ArithmeticError):
        return (written,)
    return tuple(readings)


def _range_readings(lo, hi, language, prof):
    """Readings of the range lo-hi: both numbers with the words of a range between them."""
    sides = [_number_readings(n, "", language, prof)[:_RANGE_SIDE_READINGS] for n in (lo, hi)]
    readings = [f"{a} {b}" for a in sides[0] for b in sides[1]]
    readings += [template.format(lo=a, hi=b) for template in prof.ranges for a in sides[0] for b in sides[1]]
    return tuple(readings)
