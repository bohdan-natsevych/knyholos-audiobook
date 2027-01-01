"""CLAUDE CODE: How the written forms of a text can be spoken, by language: numbers and what they mean, acronyms, titles
and abbreviations; and what is said for a line (spoken_text), which is what is written except for a chapter heading
that is only a Roman numeral.

The clip checks (clip_check) compare a line with what speech recognition heard. A number is one unit (Num), read from digits
(digit_numbers) and from words (numbers) alike, with the signs that are spoken with it ("%", "$", "№", minus); one
function says whether heard words and numbers say it (says_number): the same meaning, or, for a number written in
digits, its digits one by one, in pairs, as a year, a time or a range. Titles and abbreviations have readings (forms);
acronyms are compared letter by letter (clip_check). A reading is only the same words said another way, so no word may
be left out for it.

Every rule is found by the form of the text and by the profile of the book's language (PROFILES), never by a word of
a particular book. A new spoken form or sign belongs into the profile.
"""
import functools
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

import config_store


@dataclass(frozen=True)
class Profile:
    """What a language says for written forms. `abbreviations`: (pattern, readings); `letters`: the spoken name of each
    letter, by alphabet; `weak_zero`: words for 0 that are also a letter or a sound ("oh"), a digit only beside other
    numbers; `marks`: (sign, words) of the signs said after a number ("%": "percent"), matched by stem
    (`stem_marks`, Russian case forms) or as the word with or without a plural "s"; `number_sign`, `sign_words`: words
    for "№" and minus before a number; `mark_abbreviations`: {abbreviation, normalized with its dot: sign} of signs
    written after a number («40 руб.»); `minor_units`: {sign of money: sign of its hundredth part} ("$": "¢");
    `count_words`: words after a number that say how many times (COUNT: "two times", «два раза»);
    `range_words`: a word between two numbers that makes them a pair ("ten to twelve"; "from" before it is a word of
    its own); `pair_words`: other words that may stand between the two numbers of a pair written in digits ("2-3":
    "two or three"); `time_words`, `minute_words`: words that may follow the hour and the minutes of a time; `point_words`: words between the whole
    part and the decimals of a decimal said by its digits ("six point seventy"); `fraction_joiners`: a word between a
    whole number and a fraction below one that add up («два и пять десятых»); `article`: the
    words around an ordinal said with them ("the fourth of July"); `denominators`: {word: n} of fractions ("half",
    «треть»); `decimal_comma`: whether "1,5" is a decimal; `roman_letter`: whether a lone I, V or X is a Roman
    numeral (in a Cyrillic text it is no word of its own); `foreign_letters`: a pattern of the letters of words that
    the language's transcripts write in its own alphabet, in a way nobody can foretell (Latin words of a Russian
    line), "" for none; `foreign_sounds`: the consonants of that alphabet in groups that such a spelling mixes up;
    `chapter`, `chapter_number`, `titled_number`: the word said before the number of a heading that is only a Roman
    numeral, the num2words arguments of that number, and whether its words begin with capitals."""
    code: str
    abbreviations: tuple
    letters: dict
    weak_zero: tuple
    marks: tuple
    number_sign: tuple
    sign_words: tuple
    mark_abbreviations: dict
    minor_units: dict
    count_words: tuple
    range_words: tuple
    pair_words: tuple
    time_words: tuple
    minute_words: tuple
    point_words: tuple
    fraction_joiners: tuple
    article: tuple
    denominators: dict
    decimal_comma: bool
    roman_letter: bool
    stem_marks: bool
    foreign_letters: str
    foreign_sounds: tuple
    chapter: str
    chapter_number: dict
    titled_number: bool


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


def _abbreviations(entries, units=()):
    """(compiled pattern, readings) of `entries` (written form, readings) and of `units`, written forms that are
    abbreviations only after a number («100 м», never in capitals: «28 М» is a letter): the dots of the written form may
    have a space after them, and the first letter of the others may be a capital (the start of a sentence). One in small letters may be glued to a number before it
    («5км», «1941г.», "30mph")."""
    out = []
    for (written, readings), unit in [(entry, False) for entry in entries] + [(entry, True) for entry in units]:
        body = r"\.\s?".join(re.escape(part) for part in written.rstrip(".").split("."))
        if written[0].isalpha() and not unit:
            body = f"[{written[0]}{written[0].upper()}]" + body[1:]
        dot = r"\." if written.endswith(".") else r"(?!\w)"
        before = r"(?:(?<=\d)|(?<=\d\s))" if unit else r"(?<![^\W\d_])(?<!\.)" if written[0].islower() \
            else r"(?<![\w.])"
        out.append((re.compile(rf"{before}{body}{dot}"), tuple(readings)))
    # The longest written forms first: «и т. д.» before «т.», "e.g." before "e".
    return tuple(sorted(out, key=lambda entry: -len(entry[0].pattern)))


# Units written in small letters ("30mph"); _RU_UNITS_AFTER_NUMBER are other words elsewhere («м-да»).
_EN_UNITS_WRITTEN = [("km", ("kilometres", "kilometers", "kilometre", "kilometer")),
                     ("kg", ("kilograms", "kilogram", "kilos")), ("cm", ("centimetres", "centimeters")),
                     ("mm", ("millimetres", "millimeters")), ("mph", ("miles per hour",)),
                     ("kph", ("kilometres per hour", "kilometers per hour")), ("lbs", ("pounds",))]
_RU_UNITS_AFTER_NUMBER = [("м", ("метров", "метр")), ("см", ("сантиметров", "сантиметр")),
                          ("мм", ("миллиметров", "миллиметр"))]


PROFILES = {
    "en": Profile(
        code="en",
        abbreviations=_abbreviations(_EN_ABBREVIATIONS := [
            ("Dr.", ("doctor", "drive")), ("St.", ("saint", "street")), ("Mr.", ("mister",)),
            ("Mrs.", ("missus", "misses")), ("Ms.", ("miz",)), ("Prof.", ("professor",)), ("Jr.", ("junior",)),
            ("Sr.", ("senior",)), ("Mt.", ("mount",)), ("Ave.", ("avenue",)), ("Rd.", ("road",)),
            ("Capt.", ("captain",)), ("Lt.", ("lieutenant",)), ("Sgt.", ("sergeant",)), ("Col.", ("colonel",)),
            ("Gen.", ("general",)), ("Gov.", ("governor",)), ("Rev.", ("reverend",)), ("vs.", ("versus",)),
            ("etc.", ("et cetera",)), ("e.g.", ("for example",)), ("i.e.", ("that is",)),
            ("approx.", ("approximately",)), ("&", ("and",)), ("OK", ("okay",)), *_EN_UNITS_WRITTEN]),
        letters={"latin": _EN_LETTERS}, weak_zero=("oh", "o"),
        marks=(("%", ("percent",)), ("%", ("per", "cent")), ("°C", ("degree", "celsius")),
               ("°F", ("degree", "fahrenheit")), ("°", ("degree",)), ("$", ("dollar",)), ("€", ("euro",)),
               ("£", ("pound",)), ("₽", ("ruble",)), ("₽", ("rouble",)), ("am", ("a", "m")), ("am", ("am",)),
               ("pm", ("p", "m")), ("pm", ("pm",)), ("¢", ("cent",)), ("p", ("penny",)), ("p", ("pence",)),
               ("kop", ("kopeck",)), ("kop", ("kopek",)), ("kop", ("copeck",))),
        number_sign=("number", "numbers"), sign_words=("minus", "negative"), mark_abbreviations={},
        minor_units={"$": "¢", "€": "¢", "£": "p", "₽": "kop"}, count_words=("time", "times"), range_words=("to", "through"), pair_words=("or",),
        time_words=("oclock", "hours"), minute_words=("minute", "minutes"), point_words=("point", "dot"), fraction_joiners=("and",), article=("the", "of"),
        denominators={"half": 2, "halves": 2, "quarter": 4, "quarters": 4},
        decimal_comma=False, roman_letter=False, stem_marks=False, foreign_letters="", foreign_sounds=(),
        chapter="Chapter", chapter_number={}, titled_number=True),
    "ru": Profile(
        code="ru",
        abbreviations=_abbreviations(_RU_ABBREVIATIONS := [
            ("т. е.", ("то есть",)), ("т. д.", ("так далее",)), ("т. п.", ("тому подобное",)),
            ("т. к.", ("так как",)), ("н. э.", ("нашей эры",)), ("г.", ("год", "город")), ("гг.", ("годы",)),
            ("в.", ("век",)), ("вв.", ("века",)), ("др.", ("другие",)), ("см.", ("смотри",)),
            ("стр.", ("страница",)), ("ул.", ("улица",)), ("д.", ("дом",)), ("кв.", ("квартира",)),
            ("руб.", ("рублей", "рубль")), ("коп.", ("копеек",)), ("проц.", ("процентов", "процент")), ("км", ("километров", "километр")),
            ("кг", ("килограммов", "килограмм")), ("ч.", ("час", "часть")), ("мин.", ("минут",)),
            ("сек.", ("секунд",)), ("им.", ("имени",)), ("св.", ("святой",)), ("проф.", ("профессор",)),
            ("акад.", ("академик",)), ("ст.", ("станция", "статья", "старший")), ("обл.", ("область",)),
            ("оз.", ("озеро",)), ("р.", ("река", "рубль")), ("напр.", ("например",)), ("рис.", ("рисунок",)),
            ("г-н", ("господин",)), ("г-жа", ("госпожа",)), ("д-р", ("доктор",)),
            ("км/ч", ("километров в час", "километра в час")), ("&", ("и",))], _RU_UNITS_AFTER_NUMBER),
        letters={"latin": _RU_LATIN_LETTERS, "cyrillic": _RU_LETTERS}, weak_zero=(),
        marks=(("%", ("процент",)), ("°C", ("градус", "цельси")), ("°F", ("градус", "фаренгейт")), ("°", ("градус",)),
               ("$", ("доллар",)), ("€", ("евро",)), ("£", ("фунт",)), ("₽", ("рубл",)), ("коп", ("копе",)),
               ("¢", ("цент",)), ("p", ("пенс",)), ("p", ("пенни",))),
        number_sign=("номер",), sign_words=("минус",),
        mark_abbreviations={"руб.": "₽", "р.": "₽", "проц.": "%", "коп.": "коп"},
        minor_units={"₽": "коп", "$": "¢", "€": "¢", "£": "p"}, count_words=("раз", "раза"), range_words=("до",), pair_words=("или",),
        time_words=("час", "часа", "часов"), minute_words=("минута", "минуты", "минут"), point_words=("запятая", "точка", "целых", "целая"),
        fraction_joiners=("и",), article=(),
        denominators={**dict.fromkeys(("половина", "половины", "половине", "половину", "половиной"), 2),
                      **dict.fromkeys(("треть", "трети", "третью", "третей"), 3),
                      **dict.fromkeys(("четверть", "четверти", "четвертью", "четвертей"), 4)},
        decimal_comma=True, roman_letter=True, stem_marks=True, foreign_letters="[A-Za-z]",
        foreign_sounds=("бп", "в", "ф", "гкх", "дт", "жзсцчшщ", "л", "м", "н", "р"),
        chapter="Глава", chapter_number={"to": "ordinal", "gender": "f"}, titled_number=False),
}


_GLUED_FORMS = {written for written, _ in _EN_ABBREVIATIONS + _RU_ABBREVIATIONS + _RU_UNITS_AFTER_NUMBER
                if re.fullmatch(r"[^\W\d_A-ZА-ЯЁ][^\W\d_]*\.?", written)}


def glued_unit(letters, dot=False):
    """Whether letters glued to a number before them (and a dot after them) are a unit or another abbreviation in small
    letters of a profile («5км», «1941г.»), so that the number is no code."""
    letters = letters.lower().replace("\u0451", "\u0435")
    return letters in _GLUED_FORMS or (dot and letters + "." in _GLUED_FORMS)


def profile(language):
    """The profile of the `language` setting's name (config_store.LANGUAGE_CODES), None for none."""
    return PROFILES.get(config_store.LANGUAGE_CODES.get(language))


# The endings that a number written in digits may have ("21st", "1960s", «5-ти», «426-й»): no letters of a code.
EN_ENDINGS = {"st", "nd", "rd", "th", "s"}
RU_ENDINGS = set("й я е ю м х и ь го му ми ти ть ой ый ий ая яя ое ее ые ие ом ем ым им ых их ую юю ья ье ьи ьей ри ре "
                 "ро ого его ому ему ыми ими ух ех мя".split())


def is_ending(letters):
    """Whether letters glued to a number are an ending of it rather than letters of a code or a word."""
    return letters.lower().replace("\u0451", "\u0435") in EN_ENDINGS | RU_ENDINGS


def is_range(lo, hi):
    """Whether two numbers joined by a dash are a range: no leading zero, and the first is the smaller. Other pairs of
    digit groups ("12-12", "05-12") are codes."""
    return not (len(lo) > 1 and lo[0] == "0") and not (len(hi) > 1 and hi[0] == "0") and int(lo) < int(hi)


# --- Written forms that are no numbers ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Form:
    """A written form at text[start:end]: `kind` "abbreviation" (with `readings`, base forms), "acronym" or "roman" (a
    Roman numeral, `value`; it may also be a word, as "MIX" is)."""
    start: int
    end: int
    kind: str
    readings: tuple = ()
    value: int = 0


# An acronym: 2-5 capital letters of one alphabet, a word of its own (not "DON'T"), with a possessive "'s" ("BBC's").
_ACRONYM = re.compile(r"(?<![\w.'\u2019])(?:[A-Z]{2,5}(?:['\u2019]s)?|[А-ЯЁ]{2,5})(?![\w]|['\u2019]\w)")
_ROMAN_FORM = r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
# A Roman numeral ("IX", "XII", "MCMXLI"): one of I, V, X in it, so that acronyms such as "CD" or "MD" stay words.
_ROMAN = re.compile(r"(?=.*[IVX])" + _ROMAN_FORM)
# A heading that is only a Roman numeral, with or without a dot: there "L" (50) and "C" are numerals too.
_NUMERAL_HEADING = re.compile(rf"(?=[IVXLCDM])({_ROMAN_FORM})\.?")
_ROMAN_TOKEN = re.compile(r"(?<![\w.'\u2019])[IVXLCDM]+(?![\w]|['\u2019]\w)")
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def roman_value(token):
    """The value of a Roman numeral (_ROMAN), None for another token."""
    if not token or not _ROMAN.fullmatch(token):
        return None
    return _roman_sum(token)


def _roman_sum(numeral):
    values = [_ROMAN_VALUES[letter] for letter in numeral]
    return sum(-v if n + 1 < len(values) and values[n + 1] > v else v for n, v in enumerate(values))


def numeral_value(text):
    """The value of a `text` that is only a Roman numeral, as a heading can be (_NUMERAL_HEADING), else None."""
    found = _NUMERAL_HEADING.fullmatch(text.strip())
    return _roman_sum(found[1]) if found else None


def spoken_text(row, language):
    """What is said for the line `row` (its "text" and "chapter_numeral") in `language` (a setting's name), which an
    engine gets and a clip is compared with: a chapter number that is only a Roman numeral (the mark
    "chapter_numeral", see book_structure.chapter_numerals) as chapter and number («Глава первая», "Chapter One"),
    every other line as written."""
    text, prof = row.get("text") or "", profile(language)
    value = numeral_value(text) if row.get("chapter_numeral") and prof else None
    if value is None:
        return text
    from num2words import num2words

    number = num2words(value, lang=prof.code, **prof.chapter_number)
    if prof.titled_number:
        number = re.sub(r"\w+", lambda word: word[0] if word[0] == "and" else word[0].capitalize(), number)
    return f"{prof.chapter} {number}"


def forms(text, language):
    """The abbreviations, acronyms and Roman numerals of `text` in `language` (a setting's name), in order, apart.
    In a run of words in capitals (a heading) no word is an acronym; a number word or a sign said after a number ("AM")
    in capitals is no acronym; a lone
    "I" is a numeral only after a word with a capital and before the end of a phrase ("World War I.")."""
    prof = profile(language)
    if prof is None:
        return []
    found, taken = [], []

    def add(form):
        if all(form.end <= s or form.start >= e for s, e in taken):
            taken.append((form.start, form.end))
            found.append(form)

    def word_before(start):
        m = re.search(r"([^\W\d_]+)\W*$", text[:start])
        return m.group(1) if m else ""

    def capitals_beside(start, end):
        before, after = re.search(r"([^\W\d_]+)\s+$", text[:start]), re.match(r"\s+([^\W\d_]+)", text[end:])
        return any(m and len(m.group(1)) > 1 and m.group(1).isupper() for m in (before, after))

    for pattern, readings in prof.abbreviations:
        for m in pattern.finditer(text):
            add(Form(m.start(), m.end(), "abbreviation", readings))
    for m in _ROMAN_TOKEN.finditer(text):
        token, value = m.group(), roman_value(m.group())
        if value is None:
            continue
        if len(token) == 1 and not prof.roman_letter:
            before = word_before(m.start())
            if not before[:1].isupper() or (token == "I" and not re.match(r"\s*([.,;:!?)\]]|$)", text[m.end():])):
                continue
        if len(token) == 1 and prof.roman_letter and re.match(r"\s+[a-z]", text[m.end():]):
            continue    # a word of a Latin phrase («I love you»)
        add(Form(m.start(), m.end(), "roman", value=value))
    signs = {words[0] for _, words in prof.marks if len(words) == 1}
    for m in _ACRONYM.finditer(text):
        word = m.group().lower().replace("\u0451", "\u0435")
        if not capitals_beside(m.start(), m.end()) and number_word(word, prof.code) is None and word not in signs:
            add(Form(m.start(), m.end(), "acronym"))
    return sorted(found, key=lambda form: form.start)


def letter_names(lang):
    """{spoken name of a letter: the letters it names} of the language's alphabets, with the usual other spellings."""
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


# --- Numbers --------------------------------------------------------------------------------------------------------

# Pieces of a number said in parts: the words or the dash between the two numbers of a pair, and the word for the
# decimal point.
JOIN, POINT = "-", "."


@dataclass(frozen=True)
class Num:
    """A number of a text. `value`: a Fraction (its size; `sign` "-" for a negative one), None for a pair or a time;
    `digits`: how the text writes it in digits ("0023", "5.30"), "" for words; `kind` "num", "pair" (two numbers joined
    by a dash or a range word, `parts`), "time" (`parts` hour and minutes) or "groups" (three digit groups or more);
    `mark` a sign said with it ("%", "$", "№", "°C", "am", "s" of a decade); `glued` a Russian word fused to it
    («5-летний»); `ending` the letters of its ending as written ("st", «м» of «5-м»), which say nothing of its value;
    `after_dash`: the second number of a transcript's pair, which it has as two numbers ("1-2": clip_check._units); `time`: a decimal in digits that may be a time ("5.30"); `weak`: a weak zero ("oh"); `code`: a
    pair of digit groups that is no range ("12-12")."""
    value: Fraction = None
    digits: str = ""
    kind: str = "num"
    parts: tuple = ()
    sign: str = ""
    mark: str = ""
    glued: str = ""
    ending: str = ""
    after_dash: bool = False
    ordinal: bool = False
    time: bool = False
    weak: bool = False
    code: bool = False

    @property
    def body(self):
        if self.kind == "pair":
            return f"{self.parts[0].body}-{self.parts[1].body}"
        if self.kind == "time":
            return f"{self.parts[0].body}:{self.parts[1].digits}"
        if self.kind == "groups":
            return "-".join(part.body for part in self.parts)
        if self.value.denominator == 1 and len(self.digits) > 1 and self.digits[0] == "0":
            return self.digits
        return str(self.value)

    @property
    def key(self):
        """What the number says: two numbers with the same key say the same."""
        return self.sign + self.body + (f" {self.mark}" if self.mark else "") + (f"+{self.glued}" if self.glued else "")


def _whole(digits):
    return Num(Fraction(int(digits)), digits)


def _parts_of(text, prof):
    """The Num of one digit group (_NUMBER) as written."""
    if ":" in text:
        hour, minutes = text.split(":")
        return Num(kind="time", parts=(_whole(hour), _whole(minutes)), digits=text)
    if text[-1] in _VULGAR:
        return Num(int(text[:-1] or 0) + _VULGAR[text[-1]])
    if " " in text and "/" in text:
        whole, fraction = text.split()
        a, b = fraction.split("/")
        return Num(int(whole) + Fraction(int(a), int(b)))
    if "/" in text:
        a, b = text.split("/")
        return Num(Fraction(int(a), int(b)), text) if int(b) else _whole(a + b)
    if re.fullmatch(r"\d{1,3}(?:[,\u00a0\u202f ]\d{3})+", text):
        return _whole(re.sub(r"\D", "", text))
    m = re.fullmatch(r"(\d+)[.,](\d+)", text)
    if m:
        whole, fraction = m.groups()
        time = (text[len(whole)] == "." or prof.decimal_comma) and len(fraction) == 2 and int(fraction) < 60 \
            and int(whole) < 25
        return Num(Fraction(Decimal(f"{whole}.{fraction}")), text, time=time)
    return _whole(text)


# The fractions written as one character ("2½"), and a whole number with a fraction after a space ("3 1/2").
_VULGAR = {"½": Fraction(1, 2), "¼": Fraction(1, 4), "¾": Fraction(3, 4), "⅓": Fraction(1, 3), "⅔": Fraction(2, 3),
           "⅛": Fraction(1, 8), "⅜": Fraction(3, 8), "⅝": Fraction(5, 8), "⅞": Fraction(7, 8)}
VULGAR_FRACTION = re.compile(rf"\d*[{''.join(_VULGAR)}]")
_NUMBER = (r"(?:[1-9]\d{0,2}(?:[,\u00a0\u202f ]\d{3})+(?!\d|[.,]\d)|\d{1,2}:\d{2}(?!\d)|\d*[" + "".join(_VULGAR)
           + r"]|\d+ [1-9]/\d{1,2}(?![\d/])|\d+/\d+|\d+(?:{sep}\d+)?)")
_DASH = r"(?:\s?[-\u2010\u2011\u2013\u2014]\s?|:(?!\d{2}(?!\d)))"


def _digits_pattern(prof):
    number = _NUMBER.replace("{sep}", "[.,]" if prof.decimal_comma else r"\.")
    return re.compile(
        r"(?P<sign>(?<![\w.,\d])[-\u2212\u2013](?=[$€£₽]?\d))?"
        r"(?P<pre>[$€£₽]|№\s?|#(?=\d)|Nos?\.\s?)?"
        rf"(?<![^\W_])(?P<body>{number}(?:{_DASH}{number})*)"
        r"(?P<suffix>-?[^\W\d_]+|['\u2019]s(?![^\W\d_]))?"
        r"(?P<post>\s?(?:%|°\s?[CF](?![^\W\d_])|°|€|₽|\$|£|¢" + (r"|(?i:[ap]\.?m\.?)(?![^\W_])" if prof.code == "en" else "")
        + r"))?")


_PATTERNS = {code: _digits_pattern(prof) for code, prof in PROFILES.items()}
_PRE_MARKS = {"$": "$", "€": "€", "£": "£", "₽": "₽", "№": "№", "#": "№", "no.": "№", "nos.": "№"}
# The signs written with a number and said as words ("$", "%", "°", "№"), of every language.
NUMBER_SIGNS = frozenset(ch for sign in (*_PRE_MARKS, *(mark for prof in PROFILES.values() for mark, _ in prof.marks))
                         for ch in sign if not ch.isalnum() and ch != ".")


def digit_numbers(text, language):
    """The numbers written in digits in `text`: [(start, end, Num)], in order. A number takes the signs written with
    it, its ending ("21st", «5-ти»; "s" of a decade is its mark) and a Russian word fused to it by a hyphen
    («5-летний»); two groups joined by a dash are a pair, more are groups."""
    prof = profile(language)
    if prof is None:
        return []
    out = []
    for m in _PATTERNS[prof.code].finditer(text):
        pieces = [_parts_of(p, prof) for p in re.split(_DASH, m.group("body"))]
        if len(pieces) == 1:
            num = pieces[0]
        elif len(pieces) == 2:
            lo, hi = pieces
            num = Num(kind="pair", parts=(lo, hi), digits=m.group("body"),
                      code=bool(lo.digits.isdigit() and hi.digits.isdigit() and not is_range(lo.digits, hi.digits)))
        else:
            num = Num(kind="groups", parts=tuple(pieces), digits=m.group("body"))
        end = m.end("body")
        suffix = m.group("suffix") or ""
        letters = suffix.lstrip("-").lower().replace("\u0451", "\u0435")
        consumed = bool(suffix)
        if suffix and not suffix.startswith("-") and glued_unit(letters, text[m.end("suffix"):][:1] == "."):
            consumed = False    # a unit glued to the number («100м»)
        elif suffix and prof.code == "en" and letters in ("st", "nd", "rd", "th"):
            num = replace(num, ordinal=True, ending=letters)
        elif suffix and prof.code == "en" and letters in ("s", "'s", "\u2019s"):
            num = replace(num, mark="s")
        elif suffix and prof.code == "en" and letters in ("am", "pm"):
            num = replace(num, mark=letters)
        elif suffix and prof.code == "ru" and letters in RU_ENDINGS:
            num = replace(num, ending=letters)
        elif suffix.startswith("-") and prof.code == "ru" and len(letters) >= 4 and re.fullmatch(r"[а-я]+", letters):
            num = replace(num, glued=letters)
        else:
            consumed = False
        if consumed:
            end = m.end("suffix")
        if m.group("post") and (consumed or not suffix):
            post = m.group("post").replace(" ", "")
            num, end = replace(num, mark=post if "°" in post else post.replace(".", "").lower()), m.end("post")
        start = m.start("body")
        if m.group("pre"):
            num, start = replace(num, mark=_PRE_MARKS[m.group("pre").strip().lower()]), m.start("pre")
        if m.group("sign"):
            num, start = replace(num, sign="-"), m.start("sign")
        out.append((start, end, num))
    return out


# Number words in every form that a language gives them («сорока двух», «полутора», "forty-second"), so that a number
# said in any case and any way is read to its value.

@dataclass(frozen=True)
class NumberWord:
    """A number word: `value`, `kind` ("zero", "unit" 1-9, "teen" 10-19, "tens" 20-90, "hundreds" 100-900 written as
    one word, "hundred": a word that multiplies what stands before it by 100, "mult" 1000 and up, "half": a number
    and a half such as «полтора», "adverb": a number of its own with its `mark`, "twice" or «вдвоём»), whether it is an
    ordinal, which ends a number, and a plural ("sixties")."""
    value: object
    kind: str
    ordinal: bool = False
    plural: bool = False
    mark: str = ""


def _kind(value):
    return ("zero" if value == 0 else "unit" if value < 10 else "teen" if value < 20 else "tens" if value < 100
            else "hundreds" if value < 1000 else "mult")


def _lexicon(cardinals, ordinals, extra=()):
    """{word: NumberWord} from {value: "forms ..."} of cardinals and ordinals, and (word, NumberWord) extras."""
    words = {}
    for table, ordinal in ((cardinals, False), (ordinals, True)):
        for value, forms_ in table.items():
            for word in forms_.split():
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
    1000: "тысяча тысячи тысяче тысячу тысячей тысячею тысяч тысячам тысячами тысячах тыс",
    10**6: "миллион миллиона миллиону миллионом миллионе миллионы миллионов миллионам миллионами миллионах млн",
    10**9: "миллиард миллиарда миллиарду миллиардом миллиарде миллиарды миллиардов миллиардам миллиардами "
           "миллиардах млрд",
    10**12: "триллион триллиона триллиону триллионом триллионе триллионы триллионов триллионам триллионами "
            "триллионах трлн"}
# Collective numerals count people («двое», «пятерых»): the cardinal's value. «сотня», «десятки»: scale words.
_RU_COLLECTIVE = {2: "двое двоих двоим двоими", 3: "трое троих троим троими",
                  **{value: f"{stem}о {stem}ых {stem}ым {stem}ыми" for value, stem in (
                      (4, "четвер"), (5, "пятер"), (6, "шестер"), (7, "семер"), (8, "восьмер"), (9, "девятер"),
                      (10, "десятер"))}}
_RU_SCALE_WORDS = {10: "десяток десятка десятку десятком десятки десятков десяткам десятками десятках",
                   100: "сотня сотни сотне сотню сотней сотен сотням сотнями сотнях"}
_RU_ORDINALS = {value: " ".join(stem + ending for ending in _RU_ADJECTIVE) for value, stem in _RU_ORDINAL_STEMS.items()}
_RU_ORDINALS[3] = "третий третья третье третьего третьему третьим третьем третью третьей третьи третьих третьими"

_EN_UNITS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen " \
            "seventeen eighteen nineteen".split()
_EN_TENS = {20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty",
            90: "ninety"}
_EN_ORDINAL_UNITS = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth " \
                    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()
_EN_CARDINALS = {**dict(enumerate(_EN_UNITS)), **_EN_TENS, 12: "twelve dozen", 1000: "thousand", 10**6: "million",
                 10**9: "billion", 10**12: "trillion"}
_EN_ORDINALS = {**dict(enumerate(_EN_ORDINAL_UNITS)), **{n: word[:-1] + "ieth" for n, word in _EN_TENS.items()},
                100: "hundredth", 1000: "thousandth", 10**6: "millionth", 10**9: "billionth"}
# Plurals say a decade or a set ("the sixties", "F sixteens", "the two thousands"): the number with the mark "s".
# "ones" is a word.
_EN_PLURALS = [(word + ("es" if word.endswith("x") else "s"), NumberWord(n, _kind(n), plural=True))
               for n, word in enumerate(_EN_UNITS) if n > 1] + \
              [(word[:-1] + "ies", NumberWord(n, "tens", plural=True)) for n, word in _EN_TENS.items()] + \
              [("hundreds", NumberWord(100, "hundred", plural=True)), ("dozen", NumberWord(12, "mult")),
               ("dozens", NumberWord(12, "mult", plural=True))] + \
              [(word + "s", NumberWord(n, "mult", plural=True)) for n, word in ((1000, "thousand"), (10**6, "million"),
                                                                              (10**9, "billion"), (10**12, "trillion"))]

_NUMBER_WORDS = {
    "ru": _lexicon(_RU_CARDINALS, _RU_ORDINALS, [
        (w, NumberWord(Fraction(3, 2), "half")) for w in ("полтора", "полторы", "полутора")]
        + [(w, NumberWord(150, "hundreds")) for w in ("полтораста", "полутораста")]
        + [(w, NumberWord(v, _kind(v))) for v, forms_ in _RU_COLLECTIVE.items() for w in forms_.split()]
        + [(w, NumberWord(v, "mult")) for v, forms_ in _RU_SCALE_WORDS.items() for w in forms_.split()]),
    "en": _lexicon(_EN_CARDINALS, _EN_ORDINALS, [("hundred", NumberWord(100, "hundred")),
                                                     ("hundredth", NumberWord(100, "hundred", ordinal=True))] + _EN_PLURALS),
}
# Counting adverbs: how many times ("twice", «дважды», mark COUNT, as "two times", «два раза») and how many together
# («вдвоём», mark TOGETHER); a number of their own, no other kind of number.
COUNT, TOGETHER = "×", "together"
_ADVERBS = {"en": {"once": (1, COUNT), "twice": (2, COUNT), "thrice": (3, COUNT)},
            "ru": {"дважды": (2, COUNT), "трижды": (3, COUNT), "четырежды": (4, COUNT),
                   **{word: (n, TOGETHER) for n, word in enumerate(
                       "вдвоем втроем вчетвером впятером вшестером всемером ввосьмером вдевятером вдесятером".split(),
                       start=2)}}}
for _lang, _words in _ADVERBS.items():
    _NUMBER_WORDS[_lang].update({w: NumberWord(v, "adverb", mark=mark) for w, (v, mark) in _words.items()})
# Plurals of scale words at the start of a number say many of them ("thousands", «миллионы людей», «десятки»): the
# scale's value with the mark "s"; after a number they multiply it («две тысячи»). «тысячи» and «сотни» are also the
# singular («около тысячи»), which a transcript has for «тысяча» too: they are no plural here.
_SCALE_PLURALS = {"en": {"dozens", "hundreds", "thousands", "millions", "billions", "trillions"},
                  "ru": set("десятки десятков десяткам десятками десятках сотен сотням сотнями сотнях тысяч "
                            "тысячам тысячами тысячах миллионы миллионов миллионам миллионами миллионах миллиарды "
                            "миллиардов миллиардам миллиардами миллиардах триллионы триллионов триллионам триллионами "
                            "триллионах".split())}
# Plurals that are a noun of their own after the second of two numbers ("in 1941-1945 millions died", also of a year said
# in two, "nineteen forty-five"), which they do not multiply. The Russian ones in _AFTER_TWO_TO_FOUR do after a number
# under a thousand that asks for this form («2-3 тысячи»).
_NOUN_PLURALS = {"en": _SCALE_PLURALS["en"],
                 "ru": {"десятки", "сотни", "тысячи", "миллионы", "миллиарды", "триллионы"}}
_AFTER_TWO_TO_FOUR = {"сотни", "тысячи"}
# Number words that are also other words («семью»: "family" or 7): a number only where the other text says one.
AMBIGUOUS = {"ru": {"семью"}, "en": set()}
# Words that may stand inside a number: "one hundred and five", "a hundred".
_NUMBER_JOINERS = {"en": {"and"}, "ru": set()}
# Decimal fractions: the word after the whole number, and the words that name the place of the last digit.
_DECIMAL_POINT = {"en": {"point"}, "ru": {"запятая"}}
_WHOLE_WORDS = {"ru": {"целая", "целых", "целой", "целую"}, "en": set()}
_FRACTION_PLACES = {"ru": {"десят": 1, "сот": 2, "тысячн": 3, "десятитысячн": 4}, "en": {}}
_HALF_AFTER = {"ru": [("с", "половиной")], "en": [("and", "a", "half")]}
# The forms of a Russian ordinal that name parts of a whole after a cardinal (Reader.denominator).
_RU_FRACTION_ENDINGS = ("ых", "ая", "ой", "ую", "ыми", "ым")
# Scale words written short, with a dot after them that is no stop («5 тыс. рублей»).
_SCALE_ABBREVIATIONS = {"ru": {"тыс", "млн", "млрд"}}
# Which kinds may follow which inside one group below a thousand.
_FOLLOWS = {None: {"hundreds", "tens", "teen", "unit", "half"}, "hundreds": {"tens", "teen", "unit"},
            "hundred": {"tens", "teen", "unit"}, "tens": {"unit"}, "teen": set(), "unit": set(), "half": set()}


def number_word(word, lang):
    """The NumberWord of a normalized word, None for a word that is no number."""
    return _NUMBER_WORDS.get(lang, {}).get(word)


def numbers(items, gaps, lang, weak=False):
    """The numbers of a text whose `items` are normalized words (str), numbers in digits (Num, digit_numbers) and
    None for anything else (an identifier, an abbreviation): [(first item, last item, Num)], in order. `gaps`: what
    stands before each item, "" (a space, or a hyphen without spaces as in "fifty-one"), "dash" (one with spaces, or a
    long one: no compound number goes across it), "comma" or "stop" (other punctuation). A number takes its sign word,
    "the" and "of" of an ordinal, a scale word ("5 тысяч"), a denominator ("two thirds"), the words of its mark ("five
    percent"), and joins a second number by a range word into a pair (two number words joined by a dash are two
    numbers, «девять – девять», as written in digits they are a pair: digit_numbers). `weak`: the text is a transcript: a weak
    zero ("oh") beside a number is 0, it has no pairs (a pair of the line is said by two numbers, says_number), and
    "point" without a whole number before it is a word ("at that point two men"). The dot after a scale word written
    short («5 тыс. рублей») is no stop."""
    prof = PROFILES.get(lang)
    if prof is None:
        return [(n, n, item) for n, item in enumerate(items) if isinstance(item, Num)]
    stops = {k for k, gap in enumerate(gaps) if gap == "stop" and not (k and items[k - 1] in _SCALE_ABBREVIATIONS.get(
        lang, ())) or gap == "comma" and not (_scale(items, k, lang) or _scale(items, k - 1, lang))}
    reader = _Reader(items, gaps, stops, prof, weak)
    out, n = [], 0
    while n < len(items):
        found = reader.number_at(n)
        if found is None and weak and items[n] in prof.weak_zero and (
                out and out[-1][1] == n - 1 and n not in stops
                or n + 1 not in stops and reader.core(n + 1) is not None):
            found = (n, n, Num(Fraction(0), weak=True))
        if found:
            out.append(found)
            n = found[1] + 1
        else:
            n += 1
    return out


def _scale(items, k, lang):
    """Whether items[k] is a word that multiplies the number before it ("thousand", «тысяч»)."""
    entry = number_word(items[k], lang) if 0 <= k < len(items) and isinstance(items[k], str) else None
    return entry is not None and entry.kind == "mult"


def _is_noun_after(word, value, lang):
    """Whether a plural scale word after the second number `value` of two is a noun (_NOUN_PLURALS)."""
    counted = word in _AFTER_TWO_TO_FOUR and value < 1000 and value % 10 in (2, 3, 4) and value % 100 not in (12, 13, 14)
    return word in _NOUN_PLURALS[lang] and not counted


class _Reader:
    """Reads the numbers of `items` (numbers); `weak`: of a transcript."""

    def __init__(self, items, gaps, stops, prof, weak=False):
        self.items, self.gaps, self.stops, self.prof, self.lang = items, gaps, stops, prof, prof.code
        self.weak = weak

    def word(self, i):
        return self.items[i] if 0 <= i < len(self.items) and isinstance(self.items[i], str) else None

    def joined(self, i):
        """Whether items[i] continues what stands before it."""
        return i < len(self.items) and i not in self.stops

    def after_number(self, i):
        """Whether a number word stands right before items[i], as in a year ("nineteen forty-five")."""
        return self.joined(i) and number_word(self.word(i - 1), self.lang) is not None

    def number_at(self, n):
        """(n, last item, Num) of the number that begins at items[n], None for none."""
        prof, i = self.prof, n
        sign = self.word(i) in prof.sign_words and self.joined(i + 1)
        i += sign
        number_sign = self.word(i) in prof.number_sign and self.joined(i + 1)
        i += number_sign
        article = bool(prof.article) and self.word(i) == prof.article[0] and self.joined(i + 1)
        i += article
        if i > n and not self.joined(i):
            return None
        core = self.core(i)
        if core is None:
            return None
        last, num = core
        if not num.ordinal and num.kind == "num":
            last, num = self.denominator(last, num)
            last, num = self.fraction_added(last, num)
        if not self.weak and num.kind != "pair" and self.joined(last + 1):
            j = last + 2 if self.word(last + 1) in prof.range_words and self.joined(last + 2) else None
            second = self.core(j) if j is not None else None
            if second:
                last, num = second[0], Num(kind="pair", parts=(num, second[1]))
        last, num = self.marks(last, num)
        if article and self.word(last + 1) == prof.article[1] and self.joined(last + 1):
            last += 1
        if article and not num.ordinal:
            return None
        if sign:
            num = replace(num, sign="-")
        if number_sign:
            num = replace(num, mark="№")
        return n, last, num

    def core(self, i):
        """(last item, Num) of a number in digits or words that begins at items[i], with its scale words."""
        if i >= len(self.items):
            return None
        item = self.items[i]
        if isinstance(item, Num):
            last, num = i, item
        elif isinstance(item, str):
            found = self.words_number(i)
            if found is None:
                d = self.prof.denominators.get(item)
                if d is None:
                    return None
                return i, Num(Fraction(1, d))
            last, num = found
        else:
            return None
        # A scale word after digits multiplies them, "hundred" too ("5 hundred"); after a pair in digits its second
        # number, as a pair in words reads ("10-15 thousand": 10 and 15,000, as "ten to fifteen thousand"), unless it is
        # a noun (_is_noun_after).
        while not num.ordinal and num.kind in ("num", "pair") and self.joined(last + 1) and (
                _scale(self.items, last + 1, self.lang) or isinstance(item, Num) and self.word(last + 1)
                and (number_word(self.word(last + 1), self.lang) or NumberWord(0, "")).kind == "hundred"):
            factor, hi = number_word(self.items[last + 1], self.lang).value, num.parts[1] if num.kind == "pair" else num
            if hi.ordinal or hi.kind != "num" or (num.kind == "pair" or num.after_dash or self.after_number(i)) \
                    and _is_noun_after(self.items[last + 1], hi.value, self.lang):
                break
            if num.kind == "pair":
                num = replace(num, parts=(num.parts[0], replace(hi, value=hi.value * factor, digits="")))
            else:
                num = replace(num, value=num.value * factor, digits="")
            last += 1
        return last, num

    def denominator(self, last, num):
        """A fraction said with a denominator after a cardinal: "two thirds", «две трети», "one half"."""
        word = self.word(last + 1)
        if word is None or not self.joined(last + 1):
            return last, num
        d = self.prof.denominators.get(word)
        if d is None and self.lang == "en":
            entry = number_word(word[:-1] if word.endswith("s") else word, self.lang)
            d = entry.value if entry and entry.ordinal and entry.kind in ("unit", "teen", "tens") and entry.value > 2 \
                else None
        elif d is None and self.lang == "ru" and word.endswith(_RU_FRACTION_ENDINGS):
            # «две пятых», «одна пятая», «пять десятых»: an ordinal in these forms after a cardinal names its parts.
            entry = number_word(word, self.lang)
            d = entry.value if entry and entry.ordinal and entry.value > 2 else None
        return (last + 1, replace(num, value=num.value / d, digits="")) if d else (last, num)

    def fraction_added(self, last, num):
        """A whole number and a fraction below one joined by a word that adds them («два и пять десятых", "two and
        three quarters")."""
        k = last + 1
        if num.value.denominator != 1 or self.word(k) not in self.prof.fraction_joiners or not self.joined(k + 1):
            return last, num
        second = self.core(k + 1)
        if second is None or second[1].kind != "num" or second[1].ordinal:
            return last, num
        end, part = self.denominator(*second)
        if not 0 < part.value < 1:
            return last, num
        return end, replace(num, value=num.value + part.value, digits="")

    def marks(self, last, num):
        """The number with the sign said or written after it ("five percent", "seven p m", «40 руб.»)."""
        written = self.prof.mark_abbreviations.get(self.word(last + 1)) if self.joined(last + 1) else None
        if written:
            return last + 1, replace(num, mark=num.mark or written)
        if self.joined(last + 1) and self.word(last + 1) in self.prof.count_words and not num.mark:
            return last + 1, replace(num, mark=COUNT)
        for mark, words in self.prof.marks:
            k = last + 1
            # A sign spelled by letters ("p.m.") has a dot between them.
            if all((self.joined(k + m) or (m and len(w) == 1 and k + m < len(self.items)))
                   and self.word(k + m) and self.mark_word(self.word(k + m), w) for m, w in enumerate(words)):
                return last + len(words), replace(num, mark=num.mark or mark)
        return last, num

    def mark_word(self, word, stem):
        if self.prof.stem_marks:
            return word.startswith(stem) and len(word) - len(stem) <= 3
        return word in (stem, stem + "s")

    def words_number(self, i):
        """(last item, Num) of a number said in words that begins at items[i], None for none."""
        lang, word, stops = self.lang, self.word, self.stops

        def entry_at(k):
            return number_word(word(k), lang) if word(k) else None

        entry = entry_at(i)
        if entry is None:
            if word(i) == "a" and self.joined(i + 1) and (
                    (entry_at(i + 1) and entry_at(i + 1).kind in ("hundred", "mult")) or self.prof.denominators.get(
                    word(i + 1)) or (entry_at(i + 1) and entry_at(i + 1).ordinal and entry_at(i + 1).value > 2)):
                if entry_at(i + 1) and entry_at(i + 1).kind in ("hundred", "mult"):
                    entry = NumberWord(1, "unit")
                else:
                    return i, Num(Fraction(1))
            elif word(i) in _DECIMAL_POINT.get(lang, ()) and not self.weak:
                value, k = self.fraction_after(i, Fraction(0))
                return (k - 1, Num(value)) if k > i else None
            else:
                return None
        if entry.kind == "zero":
            value, k = self.fraction_after(i + 1, Fraction(0))
            return k - 1, Num(value)
        if entry.kind == "adverb":
            return i, Num(Fraction(entry.value), mark=entry.mark)
        if word(i) in _SCALE_PLURALS.get(lang, ()):
            return i, Num(Fraction(entry.value), mark="s")
        total, group, last_kind, mult_seen, k = Fraction(0), Fraction(0), None, None, i
        ordinal = plural = False
        joiners = _NUMBER_JOINERS.get(lang, set())
        while k < len(self.items):
            current = entry if k == i else entry_at(k)
            if current is None and word(k) in joiners and self.joined(k + 1) and last_kind in (
                    "hundreds", "hundred", "mult") and entry_at(k + 1) and entry_at(k + 1).kind in (
                    "tens", "teen", "unit"):
                k += 1
                continue
            if current is None or (k > i and (k in stops or self.gaps[k] == "dash")):
                break
            kind = current.kind
            if k > i and self.after_number(i) and _is_noun_after(word(k), total + group, lang):
                break
            if kind == "mult":
                if mult_seen is not None and current.value >= mult_seen:
                    break
                total += (group or 1) * current.value
                group, last_kind, mult_seen = Fraction(0), "mult", current.value
            elif kind == "hundred":
                if group >= 100 or last_kind == "hundred":
                    break
                group, last_kind = (group or 1) * 100, "hundred"
            elif kind == "zero":
                break
            else:
                allowed = _FOLLOWS[None] if last_kind == "mult" else _FOLLOWS[last_kind]
                if kind not in allowed:
                    break
                group += Fraction(current.value)
                last_kind = kind
            ordinal, plural = current.ordinal, current.plural
            k += 1
            if current.ordinal or current.plural:
                break
        value, end = (total + group, k) if ordinal or plural else self.fraction_after(k, total + group)
        return end - 1, Num(value, ordinal=ordinal, mark="s" if plural else "")

    def fraction_after(self, i, value):
        """(value, next item) with a decimal fraction or a half said after a whole number at items[i:] taken in."""
        lang, word = self.lang, self.word
        if not self.joined(i):
            return value, i
        for phrase in _HALF_AFTER.get(lang, ()):
            if all(word(i + m) == w for m, w in enumerate(phrase)):
                return value + Fraction(1, 2), i + len(phrase)
        if word(i) in _DECIMAL_POINT.get(lang, ()):
            digits, j = "", i + 1
            while self.joined(j) and word(j) and (
                    self.weak and word(j) in self.prof.weak_zero
                    or (number_word(word(j), lang) or NumberWord(0, "")).kind in ("unit", "zero")):
                digits += str((number_word(word(j), lang) or NumberWord(0, "zero")).value)
                j += 1
            if digits:
                return value + Fraction(Decimal(f"0.{digits}")), j
        if word(i) in _WHOLE_WORDS.get(lang, ()):
            fraction = self.words_number(i + 1) if self.joined(i + 1) else None
            if fraction:
                j = fraction[0] + 1
                place = next((places for stem, places in sorted(_FRACTION_PLACES[lang].items(), key=lambda s: -len(s[0]))
                              if word(j) and word(j).startswith(stem)), None)
                if place:
                    return value + fraction[1].value / 10 ** place, j + 1
        return value, i


@functools.lru_cache(maxsize=1 << 14)
def _says_pieces(num, pieces):
    """Whether the heard `pieces` (digit strings, JOIN, ("value", v); a tuple) read the number `num` written in digits
    by its digits: as a whole, one by one, in pairs after a first group of one or two digits ("nineteen forty-one", "two
    fourteen"; a pair with a leading zero is said digit by digit, "nineteen oh five"); a time as its hour and minutes
    ("seven oh five", nothing for ":00", "fourteen hundred" for "14:00"); a pair, or two numbers joined by a slash
    ("24/7"), as both numbers, its second year also in full ("1914-18": "1914 to 1918"), with or without a word between
    them, a code of two digit groups also as one number ("555-0142": "5550142"); groups one after another; leading zeros and then the rest ("0600": "oh six hundred"); a decimal as its whole
    part, the point word (POINT) and its decimals, or without the point when it has two decimals or more ("six
    seventy" for "6.70")."""
    if num.kind == "pair":
        lo, hi = num.parts
        if num.code and pieces == (lo.digits + hi.digits,):
            return True
        his = [hi]
        if lo.digits.isdigit() and hi.digits.isdigit() and len(hi.digits) < len(lo.digits):
            full = lo.digits[:len(lo.digits) - len(hi.digits)] + hi.digits
            if int(full) > int(lo.digits):
                his.append(_whole(full))
        for k in range(1, len(pieces)):
            join = pieces[k] == JOIN
            if (join or num.digits) and _says_pieces(lo, pieces[:k]) \
                    and any(_says_pieces(h, pieces[k + join:]) for h in his):
                return True
        return False
    if num.kind == "time":
        return _says_time(num.parts[0], num.parts[1].digits, pieces)
    if num.kind == "groups":
        return _says_groups(num.parts, pieces)
    if num.value.denominator != 1:
        if pieces == (("value", str(num.value)),):
            return True
    elif len(pieces) == 1 and pieces[0] == (num.digits if num.digits.isdigit() else str(num.value)):
        return True
    digits = num.digits
    slash = re.fullmatch(r"(\d+)/(\d+)", digits)
    if slash:   # "24/7", "9/11", "1941/42" said as two numbers
        return _says_pieces(Num(kind="pair", parts=(_whole(slash[1]), _whole(slash[2])), digits=digits), pieces)
    if digits.isdigit() and len(digits) >= 2:
        if pieces == tuple(digits):
            return True
        rest = digits.lstrip("0")
        if rest and len(rest) < len(digits) and pieces == ("0",) * (len(digits) - len(rest)) + (rest,):
            return True     # "0600": "oh six hundred"
        if len(digits) >= 3:
            first = len(digits) % 2 or 2
            groups = [digits[:first]] + [digits[k:k + 2] for k in range(first, len(digits), 2)]
            if pieces == tuple(d for g in groups for d in (list(g) if g[0] == "0" else [g])):
                return True
    decimal = re.fullmatch(r"(\d+)[.,](\d+)", digits)
    if decimal:
        whole, fraction = decimal.groups()
        if num.time and _says_time(_whole(whole), fraction, pieces):
            return True
        if POINT in pieces:
            k = pieces.index(POINT)
            return (_says_pieces(_whole(whole), pieces[:k]) or not pieces[:k] and int(whole) == 0) \
                and _says_pieces(_whole(fraction), pieces[k + 1:])
        # Without the point only two decimals or more: "six seventy" is a price, "one five" no 1.5.
        return len(fraction) >= 2 and any(
            _says_pieces(_whole(whole), pieces[:k]) and _says_pieces(_whole(fraction), pieces[k:])
            for k in range(1, len(pieces)))
    return False


def digit_window(num):
    """(fewest, most) digits that a reading of `num` by its digits has (_says_pieces): a time may leave out ":00", a
    pair may say its second year in full. None for a number not written in digits."""
    if num.kind == "pair":
        lo, hi = map(digit_window, num.parts)
        return None if lo is None or hi is None else (lo[0] + hi[0], lo[1] + max(hi[1], lo[1]))
    if num.kind == "time":
        hour, minutes = num.parts
        return len(hour.digits), len(hour.digits) + len(minutes.digits)
    if num.kind == "groups":
        windows = [digit_window(part) for part in num.parts]
        return None if None in windows else (sum(w[0] for w in windows), sum(w[1] for w in windows))
    slash = re.fullmatch(r"(\d+)/(\d+)", num.digits)
    if slash:
        return len(slash[1]) + len(slash[2]), len(slash[1]) + max(len(slash[1]), len(slash[2]))
    if re.fullmatch(r"\d+[.,]\d+", num.digits):
        return 1, sum(c.isdigit() for c in num.digits)    # its whole part may be said by value, its decimals too
    if num.time or not num.digits.isdigit():
        return None
    return len(num.digits), len(num.digits)


def heard_digits(num):
    """How many digits a heard number stands for in a reading by digits (_heard_pieces)."""
    if num.kind in ("pair", "time", "groups"):
        return sum(map(heard_digits, num.parts))
    if num.digits:
        return sum(c.isdigit() for c in num.digits)
    return len(str(abs(num.value.numerator))) if num.value.denominator == 1 else 1


def _says_time(hour, minutes, pieces):
    """Whether `pieces` (_says_pieces) read a time: its hour, then its minutes (_minute_readings)."""
    if minutes == "00" and hour.digits.isdigit() and pieces == (str(int(hour.digits) * 100),):
        return True
    return any(_says_pieces(hour, pieces[:k]) and list(pieces[k:]) in _minute_readings(minutes)
               for k in range(1, len(pieces) + 1))


@functools.lru_cache(maxsize=1 << 14)
def _says_groups(parts, pieces):
    """Whether `pieces` (_says_pieces) read the digit groups `parts` one after another."""
    if not parts:
        return not pieces
    return any(_says_pieces(parts[0], pieces[:k]) and _says_groups(parts[1:], pieces[k:])
               for k in range(1, len(pieces) + 1 - (len(parts) - 1)))


def _minute_readings(minutes):
    if minutes == "00":
        return [[], ["0", "0"], ["00"]]
    if minutes[0] == "0":
        return [["0", minutes[1]], [minutes]]
    return [[minutes]]


def _heard_pieces(num):
    """The pieces (_says_pieces) that a heard number may stand for."""
    if num.kind == "pair":
        return [a + [JOIN] + b for a in _heard_pieces(num.parts[0]) for b in _heard_pieces(num.parts[1])]
    if num.kind in ("time", "groups"):
        out = [[]]
        for part in num.parts:
            out = [a + b for a in out for b in _heard_pieces(part)]
        return out
    if num.value.denominator != 1:
        out = [[("value", str(num.value))]]
    else:
        out = [[num.digits if num.digits.isdigit() else str(num.value)]]
    if num.time:
        out += [[d for d in re.split(r"[.,]", num.digits)]]
    return out


# "double oh seven": how many of the next digit a word says.
_REPEATED_DIGIT = {"en": {"double": 2, "triple": 3}}


def repeated_digit(word, lang):
    """How many digits more than the next number has a word before it says ("double": 1), 0 for any other word."""
    return _REPEATED_DIGIT.get(lang, {}).get(word, 1) - 1


def _undoubled(heard, prof):
    """`heard` (says_number) with each digit after "double" or "triple" as often as they say."""
    out, times = [], 1
    for x in heard:
        if isinstance(x, str) and repeated_digit(x, prof.code) and times == 1:
            times += repeated_digit(x, prof.code)
            continue
        if times > 1 and not (isinstance(x, Num) and x.kind == "num" and heard_digits(x) == 1):
            return heard
        out += [x] * times
        times = 1
    return heard if times > 1 else tuple(out)


@functools.lru_cache(maxsize=1 << 16)
def says_number(num, heard, lang):
    """Whether the heard stretch `heard` (normalized words and Nums, in order; a tuple) says the number `num` of the line: the
    same number (key), or, for a number written in digits, its digits in one of their readings (_says_pieces), the
    sign and the marks the same; money with two decimals also by its whole part, its sign and its hundredths with
    their sign ("five dollars and seventy-five cents"). A number in words must be heard as the same number
    (clip_check._says reads its words again)."""
    prof = PROFILES.get(lang)
    if prof is None:
        return len(heard) == 1 and isinstance(heard[0], Num) and heard[0].key == num.key
    if len(heard) == 1 and isinstance(heard[0], Num) and heard[0].key == num.key:
        return not (num.digits and heard[0].digits) or written(num) == written(heard[0])
    if num.glued:
        return _says_glued(num, heard, lang)
    nums = [x for x in heard if isinstance(x, Num)]
    if not nums or any(x.glued for x in nums) or nums[0].sign != num.sign:
        return False
    marks = {x.mark for x in nums} - {""}
    money = num.mark in prof.minor_units and re.fullmatch(r"\d+[.,]\d\d", num.digits)
    if money and _says_money(num, heard, prof):
        return True
    if marks != {num.mark} - {""}:
        return False
    timed = num.kind == "time" or num.time
    if timed and len(heard) > 2 and heard[-1] in prof.minute_words and heard[1] in prof.time_words:
        heard = heard[:-1]      # «четырнадцать часов тридцать минут»
    if num.digits:
        heard = _undoubled(heard, prof)
    stretches = [[]]
    for x in heard:
        if isinstance(x, Num):
            options = _heard_pieces(x) + ([[JOIN] + p for p in _heard_pieces(x)] if x.after_dash else [])
        elif x in prof.range_words or (num.digits and x in prof.pair_words):
            options = [[JOIN]]
        elif timed and x in prof.time_words:
            options = [[]]
        elif x in prof.point_words and re.fullmatch(r"\d+[.,]\d+", num.digits):
            options = [[POINT]]
        else:
            return False
        stretches = [a + b for a in stretches for b in options]
        if len(stretches) > 64:
            return False
    return any(_says_pieces(num, tuple(p for p in pieces if p != JOIN) if timed else tuple(pieces))
               for pieces in stretches)


def _says_money(num, heard, prof):
    """Whether `heard` says the money `num` ("$5.75") by its whole part with its sign, a joining word or none, and its
    hundredths with the sign of the hundredth part ("five dollars and seventy-five cents")."""
    whole, cents = re.split(r"[.,]", num.digits)
    if len(heard) == 3 and isinstance(heard[1], str) and heard[1] in prof.fraction_joiners:
        heard = [heard[0], heard[2]]
    return len(heard) == 2 and all(isinstance(x, Num) and x.kind == "num" and not x.ordinal for x in heard) \
        and heard[0].value == int(whole) and heard[0].mark == num.mark \
        and heard[1].value == int(cents) and heard[1].mark == prof.minor_units[num.mark]


def joins_digits(word, lang):
    """Whether a heard word may stand inside a reading of a number by its digits (says_number): a range, pair, time,
    point or joining word."""
    prof = PROFILES.get(lang)
    return prof is not None and (word in prof.range_words or word in prof.pair_words or word in prof.time_words
                                 or word in prof.minute_words or repeated_digit(word, lang)
                                 or word in prof.point_words or word in prof.fraction_joiners)


def written(num):
    """The digits of a decimal or of a number with a leading zero, its decimal separator as ".": written so, every
    digit is said ("5.50", "087"), so two such numbers say the same only with the same digits. None for others."""
    if num.kind != "num" or not (num.value.denominator != 1 or re.match(r"0\d", num.digits)):
        return None
    return re.sub(r"\D", ".", num.digits)


# The stems that Russian joins a number with to a word («пятилетний», «трехэтажный», «стометровый»).
_RU_COMPOUND = {1: ("одно",), 2: ("двух",), 3: ("трех",), 4: ("четырех",), 40: ("сорока",),
                90: ("девяносто", "девяноста"), 100: ("сто", "ста"), 1000: ("тысяче",)}


def _compound_stems(value):
    if value in _RU_COMPOUND:
        return _RU_COMPOUND[value]
    if value in _RU_CARDINALS and value < 1000:
        return (_RU_CARDINALS[value].split()[1],)
    if 20 < value < 1000:
        head = value - value % 10 if value < 100 else value - value % 100
        return tuple(a + b for a in _compound_stems(head) for b in _compound_stems(value - head))
    return ()


def _says_glued(num, heard, lang):
    """Whether `heard` says a number with a fused word («5-летний»): the number and the word, or the word that Russian
    makes of both («пятилетний»)."""
    import difflib

    def alike(a, b):
        return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8

    if len(heard) == 2 and isinstance(heard[1], str) and alike(heard[1], num.glued):
        return says_number(replace(num, glued=""), heard[:1], lang)
    if len(heard) == 1 and isinstance(heard[0], str) and lang == "ru" and num.value.denominator == 1:
        word = heard[0]
        return any(word.startswith(stem) and alike(word[len(stem):], num.glued)
                   for stem in _compound_stems(int(num.value)))
    return False


_STAMMER_BREAK = re.compile(r"([\u2014\u2026!?,;]+|\.{2,}|-{2,})")


def _unstammer_piece(piece):
    m = re.search(r"\w.*\w", piece, re.DOTALL)
    if not m:
        return piece
    prefix, core, suffix = piece[:m.start()], m.group(), piece[m.end():]
    parts = re.split(r"[-\u2010\u2011]", core)
    if len(parts) < 2 or not all(re.fullmatch(r"[^\W\d_]+(?:['\u2019][^\W\d_]+)*", p) for p in parts):
        return piece
    word = parts[0]
    for part in parts[1:]:
        letters = re.sub(r"\W", "", part)
        if len(word) < len(letters) and letters.lower().startswith(word.lower()):
            word = part
        elif re.fullmatch(rf"(?i){re.escape(word[-1])}+", letters):
            continue
        elif letters[0].lower() == word[-1].lower() and len(re.sub(r"\W", "", word)) <= 3 and len(parts) > 2:
            word += part[1:]
        else:
            return piece
    return f"{prefix}{word}{suffix}"


def unstammered(token):
    """A word with a stammer or a drawn sound joined ("Н-нет", "Не-е-ет", "d-don't", "No-o-o"), keeping any leading,
    trailing and inter-word punctuation: a first part that begins the next one, and parts of one letter that repeat
    the last letter before them, are left out."""
    return "".join(_unstammer_piece(part) for part in _STAMMER_BREAK.split(token))
