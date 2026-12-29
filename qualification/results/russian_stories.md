# Russian stories with a voice for each character (Drama 3)

Passed on 2026-12-29, except two uncertain lines that a person must hear. App: `71f1b25`, with the environment of
[install.md](install.md); the PC of [README.md](README.md). Three stories by Chekhov (TXT, Wikisource) through the notebook's
Step 5: personas, contextual review, Drama 3. Nothing was corrected by hand. Nobody has listened to them yet: what is said here
about voices is measured.

| | «Хамелеон» | «Мальчики» | «Лошадиная фамилия» |
|---|---|---|---|
| Words; lines; speakers | 958; 73; 5 | 1,867; 125; 9 | 982; 95; 7 |
| Text check | every word of the book | every word | every word |
| Clips passed | 72, 1 `uncertain` (#65) | 125 | 94, 1 `uncertain` (#29) |
| Lines rendered again by the check | 1 | 1 | 3 |
| Final MP3 | refused until #65 is accepted or rendered again | made | refused until #29 is accepted or rendered again |
| Audio; time of the render | 8.4 min; stopped and resumed | 17.3 min; 25.3 min | 9.9 min; 14.5 min |
| Lines with a wrong speaker, read by hand | 5 | 0 | 4 |

## Are the words right

Every line was compared word by word with what Whisper heard, the passed ones too: 80 of 3,631 words were heard differently.
Nearly all are spellings, endings and old or rare words («визг» heard as «виск», «евсеич» as «евсеевич», «намеднись» as
«на меднись»), where the hearing may be wrong as well as the voice. No line lost a part of its text. The uncertain ones:

- «Хамелеон» #65: «братец ихний приехали» was heard as «братец их не приехали».
- «Лошадиная фамилия» #29: one «Нет!» more than the text has, before «Помню».

## Are the speakers right

- «Хамелеон»: #4, #6 and #21 are Хрюкин's, given to Очумелов (two) and the narrator; #37 is somebody's in the crowd, given to
  Хрюкин; in #31 the narrator also speaks a voice from the crowd (likewise a few words of #52).
- «Лошадиная фамилия»: #30 went to a child «Алёша», but Алёша is the general himself (his wife calls him so), and the book does not
  say who speaks; #57, #65 and #67 are the household's guesses, read by the narrator, while #55, the first of them, has a voice of
  its own.
- «Мальчики»: all lines of the characters are right. «Володя приехал!», which "somebody" shouts, is read by the narrator (twice).

So the mistakes are with people who are not named: a crowd, or a speaker before the book names him.

## Do the voices differ

Similarity of the speakers by a speaker recognition model (`wavlm-base-plus-sv`, 1 is the same voice; a rough measure):

| | Similarity |
|---|---|
| Lines of one speaker, mean | 0.93 to 0.98; Володя 0.89 |
| Men and women | 0.28 to 0.51; the boy Володя and women up to 0.64 |
| Two men, or two girls, most often | 0.75 to 0.93 |
| The closest pairs | narrator and Доктор 0.97, narrator and Городовой 0.94, Катя and Маша 0.94, narrator and Чечевицын 0.93 |

A speaker keeps one voice. The closest pairs are as alike as two lines of one speaker, so they can be hard to tell apart.

## Some men's voices are too high

Median pitch in Hz; a man usually speaks at about 85 to 155 (general knowledge, not measured here).

| Speaker | Asked for | Reference clip | Lines |
|---|---|---|---|
| Прохор | mid-to-low | 279 | 277 |
| Отец | mid-to-low, booming | 276 | 313 |
| Булдеев | low, gravelly | 228 | 241 |
| Очумелов | low, gruff | 195 | 277 |
| Хрюкин | mid-to-low | 170 | 326 |
| Городовой, Доктор, the narrators | | 95 to 120 | 104 to 152 |

1. The voice is designed with a passage of the speaker's own lines, and those of the first four are mostly shouting and questions
   («Ерунда! Шарлатанство!»). Tried with seven descriptions, three seeds each, everything else equal: designed with an excited
   text the voices have 197 Hz on average, with calm narration 146 Hz; lower in 17 of 21 pairs, equal in 1, higher in 3.
2. Chance: three takes of one description and text differ by 29 to 134 Hz. The app chooses among takes by their words and
   length, not by how well they fit the description.
3. Drama 3 speaks excited lines higher than the reference clip, Хрюкин's almost twice as high.

The clip check does not see any of this. Whether it disturbs is for a person to hear.
