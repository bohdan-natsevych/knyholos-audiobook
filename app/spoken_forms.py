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
from decimal import Decimal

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
    ("two fourteen", "nineteen forty-one"); `plural_decades`: whether "1960s" is read "nineteen sixties";
    `roman_letter`: whether a lone I, V or X is a Roman numeral (in a Cyrillic text it is no word of its own)."""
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
    roman_letter: bool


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
        decimal_comma=False, pairs=True, plural_decades=True, roman_letter=False),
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
        decimal_comma=True, pairs=True, plural_decades=False, roman_letter=True),
}


def profile(language):
    """The profile of the `language` setting's name (config_store.LANGUAGE_CODES), None for none."""
    return PROFILES.get(config_store.LANGUAGE_CODES.get(language))


@dataclass(frozen=True)
class Form:
    """A written form at text[start:end] and its readings; readings[0] is the written text itself. `value`: what a
    number means, ("num", Decimal) or ("range", Decimal, Decimal), None for a form that is no number; `glued`: a word
    glued to the number ("Глава 4ТУМАН"), which its readings say after it."""
    start: int
    end: int
    readings: tuple
    value: tuple | None = None
    glued: str = ""


# An acronym: 2-5 capital letters of one alphabet, a word of its own.
_ACRONYM = re.compile(r"(?<![\w.])(?:[A-Z]{2,5}|[А-ЯЁ]{2,5})(?![\w])")
# A Roman numeral ("IX", "XII", "MCMXLI"): one of I, V, X in it, so that acronyms such as "CD" or "MD" stay words.
_ROMAN = re.compile(r"(?=.*[IVX])M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_ROMAN_LETTER = re.compile(r"(?<![\w.])[IVX](?![\w])")
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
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

    def add(start, end, readings, value=None, glued=""):
        if free(start, end):
            taken.append((start, end))
            unique = list(dict.fromkeys(r for r in readings if r))
            found.append(Form(start, end, tuple(unique), value, glued))

    for pattern, readings in prof.abbreviations:
        for m in pattern.finditer(text):
            add(m.start(), m.end(), (m.group(), *readings))
    for m in _ACRONYM.finditer(text):
        number = roman_value(m.group())
        readings = _number_readings(str(number), "", language, prof) if number else ()
        add(m.start(), m.end(), (m.group(), *_spelled(m.group(), prof), *readings),
            ("num", Decimal(number)) if number else None)
    for m in _ROMAN_LETTER.finditer(text) if prof.roman_letter else ():
        number = roman_value(m.group())
        add(m.start(), m.end(), (m.group(), *_number_readings(str(number), "", language, prof)),
            ("num", Decimal(number)))
    for m in ref_check.DIGIT_GROUPS.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        add(*_with_signs(text, m.start(), m.end(), digits, language, prof), ("num", Decimal(digits)))
    for m in _DECIMAL[prof.decimal_comma].finditer(text):
        add(*_with_signs(text, m.start(), m.end(), None, language, prof, decimal=(m.group(1), m.group(2))),
            ("num", Decimal(f"{m.group(1)}.{m.group(2)}")))
    for m in _RANGE.finditer(text):
        if is_range(m.group(1), m.group(2)):
            add(m.start(), m.end(), (m.group(), *_range_readings(m.group(1), m.group(2), language, prof)),
                ("range", Decimal(m.group(1)), Decimal(m.group(2))))
    for m in ref_check.NUMBER.finditer(text):
        suffix = m.group(2) or ""
        glued = suffix if suffix and not _is_ending(suffix, prof.code) and not (
            prof.plural_decades and suffix.lower() == "s") else ""
        add(*_with_signs(text, m.start(), m.end(), m.group(1), language, prof, suffix=suffix),
            ("num", Decimal(m.group(1))), glued)
    return sorted(found, key=lambda form: form.start)


def roman_value(token):
    """The value of a Roman numeral (_ROMAN), None for another token."""
    if not token or not _ROMAN.fullmatch(token):
        return None
    values = [_ROMAN_VALUES[letter] for letter in token]
    return sum(-v if n + 1 < len(values) and values[n + 1] > v else v for n, v in enumerate(values))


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


# --- Number words ---------------------------------------------------------------------------------------------------
# CLAUDE CODE: Number words in every form that a language gives them («сорока двух», «полутора», "forty-second"), so
# that a number said in any case and any way can be read back to its value (parse_numbers).

@dataclass(frozen=True)
class NumberWord:
    """A number word: `value`, `kind` ("zero", "unit" 1-9, "teen" 10-19, "tens" 20-90, "hundreds" 100-900 written as
    one word, "hundred": a word that multiplies what stands before it by 100, "mult" 1000 and up, "half": a number
    and a half such as «полтора»), and whether it is an ordinal, which ends a number."""
    value: object
    kind: str
    ordinal: bool = False


def _kind(value):
    return ("zero" if value == 0 else "unit" if value < 10 else "teen" if value < 20 else "tens" if value < 100
            else "hundreds" if value < 1000 else "mult")


def _lexicon(cardinals, ordinals, extra=()):
    """{word: NumberWord} from {value: "forms ..."} of cardinals and ordinals, and (word, NumberWord) extras."""
    words = {}
    for table, ordinal in ((cardinals, False), (ordinals, True)):
        for value, forms in table.items():
            for word in forms.split():
                words.setdefault(word, NumberWord(value, _kind(value), ordinal))
    words.update(extra)
    return words


_RU_ADJECTIVE = "ый ой ий ая яя ое ее ого его ому ему ым им ом ем ую юю ые ие ых их ыми ими".split()
_RU_TEEN_STEMS = {11: "одиннадцат", 12: "двенадцат", 13: "тринадцат", 14: "четырнадцат", 15: "пятнадцат",
                  16: "шестнадцат", 17: "семнадцат", 18: "восемнадцат", 19: "девятнадцат"}
_RU_ORDINAL_STEMS = {1: "перв", 2: "втор", 4: "четверт", 5: "пят", 6: "шест", 7: "седьм", 8: "восьм", 9: "девят",
                     10: "десят", **_RU_TEEN_STEMS, 20: "двадцат", 30: "тридцат", 40: "сороков", 50: "пятидесят",
                     60: "шестидесят", 70: "семидесят", 80: "восьмидесят", 90: "девяност", 100: "сот", 200: "двухсот",
                     300: "трехсот", 400: "четырехсот", 500: "пятисот", 600: "шестисот", 700: "семисот",
                     800: "восьмисот", 900: "девятисот", 1000: "тысячн", 10**6: "миллионн", 10**9: "миллиардн"}
_RU_CARDINALS = {
    0: "ноль нуль ноля нуля нолю нулю нолем нулем ноле нуле",
    1: "один одна одно одни одного одной одному одним одном одну одною одними одних",
    2: "два две двух двум двумя", 3: "три трех трем тремя", 4: "четыре четырех четырем четырьмя",
    5: "пять пяти пятью", 6: "шесть шести шестью", 7: "семь семи семью", 8: "восемь восьми восемью восьмью",
    9: "девять девяти девятью", 10: "десять десяти десятью",
    **{value: f"{stem}ь {stem}и {stem}ью" for value, stem in _RU_TEEN_STEMS.items()},
    20: "двадцать двадцати двадцатью", 30: "тридцать тридцати тридцатью", 40: "сорок сорока",
    50: "пятьдесят пятидесяти пятьюдесятью", 60: "шестьдесят шестидесяти шестьюдесятью",
    70: "семьдесят семидесяти семьюдесятью", 80: "восемьдесят восьмидесяти восемьюдесятью восьмьюдесятью",
    90: "девяносто девяноста", 100: "сто ста", 200: "двести двухсот двумстам двумястами двухстах",
    300: "триста трехсот трехстам тремстам тремястами трехстах",
    400: "четыреста четырехсот четыремстам четырьмястами четырехстах",
    500: "пятьсот пятисот пятистам пятьюстами пятистах", 600: "шестьсот шестисот шестистам шестьюстами шестистах",
    700: "семьсот семисот семистам семьюстами семистах",
    800: "восемьсот восьмисот восьмистам восемьюстами восьмьюстами восьмистах",
    900: "девятьсот девятисот девятистам девятьюстами девятистах",
    1000: "тысяча тысячи тысяче тысячу тысячей тысячею тысяч тысячам тысячами тысячах",
    10**6: "миллион миллиона миллиону миллионом миллионе миллионы миллионов миллионам миллионами миллионах",
    10**9: "миллиард миллиарда миллиарду миллиардом миллиарде миллиарды миллиардов миллиардам миллиардами миллиардах"}
_RU_ORDINALS = {value: " ".join(stem + ending for ending in _RU_ADJECTIVE) for value, stem in _RU_ORDINAL_STEMS.items()}
_RU_ORDINALS[3] = "третий третья третье третьего третьему третьим третьем третью третьей третьи третьих третьими"

_EN_UNITS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen " \
            "seventeen eighteen nineteen".split()
_EN_TENS = {20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty",
            90: "ninety"}
_EN_ORDINAL_UNITS = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth " \
                    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()
_EN_CARDINALS = {**{n: word for n, word in enumerate(_EN_UNITS)},
                 **{n: f"{word} {word[:-1]}ies" for n, word in _EN_TENS.items()},
                 1000: "thousand", 10**6: "million", 10**9: "billion"}
_EN_ORDINALS = {**{n: word for n, word in enumerate(_EN_ORDINAL_UNITS)},
                **{n: word[:-1] + "ieth" for n, word in _EN_TENS.items()},
                100: "hundredth", 1000: "thousandth", 10**6: "millionth", 10**9: "billionth"}

_NUMBER_WORDS = {
    "ru": _lexicon(_RU_CARDINALS, _RU_ORDINALS, [
        (w, NumberWord(Decimal("1.5"), "half")) for w in ("полтора", "полторы", "полутора")]
        + [(w, NumberWord(150, "hundreds")) for w in ("полтораста", "полутораста")]),
    "en": _lexicon(_EN_CARDINALS, _EN_ORDINALS, [("hundred", NumberWord(100, "hundred")),
                                                 ("hundreds", NumberWord(100, "hundred"))]),
}
# Words that may stand inside a number: "one hundred and five", "a hundred".
_NUMBER_JOINERS = {"en": {"and"}, "ru": set()}
# A word for the digit 0 that is also a letter or a sound ("oh"): a number only next to other number words.
WEAK_ZERO = {"en": {"oh", "o"}, "ru": set()}
# Decimal fractions: the word after the whole number, and the words that name the place of the last digit.
_DECIMAL_POINT = {"en": {"point"}, "ru": {"запятая"}}
_WHOLE_WORDS = {"ru": {"целая", "целых", "целой", "целую"}, "en": set()}
_FRACTION_PLACES = {"ru": {"десят": 1, "сот": 2, "тысячн": 3, "десятитысячн": 4}, "en": {}}
_HALF_AFTER = {"ru": [("с", "половиной")], "en": [("and", "a", "half")]}


def number_word(word, lang):
    """The NumberWord of a normalized word, None for a word that is no number."""
    return _NUMBER_WORDS.get(lang, {}).get(word)


@dataclass
class Number:
    """A number said in words or digits: its `value` (a Decimal), the index of its `first` and `last` word in the list
    parse_numbers read, whether it is one `digit` word (0-9, read digit by digit) and whether it is a `weak` zero."""
    value: object
    first: int
    last: int
    digit: bool = False
    weak: bool = False

    @property
    def digits(self):
        """The value as a digit string, None for a fraction."""
        return str(int(self.value)) if self.value == int(self.value) else None


_ORDER = {"hundreds": 3, "hundred": 3, "tens": 2, "teen": 1, "unit": 1, "half": 1}
# Which kinds may follow which inside one group below a thousand.
_FOLLOWS = {None: {"hundreds", "tens", "teen", "unit", "half"}, "hundreds": {"tens", "teen", "unit"},
            "hundred": {"tens", "teen", "unit"}, "tens": {"unit"}, "teen": set(), "unit": set(), "half": set()}


def parse_numbers(words, lang, breaks=()):
    """The numbers said by the normalized `words` (Number, in order). `breaks`: indexes of words that start a new
    number whatever they are (punctuation before them in the text). A number ends at its ordinal word, at a word
    that cannot continue it ("one two" are two numbers, "twenty one" is one), and at a break; "and", "a", "point",
    «целых ... десятых», «с половиной» are read where they belong to a number."""
    words, numbers, n = list(words), [], 0
    breaks = set(breaks)
    joiners = _NUMBER_JOINERS.get(lang, set())

    def word_at(i):
        return number_word(words[i], lang) if i < len(words) else None

    while n < len(words):
        entry = word_at(n)
        if entry is None and lang == "en" and words[n] == "a" and word_at(n + 1) and \
                word_at(n + 1).kind in ("hundred", "mult") and n + 1 not in breaks:
            entry = NumberWord(1, "unit")
        if entry is None:
            if words[n] in WEAK_ZERO.get(lang, ()):
                numbers.append(Number(Decimal(0), n, n, digit=True, weak=True))
            n += 1
            continue
        if entry.kind == "zero":
            numbers.append(Number(Decimal(0), n, n, digit=True))
            n += 1
            continue
        total, group, last, start, digit = Decimal(0), Decimal(0), None, n, entry.kind == "unit"
        mult_seen = None
        i = n
        while i < len(words):
            entry = word_at(i) if i > n else entry
            if entry is None and words[i] in joiners and i + 1 < len(words) and i + 1 not in breaks \
                    and last in ("hundreds", "hundred", "mult") and word_at(i + 1) \
                    and word_at(i + 1).kind in ("tens", "teen", "unit"):
                i += 1
                continue
            if entry is None and lang == "en" and words[i] == "a" and i > n:
                break
            if entry is None or (i > start and i in breaks):
                break
            kind = entry.kind
            if kind == "mult":
                if mult_seen is not None and entry.value >= mult_seen:
                    break
                total += (group or 1) * entry.value
                group, last, mult_seen = Decimal(0), "mult", entry.value
            elif kind == "hundred":
                if group >= 100 or last == "hundred":
                    break
                group, last = (group or 1) * 100, "hundred"
            elif kind == "zero":
                break
            else:
                allowed = _FOLLOWS["hundreds" if last == "mult" and group == 0 else last] if last != "mult" \
                    else _FOLLOWS[None]
                if kind not in allowed:
                    break
                group += Decimal(entry.value)
                last = kind
            i += 1
            if entry.ordinal:
                break
        if i == n:      # a word that is a number only before another one ("a" of "a hundred") stands alone
            n += 1
            continue
        value = total + group
        digit = digit and i == n + 1
        value, i = _fraction_after(words, i, value, lang, breaks)
        numbers.append(Number(value, start, i - 1, digit=digit and value == int(value)))
        n = i
    return numbers


def _fraction_after(words, i, value, lang, breaks):
    """(value, next index) with a decimal fraction or a half said after a whole number at words[i:] taken in."""
    if i in breaks:
        return value, i
    for phrase in _HALF_AFTER.get(lang, ()):
        if tuple(words[i:i + len(phrase)]) == phrase:
            return value + Decimal("0.5"), i + len(phrase)
    if i < len(words) and words[i] in _DECIMAL_POINT.get(lang, ()):
        digits, j = "", i + 1
        while j < len(words) and (number_word(words[j], lang) or NumberWord(None, "")).kind in ("unit", "zero"):
            digits += str(number_word(words[j], lang).value)
            j += 1
        if digits:
            return value + Decimal(f"0.{digits}"), j
    if i < len(words) and words[i] in _WHOLE_WORDS.get(lang, ()):
        fraction = parse_numbers(words[i + 1:i + 6], lang)
        if fraction and fraction[0].first == 0:
            j = i + 1 + fraction[0].last + 1
            place = next((places for stem, places in sorted(_FRACTION_PLACES[lang].items(), key=lambda s: -len(s[0]))
                          if j < len(words) and words[j].startswith(stem)), None)
            if place:
                return value + fraction[0].value / Decimal(10) ** place, j + 1
    return value, i


def letter_names(lang):
    """{spoken name of a letter: the letter} of the language's alphabets, with the usual other spellings."""
    prof = PROFILES.get(lang)
    names = {}
    for alphabet in (prof.letters.values() if prof else ()):
        for letter, name in alphabet.items():
            names.setdefault(name.replace(" ", ""), set()).add(letter)
    for name, letter in _OTHER_LETTER_NAMES.get(lang, {}).items():
        names.setdefault(name, set()).add(letter)
    return names


_OTHER_LETTER_NAMES = {
    "en": {"a": "a", "aye": "a", "cee": "c", "e": "e", "ef": "f", "ell": "l", "are": "r", "es": "s", "u": "u",
           "doubleu": "w", "wye": "y", "zed": "z", "i": "i", "o": "o"},
    "ru": {"эль": "л", "эр": "р", "бе": "б", "ве": "в", "ге": "г", "де": "д", "зе": "з", "пе": "п", "те": "т",
           "це": "ц", "же": "ж", "икс": "x", "игрек": "y", "аш": "h", "жи": "g", "дабл": "w"},
}
