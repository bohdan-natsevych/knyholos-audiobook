"""Checks of script speaker labels against the book text (no LLM).

Every line is found in the book, and the book is split into speech and narration
by its dialogue markers. A line is flagged when its label does not fit:
narration under a character, speech under NARRATOR, a line that mixes both, an
attribution ("– сказал Лэнд", "– произнёс он") or a first-person verb
("я установила") that contradicts the label, or a label the book never uses.

The checks only flag, with a suggested fix: unmarked speech (vox lines,
thoughts) and quoted titles look like mistakes but are not.
"""
import bisect
import difflib
import json
import os
import re

from book_structure import heading_text, is_scene_break
from character_guide import ABBREVIATED_TITLES, guide_label_for, merge_name_forms
from script_check import _DASHES, _paragraphs, _plain_chars, word_spans, words
from utils import read_book, read_json_object

NARRATOR = "NARRATOR"
NARRATION, SPEECH, QUOTE = 0, 1, 2

_DASH = re.compile(r"[–—]|(?<=\s)-(?=\s)|^-(?=\s)", re.M)
_PARAGRAPH = re.compile(r"[^\n]+")
# CLAUDE CODE: «» and “” in narration are speech or titles ("назвал своего рыцаря “Аквила
# из Пепла”"), so they count as speech only for a character line; <> is binaric speech.
_QUOTED = re.compile(r"«[^»\n]*»|“[^”\n]*”|„[^“”\n]*[“”]")
_CODE = re.compile(r"<[^<>\n]*>")
# Telepathic speech between plus signs ("+Скоро, Ра. Оно приближается. +").
_TELEPATHY = re.compile(r"(?:(?<=\s)|^)\+[^+\n]+(?:\+|$)", re.M)
# An attribution clause that starts with one of these is no attribution of the line before
# ("– Когда Кровавый Ангел не ответил, Лэнд продолжил.").
_NOT_ATTRIBUTION = {"когда", "если", "пока", "хотя", "как", "но", "и", "а", "потом", "затем",
                    "when", "while", "as", "but", "and", "then"}
# CLAUDE CODE: The attribution inside a quote that opens in narration tells a thought
# ("“Сомневаюсь,– подумал Лэнд. –Вы не видели операцию”.") from quoted dialogue
# ("«Привет, – сказал Зефон. – Как дела?»"). Thoughts are read by the narrator.
_THOUGHT = re.compile(r"подума|думал|размышля|мысл|считал", re.I)
# An attribution the book wrote without its dash ("– Да, ответил Кейн, чувствуя…").
_UNDASHED = re.compile(
    r",\s+(?=(?:(?:сказал|ответил|спросил|прошептал|крикнул|добавил|продолжил|повторил|пробормотал"
    r"|возразил|заметил|перебил|рявкнул|проговорил|подтвердил|приказал|объявил|выдохнул|прорычал)а?"
    r"|произн[её]с|произнесла|(?:согласил|отозвал|признал)(?:ся|ась))\s)", re.I)
_PUNCT = ",.!?…:;"
_PRONOUN_GENDER = {"он": "male", "она": "female", "he": "male", "she": "female"}
_FIRST_PERSON = re.compile(r"\bя\s+([а-яё]{2,}л(а?))\b", re.I)
_ATTRIBUTION_WORDS = 5
# Lines are aligned with the book in blocks of this many words.
_ALIGN_BLOCK = 400


def speech_codes(text):
    """One code per character of `text`, a part of a Russian book: SPEECH, QUOTE (quoted in narration)
    or NARRATION (english_speech_codes: those of an English one).

    A paragraph that starts with a dash is dialogue: speech until a dash after
    punctuation (the attribution), narration until a dash after punctuation
    (speech again). In other paragraphs a dash after a sentence end followed by a
    capital letter starts speech ("Она рассмеялась. – Севик?"). A quote that opens in
    narration is marked on its own (_mark_quote). Binaric <code> and +telepathy+ are
    speech where they start the paragraph or a sentence; inside a sentence they are a
    mention ("Всё время<Пора>отзывалось…")."""
    codes = bytearray(len(text))
    for para in _PARAGRAPH.finditer(text):
        start, end = para.span()
        body = len(text[start:end]) - len(text[start:end].lstrip())
        first = start + body
        if first >= end:
            continue
        dialogue = bool(_DASH.match(text, first))
        quotes = [m.span() for m in _QUOTED.finditer(text, first, end)]
        # (position, end of the marker, is a dash); an undashed attribution only ends speech.
        events = sorted([(d.start(), d.end(), True) for d in _DASH.finditer(text, first + (1 if dialogue else 0), end)]
                        + [(m.end(), m.end(), False) for m in _UNDASHED.finditer(text, first, end)])
        state, since = (SPEECH if dialogue else NARRATION), first
        for at, marker_end, dash in events:
            if state == NARRATION and any(qs < at < qe for qs, qe in quotes):
                continue
            before = text[start:at].rstrip()[-1:]
            after = text[marker_end:end].lstrip()[:1]
            if state == SPEECH and (not dash or (before and before in _PUNCT)):
                new = NARRATION
            elif dash and state == NARRATION and before and (
                    (dialogue and before in _PUNCT) or (before in ".!?…:" and after.isupper())):
                new, dialogue = SPEECH, True
            else:
                continue
            codes[since:at] = bytes([state]) * (at - since)
            state, since = new, at
        codes[since:end] = bytes([state]) * (end - since)
        for qs, qe in quotes:
            if codes[qs] == NARRATION:
                _mark_quote(text, codes, qs, qe)
            else:
                for i in range(qs, qe):
                    if codes[i] == NARRATION:
                        codes[i] = QUOTE
        _mark_code_and_telepathy(text, codes, first, start, end)
    return codes


def _mark_code_and_telepathy(text, codes, first, start, end):
    """Codes of <code> and +telepathy+ in the paragraph text[start:end], whose text starts at `first`."""
    for pattern in (_CODE, _TELEPATHY):
        spoken = True
        for m in pattern.finditer(text, start, end):
            prefix = text[first:m.start()].rstrip()
            if not prefix or prefix[-1] in ".!?…:–—»”\"":
                spoken = True
            elif prefix[-1] not in "<>+":   # right after another span: as that one
                spoken = False
            if spoken:
                for i in range(m.start(), m.end()):
                    if codes[i] == NARRATION:
                        codes[i] = SPEECH


def _mark_quote(text, codes, qs, qe):
    """Codes of the quote text[qs:qe] that opens in narration. A dash after punctuation
    inside it starts its own attribution (narration) and the next one ends it. With a
    thinking verb in an attribution the quote is a thought (QUOTE, read by the narrator),
    with another verb quoted dialogue (SPEECH); without one it stays QUOTE."""
    segments, quoted, since = [], True, qs
    for d in _DASH.finditer(text, qs + 1, qe):
        before = text[qs:d.start()].rstrip()[-1:]
        if before and before in _PUNCT:
            segments.append((since, d.start(), quoted))
            quoted, since = not quoted, d.start()
    segments.append((since, qe, quoted))
    clauses = [text[a:b] for a, b, q in segments if not q]
    spoken = SPEECH if clauses and not any(_THOUGHT.search(c) for c in clauses) else QUOTE
    for a, b, q in segments:
        codes[a:b] = bytes([spoken if q else NARRATION]) * (b - a)


# CLAUDE CODE: The marks of an English book, whose speech stands in “”, "", ‘’ or ''. A closing ’ or ' is
# also an apostrophe (dogs’, ’em), so a paragraph whose marks do not pair up without doubt is left
# undecided (QUOTE) as a whole.
_UNKNOWN_IN_ENGLISH = re.compile("[«»„‟‚‛‹›「」『』《》〈〉｢｣〝〞＂＇`´]")
_ENDS_SPEECH = ",.!?…:;–—-"
_CLOSING_MARK = {"“": "”", '"': '"', "‘": "’", "'": "'"}
# Words and years that start with an apostrophe, which books also write as ' or ‘ ("give ‘em", "the '90s").
_ELISION = r"(?:tis|twas|twere|twill|twould|em|til|till|bout|cause|cos|round|n|\d\ds?)\b"
_ELIDED, _ELIDED_OR_OPENING = re.compile(_ELISION), re.compile(_ELISION, re.I)
_ENGLISH_THOUGHT = re.compile(r"\b(?:thought|think(?:s|ing)?|wonder(?:s|ed|ing)?|mused?|musing"
                              r"|ponder(?:ed|ing)|reflect(?:ed|ing)"
                              r"|(?:told|asked|reminded) (?:him|her|my|them)sel(?:f|ves))\b", re.I)
# "“Come here.” Marcus obeyed." does not say who spoke; "“Come here,” Marcus said." does.
_SAYING = set("""said says say told asked asks inquired enquired replied replies answered answers cried called shouted
    yelled screamed roared barked growled snapped hissed whispered breathed gasped sobbed moaned groaned muttered
    mumbled murmured stammered exclaimed added continued began concluded repeated remarked observed noted announced
    declared stated explained suggested insisted demanded ordered commanded urged begged pleaded warned promised
    agreed admitted objected protested interrupted""".split())
_ENGLISH_NOT_ATTRIBUTION = _NOT_ATTRIBUTION | {"if", "though", "although", "before", "after", "until", "because", "since"}
# A quotation before one of these is a title or a name ("“The Folly,” as they called it, was empty.").
_AFTER_A_TITLE = {"as", "which", "who", "whose", "where", "in", "at", "near"}
# After one of these a name is not that of the speaker ("she told Marcus", "said Mrs. Reed" for REED).
_NOT_BEFORE_SPEAKER = ABBREVIATED_TITLES | set("""he she they it i we you who him her them me us his my our your their
    its the a an to at for of with from by about as and but miss sir lady lord madam aunt uncle captain""".split())


def _double_quotations(line):
    """The quotations of `line` in “” or "" (quotations)."""
    found, start = [], None
    for m in re.finditer('["“”]', line):
        at, mark = m.start(), m.group()
        before, after = line[at - 1:at] if at else " ", line[at + 1:at + 2] or " "
        if start is not None:
            if mark != ('"' if line[start] == '"' else "”") or before.isspace():
                return None
            found.append((start, at + 1, True))
            start = None
        elif mark == "”" or after.isspace() or (mark == '"' and not (before.isspace() or before in "([{–—-*_'‘")):
            return None
        else:
            start = at
    return found if start is None else [*found, (start, len(line), False)]


def _role(line, at):
    """What the quotation mark line[at] is: "opens", "closes", "may close" (or is an apostrophe: dogs’),
    "elided" (the apostrophe of 'em), "apostrophe", or None where its place does not tell."""
    mark, before, after = line[at], line[at - 1:at] if at else " ", line[at + 1:at + 2] or " "
    if mark in "“”":
        return "opens" if mark == "“" else "closes"
    behind = "([{–—-*_" + ("'‘" if mark == '"' else '"“')
    if mark != "’" and (before.isspace() or before in behind) and not after.isspace() and after not in "'’":
        elided = mark != '"' and line[:at].strip(" \t*_") and _ELIDED.match(line, at + 1)
        return "elided" if elided else "opens"
    if mark != "‘" and not before.isspace() and not after.isalnum():
        return "closes" if mark == '"' or not before.isalnum() else "may close"
    return "apostrophe" if after.isalnum() and (mark == "’" or mark == "'" and before.isalnum()) else None


def _ends_quotation(rest, spoken):
    """Whether a mark before `rest` that "may close" does: punctuation follows it, and in speech (`spoken`)
    then nothing or an attribution ("‘Yes’, said Marcus"; not "‘Lor’, sir, …")."""
    if rest[:1] not in tuple(",.;:!?"):
        return False
    clause = re.findall(r"\w+", re.split(f"[{_ENDS_SPEECH}]", rest[1:])[0])
    return not spoken or not re.search(r"\w", rest) or bool(_SAYING.intersection(clause[:4]))


def _single_quotations(line):
    """The quotations of `line` in ‘’ or '' (quotations)."""
    roles = [(m.start(), _role(line, m.start())) for m in re.finditer("['‘’]", line)]
    if any(role is None for _, role in roles):
        return None
    openings = [at for at, role in roles if role == "opens"]
    closings = [(at, role == "closes") for at, role in roles if role in ("closes", "may close")]
    found = []
    for start, following in zip(openings, [*openings[1:], len(line)]):
        ends = [(at, sure) for at, sure in closings if start < at < following]
        before = line[:start].rstrip(" \t*_")
        begins = not before or before[-1] in _ENDS_SPEECH
        end, closed = next((at for at, sure in ends if sure), None), True
        if end is None and _ELIDED_OR_OPENING.match(line, start + 1):
            return None
        if end is None and ends:
            spoken = begins or before.split()[-1] in _SAYING
            end, closed = next((at for at, _ in ends if _ends_quotation(line[at + 1:], spoken)), None), None
        elif end is None and begins and start == openings[-1] and (line[start] == "‘" or not line[start + 1].islower()):
            end, closed = len(line) - 1, False
        if end is None or (closed is not False and line[end] != _CLOSING_MARK[line[start]]):
            return None
        found.append((start, end + 1, closed))

    def outside(at):
        return not any(start < at < end for start, end, _ in found)
    elided = [at for at, role in roles if role == "elided" and outside(at)]
    if any((sure or any(earlier < at for earlier in elided)) and outside(at) for at, sure in closings):
        return None
    return found


def _quotations(line):
    """[(start, end, closed)] of the quotations of one paragraph of an English book, marks included. `closed` is
    False for the last one when it runs on in the next paragraph, and None when its closing mark can be an
    apostrophe. Quotations inside a quotation are part of it. None when the marks do not pair up."""
    if _UNKNOWN_IN_ENGLISH.search(line) or line.lstrip()[:1] in tuple(_DASHES):
        return None
    doubles, outside = _double_quotations(line), line
    if doubles is None:
        return None
    for start, end, _ in doubles:
        outside = outside[:start] + "." * (end - start) + outside[end:]
    singles = _single_quotations(outside)
    if singles is None:
        return None
    # Where both kinds run on, the closing mark of the inner one can be lost: "‘He said, “Go,’ she told me."
    if (singles and doubles and singles[-1][2] is doubles[-1][2] is False
            and (_single_quotations(line) or [None])[-1] != singles[-1]):
        return None
    return sorted(singles + [d for d in doubles if not any(s < d[0] < e for s, e, _ in singles)])


def _ends_like_speech(line, start, end, closed):
    said = line[start + 1:end - 1].rstrip("\"”'’*_ ")
    return (closed is False or said[-1:] in tuple(_ENDS_SPEECH)
            or (line[start] in "'‘" and line[end:end + 1] in tuple(",.;:!?")))


def _starts_with_speech(line, found):
    """Whether the paragraph starts with the first of its quotations `found`, and that is no title or name."""
    if not found or line[:found[0][0]].strip(" \t*_") or not _ends_like_speech(line, *found[0]):
        return False
    following = re.match(r"\s*(\w+)", line[found[0][1]:])
    return not (following and following.group(1) in _AFTER_A_TITLE)


def _mark_english(line, found):
    """The codes of a paragraph with the quotations `found`. They are speech in a paragraph that starts with
    speech; a quotation elsewhere can be a title, a word or a thought and is QUOTE."""
    codes = bytearray([NARRATION]) * len(line)
    narration, at = "", 0
    for start, end, _ in found:
        narration, at = f"{narration}{line[at:start]} ", end
    dialogue = _starts_with_speech(line, found) and not _ENGLISH_THOUGHT.search(narration + line[at:])
    for start, end, closed in found:
        before = line[:start].rstrip()[-1:]
        spoken = (dialogue and _ends_like_speech(line, start, end, closed)
                  and (not before or before in _ENDS_SPEECH + "*_"))
        codes[start:end] = bytes([SPEECH if spoken else QUOTE]) * (end - start)
    _mark_code_and_telepathy(line, codes, len(line) - len(line.lstrip()), 0, len(line))
    return codes


def _closes_earlier(line, mark):
    """Whether `line` has a closing mark of a quotation that an earlier paragraph opened with `mark`."""
    opened = False
    for m in re.finditer(f"[{mark}{_CLOSING_MARK[mark]}]", line):
        role = _role(line, m.start())
        if role == "closes" and not opened:
            return True
        if role in ("opens", "closes"):
            opened = role == "opens"
    return False


def english_speech_codes(text):
    """(`text`, an English book or a part of one, with one line per paragraph (script_check._paragraphs), and one
    code per character): SPEECH, NARRATION, or QUOTE where the marks do not tell.

    CLAUDE CODE: A quotation that a paragraph leaves open goes on up to the one that has its closing mark or
    starts with its opening mark again, and all between is QUOTE. That holds for the marks that the text uses
    for speech. Any other opening mark, or one in a paragraph that cannot be read, counts as open only
    when a later paragraph closes it: 'Enry has one too. A paragraph that starts with speech in those
    marks and closes all its quotations ends the wait for any other mark."""
    codes, paragraphs = bytearray([QUOTE]) * len(text), _paragraphs(text)
    if paragraphs is None:
        return text, codes
    text, unsure = paragraphs
    lines = text.split("\n")
    spoken = [bool(line.strip()) and not is_scene_break(line) and heading_text(line, "English") is None for line in lines]
    first_marks = [line.lstrip(" \t*_")[:1] if spoken[n] else "" for n, line in enumerate(lines)]
    doubles, singles = (sum(first_marks.count(mark) for mark in pair) for pair in ("“\"", "‘'"))
    speech_marks = tuple("“\"" if doubles >= singles else "‘'")
    at, open_mark, doubtful = 0, None, {}   # doubtful: {opening mark: the end of the first paragraph it may be open in}
    for n, line in enumerate(lines):
        start, at = at, at + len(line) + 1
        if not spoken[n]:
            continue
        found = None if n in unsure else _quotations(line)
        speech = line[found[0][0]] if _starts_with_speech(line, found) else None
        if open_mark and speech != open_mark and not (found is None and _closes_earlier(line, open_mark)):
            continue
        open_mark = None
        if speech in speech_marks and all(closed for *_, closed in found):
            doubtful = {mark: since for mark, since in doubtful.items() if mark in speech_marks}
        for mark in [mark for mark in doubtful if mark == speech or found is None and _closes_earlier(line, mark)]:
            since = doubtful.pop(mark)
            if mark != speech:
                codes[since:start] = bytes([QUOTE]) * (start - since)
        if found is None or not all(closed for *_, closed in found):
            for m in re.finditer("[“\"‘']", line):
                if _role(line, m.start()) in ("opens", None):
                    doubtful.setdefault(m.group(), at)
        if found is None:
            continue
        if found and not found[-1][2]:
            first, _, closed = found[-1]
            before = line[:first].rstrip(" \t*_")[-1:]
            following = next((first_marks[k] for k in range(n + 1, len(lines)) if spoken[k]), "")
            runs_on, in_use = following == line[first], line[first] in speech_marks
            if closed is False and not (runs_on and in_use):
                open_mark = line[first] if in_use else None
                continue
            if closed is None and runs_on and (not before or before in _ENDS_SPEECH):
                continue
        codes[start:start + len(line)] = _mark_english(line, found)
    return text, codes


def _align(book_words, line_words):
    """{line word index: book word index}, aligning in order, block by block."""
    mapping, cursor = {}, 0
    for i in range(0, len(line_words), _ALIGN_BLOCK):
        block = line_words[i:i + _ALIGN_BLOCK]
        best = {}
        for reach in (len(block) * 3 // 2 + 200, len(block) * 10 + 2000):
            window = book_words[cursor:cursor + reach]
            found, anchor = {}, None
            for m in difflib.SequenceMatcher(None, window, block, autojunk=False).get_matching_blocks():
                for k in range(m.size):
                    found[m.b + k] = cursor + m.a + k
                if m.size >= 3:
                    anchor = cursor + m.a + m.size
            if len(found) > len(best):
                best, best_anchor = found, anchor
            if len(best) >= len(block) // 2:
                break
        for k, j in best.items():
            mapping[i + k] = j
        if best and best_anchor is not None:
            cursor = best_anchor
    return mapping


def _guide_names(guide):
    """[(name words, label)] of every guide label and "also called" name."""
    return [(words(name), entry["label"]) for entry in guide or []
            for name in [entry["label"]] + list(entry.get("also_called", [])) if words(name)]


def _named(text_words, capitalized, names, language):
    """The one guide label whose name starts at one of the first three of `text_words`
    with a capital letter in the book, or None. A role written in lower case ("– сказал
    отец") or a name further on ("– повторил он, и Марея…") is not taken as the speaker,
    nor in English the name of a listener or an owner ("she told Marcus", "Elena’s brother cried")."""
    def speaks(i, name):
        return language != "English" or not (_NOT_BEFORE_SPEAKER.intersection(text_words[:i])
                                             or text_words[i + len(name):i + len(name) + 1] == ["s"])
    labels = {label for name, label in names
              for i in range(min(3, len(text_words) - len(name) + 1))
              if capitalized[i] and text_words[i:i + len(name)] == name and speaks(i, name)}
    return labels.pop() if len(labels) == 1 else None


def _resolve(label, aliases):
    seen = set()
    while label in (aliases or {}) and label not in seen:
        seen.add(label)
        label = aliases[label]
    return label


def _parts(text, spans, kinds, speech_speaker, language):
    """Split `text` where `kinds` (True = speech per word) change; the cut is at the
    dash between the two words when there is one, else at the next word. In English it is
    at the space between them, so that each part keeps its quotation marks."""
    parts, cut = [], 0
    for j in range(1, len(kinds)):
        if kinds[j] == kinds[j - 1]:
            continue
        gap_start, gap_end = spans[j - 1][1], spans[j][0]
        dash = _DASH.search(text, gap_start, gap_end)
        at = dash.start() if dash else gap_end
        if language == "English" and (space := re.search(r"\s(?=\S*$)", text[gap_start:gap_end])):
            at = gap_start + space.start()
        parts.append((text[cut:at].strip(), kinds[j - 1]))
        cut = at
    parts.append((text[cut:].strip(), kinds[-1]))
    return [{"speaker": speech_speaker if speech else NARRATOR, "text": part} for part, speech in parts if part]


# CLAUDE CODE: Russian case and adjective endings, longest first. A label word matches a
# book word that starts with the label word minus such an ending ("новый" -> "нового",
# "Скойя" -> "Скойе"); dropping fixed letters instead let НРАВОТ match "нравится".
_ENDING = re.compile(r"(?:ами|ями|ого|его|ому|ему|ых|их|ый|ий|ой|ая|яя|ое|ее|ые|ие|ую|юю|ым|им|ом|ем|ам|ям"
                     r"|ах|ях|ов|ев|[аеиоуыэюяйь])$")


def _known_in_book(label, book_word_list):
    """True when every word of `label` occurs in the book, inflected or not."""
    for w in words(label):
        stem = _ENDING.sub("", w) if len(w) >= 4 else w
        stem = stem if len(stem) >= 3 else w
        i = bisect.bisect_left(book_word_list, stem)
        while i < len(book_word_list) and book_word_list[i].startswith(stem):
            if len(book_word_list[i]) <= len(w) + 3:
                break
            i += 1
        else:
            return False
    return True


def _known_in_english_book(label, book_words):
    """True when every word of `label` is one of the set `book_words`, in the singular or the plural."""
    return all(book_words & {w, w + "s", w + "es", w.removesuffix("s"), w.removesuffix("es")} for w in words(label))


def unnamed_labels(narration):
    """The labels that name no speaker (`narration`: utils.read_narration). The one narrator of a converted
    book has all its speech too, until a review has given every line its speaker."""
    if not narration.get("unreviewed"):
        return frozenset()
    return frozenset((narration["narrator"], narration.get("relabelled", narration["narrator"])))


def check_lines(lines, book_text, guide=None, aliases=None, *, language, unnamed=frozenset()):
    """Flags for script lines ({speaker, text}, in book order) of a book in `language`.

    Each flag is {index, kind, reason, speaker, parts, paragraph_speakers}: `speaker` is
    the suggested label (None when unknown), `parts` a suggested split ({speaker, text};
    speaker None where the user has to choose), `paragraph_speakers` the labels of the
    other character lines in the book paragraphs of a speech_in_narration line's speech
    (the same speaker, when the line is the middle of a speech). Kinds:
    narration_as_character, speech_in_narration, mixed_line, attribution, gender,
    unknown_label. `aliases` maps a label to the label whose voice it uses. Lines with a label of
    `unnamed` (unnamed_labels) are only flagged as speech, or as narration unless it is NARRATOR."""
    plain = _plain_chars(book_text)[0]
    if language == "English":
        plain, codes = english_speech_codes(plain)
    else:
        codes = speech_codes(plain)
    book_words, book_spans = words(plain), word_spans(plain)
    para_starts = [m.start() for m in _PARAGRAPH.finditer(plain)]
    line_paras, speech_paras, para_lines = {}, {}, {}
    line_words, line_spans, owner = [], [], []
    for i, line in enumerate(lines):
        ws = words(line.get("text", ""))
        line_words.extend(ws)
        line_spans.append(word_spans(line.get("text", "")))
        owner.extend([i] * len(ws))
    mapping = _align(book_words, line_words)
    names = _guide_names(guide)
    gender_of = {e["label"]: e.get("gender") for e in guide or []}
    guide_words = {tuple(name) for name, _ in names}
    book_word_list = sorted(set(book_words))

    def code(book_index):
        return codes[book_spans[book_index][0]]

    def paragraph(book_index):
        return bisect.bisect_right(para_starts, book_spans[book_index][0]) - 1

    flags, position = [], 0
    for i, line in enumerate(lines):
        speaker, text = line.get("speaker", ""), line.get("text", "")
        n = len(line_spans[i])
        located = [mapping.get(position + k) for k in range(n)]
        position += n
        if not any(b is not None for b in located):
            continue
        character = speaker != NARRATOR and speaker not in unnamed
        kinds, last = [], None
        for b in located:
            if b is not None:
                c = code(b)
                last = c == SPEECH or (character and c == QUOTE)
            kinds.append(last)
        first_known = next(k for k in kinds if k is not None)
        kinds = [first_known if k is None else k for k in kinds]
        line_paras[i] = {paragraph(b) for b in located if b is not None}
        speech_paras[i] = {paragraph(b) for b, k in zip(located, kinds) if b is not None and k}
        for p in line_paras[i]:
            para_lines.setdefault(p, []).append(i)

        def flag(kind, reason, suggested=None, parts=None):
            flags.append({"index": i, "kind": kind, "reason": reason, "speaker": suggested, "parts": parts,
                          "paragraph_speakers": []})

        if speaker != NARRATOR and all(b is None or code(b) == NARRATION for b in located):
            flag("narration_as_character", "the book has no speech marker here: narration?", NARRATOR)
        elif character and not all(kinds):
            flag("mixed_line", "part of the line is narration in the book",
                 parts=_parts(text, line_spans[i], kinds, speaker, language))
        elif not character and any(kinds):
            if all(kinds):
                flag("speech_in_narration", "the book marks this as speech: whose?")
            else:
                flag("speech_in_narration", "the book marks part of this line as speech",
                     parts=_parts(text, line_spans[i], kinds, None, language))

        if character and any(kinds):
            canonical = _resolve(speaker, aliases)
            canonical = guide_label_for(canonical, guide) or canonical
            last_book = max(b for b in located if b is not None)
            # The attribution: narration right after the line, up to the end of its sentence.
            after, capitalized = [], []
            for b in range(last_book + 1, min(len(book_words), last_book + 1 + _ATTRIBUTION_WORDS)):
                gap = plain[book_spans[b - 1][1]:book_spans[b][0]]
                abbreviated = (language == "English" and gap.startswith(".") and after
                               and after[-1] in ABBREVIATED_TITLES)
                ends = r"[.!?…;:]" if language == "English" else r"[.!?…]"
                if "\n" in gap or code(b) != NARRATION or (after and not abbreviated and re.search(ends, gap)):
                    break
                after.append(book_words[b])
                capitalized.append(plain[book_spans[b][0]].isupper())
            if after and after[0] in (_ENGLISH_NOT_ATTRIBUTION if language == "English" else _NOT_ATTRIBUTION):
                after = []
            if language == "English" and ("nothing" in after or not _SAYING.intersection(after)):
                after = []
            named = _named(after, capitalized, names, language) if after else None
            if named and _resolve(named, aliases) != canonical:
                flag("attribution", f"the book says {named} speaks here", named)
            said = [_PRONOUN_GENDER[w] for w in after[:3] if w in _PRONOUN_GENDER]
            own = [("female" if m.group(2) else "male") for m in _FIRST_PERSON.finditer(text)]
            expected = gender_of.get(canonical)
            heard = (said or own or [None])[0]
            if expected in ("male", "female") and heard and heard != expected:
                flag("gender", f"the book uses {heard} forms for this speaker; the guide says {expected}")

    no_speakers = {NARRATOR, *unnamed}
    for f in flags:
        if f["kind"] == "speech_in_narration":
            f["paragraph_speakers"] = sorted({
                lines[j].get("speaker", "") for p in speech_paras[f["index"]] for j in para_lines.get(p, [])
                if j != f["index"] and lines[j].get("speaker", "") not in no_speakers})

    for label in dict.fromkeys(line.get("speaker", "") for line in lines):
        if (label in no_speakers or label in (aliases or {}) or tuple(words(label)) in guide_words
                or (_known_in_english_book(label, set(book_word_list)) if language == "English"
                    else _known_in_book(label, book_word_list))):
            continue
        close = difflib.get_close_matches(label, [e["label"] for e in guide or []], n=1, cutoff=0.6)
        hint = close[0] if close else None
        reason = "the book never uses this label" + (f": {hint}?" if hint else "")
        for i, line in enumerate(lines):
            if line.get("speaker") == label:
                flags.append({"index": i, "kind": "unknown_label", "reason": reason, "speaker": hint,
                              "parts": None, "paragraph_speakers": []})
    return flags


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, TypeError, ValueError):
        return None


def load_inputs(root_dir):
    """(book text, guide entries, aliases) for check_lines, from the project files in
    root_dir: the uploaded book named in state.json ("" when it is gone), the character
    guide with name forms merged, and {label: alias_of} from voice_config.json. Raises
    ProjectFileError for a damaged voice_config.json."""
    state = _read_json(os.path.join(root_dir, "state.json"))
    book_path = state.get("input_file_path") if isinstance(state, dict) else None
    try:
        book_text = read_book(book_path)
    except (OSError, TypeError, ValueError):
        book_text = ""
    guide_file = _read_json(os.path.join(root_dir, "character_guide.json"))
    guide = [e for e in (guide_file.get("guide", []) if isinstance(guide_file, dict) else [])
             if isinstance(e, dict) and e.get("label")]
    merge_name_forms(guide)
    voices = read_json_object(os.path.join(root_dir, "voice_config.json"))
    aliases = {name: cfg["alias_of"] for name, cfg in voices.items()
               if isinstance(cfg, dict) and cfg.get("alias_of")}
    return book_text, guide, aliases
