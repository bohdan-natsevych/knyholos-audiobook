import { describe, expect, it } from 'vitest'
import type { Difference, SpeakerFlag, TextCheck } from '../api/types'
import { line } from '../../test/samples'
import { checksOf, wording, type Check } from './scriptChecks'

export const difference = (change: Partial<Difference> = {}): Difference => ({
  id: 'd1', kind: 'missing', book: [0, 3], book_text: 'вот', line_text: '', context: '', context_range: [0, 0],
  rows: [2], uids: ['c'], approved: false, note: '', can_put_back: true, ...change,
})
export const textCheck = (discrepancies: Difference[]): TextCheck => ({
  source_id: 'abc', checked_at: '', discrepancies, unresolved: 0, fallback_lines: 0, fallback_rows: [],
})
export const flag = (change: Partial<SpeakerFlag> = {}): SpeakerFlag => ({
  uid: 'a', id: 0, index: 0, kind: 'attribution', reason: 'the book says so', speaker: 'БЕРГ', parts: null,
  paragraph_speakers: [], ...change,
})

const lines = [
  line({ uid: 'a' }),
  line({ uid: 'b', fallback: true }),
  line({ uid: 'c' }),
  line({ uid: 'd', fallback: true, speaker_ok: true }),
]

describe('what is asked', () => {
  it('asks about each thing once, in the order of the lines', () => {
    const text = textCheck([difference(), difference({ id: 'd2', uids: ['a'], approved: true })])
    const flags = [flag(), flag({ uid: 'd', index: 3 })]
    expect(checksOf(lines, text, flags).map(c => [c.uid, c.kind])).toEqual([['a', 'speaker'], ['b', 'lost'], ['c', 'difference']])
    expect(new Set(checksOf(lines, text, flags).map(c => c.id)).size).toBe(3)
  })

  it('asks nothing when the answer is the speaker that the line has', () => {
    // The lines of one narrator, who is called as the narrator of a book with several voices is.
    const narration = flag({ uid: 'a', kind: 'narration_as_character', speaker: 'NARRATOR' })
    const asked = (speaker: string) => checksOf([line({ uid: 'a', speaker })], textCheck([]), [narration]).length
    expect([asked('Narrator'), asked('Anna')]).toEqual([0, 1])
  })

  it('gives a difference without uids to its row, without rows to the first line', () => {
    const text = textCheck([difference({ uids: [], rows: [1] }), difference({ id: 'd2', uids: [], rows: [] })])
    expect(checksOf(lines, text, []).filter(c => c.kind === 'difference').map(c => c.uid)).toEqual(['a', 'b'])
  })

  it('has no differences for a script of another book, or without the check', () => {
    expect(checksOf(lines, textCheck([difference({ other_book: true, kind: 'changed' })]), [])).toHaveLength(1)
    expect(checksOf(lines, null, [])).toHaveLength(1)
  })

  const diff = (change: Partial<Difference>): Check => ({ id: 'x', uid: 'a', kind: 'difference', difference: difference(change) })
  const spoke = (change: Partial<SpeakerFlag>): Check => ({ id: 'x', uid: 'a', kind: 'speaker', flag: flag(change) })
  const put = (text: string) => ({ text, does: 'put_back' })
  const edit = { text: 'Edit the line', does: 'edit' }
  const leave = (text: string) => ({ text, does: 'leave' })
  const ok = (text: string) => ({ text, does: 'speaker_ok' })
  const to = (text: string, speaker: string) => ({ text, does: 'speaker', speaker })
  const berg = line({ uid: 'a', speaker: 'ВАРХЕНН' })
  const narrator = line({ uid: 'a' })

  const wordings: [string, Check, typeof berg, object][] = [
    ['one word missing', diff({}), narrator, { text: 'The book has one more word here:', quote: 'вот', answers: [put('Put it back'), leave('Leave it out')] }],
    ['words missing that cannot be put back', diff({ book_text: 'раз два три четыре пять', can_put_back: false }), narrator,
      { text: 'The book has 5 more words here:', quote: 'раз два три четыре пять', answers: [edit, leave('Leave it out')] }],
    ['words added', diff({ kind: 'extra', line_text: 'лишнее', book_text: '' }), narrator,
      { text: 'This is not in the book:', quote: 'лишнее', answers: [put('Take it out'), leave('Keep it')] }],
    ['words twice', diff({ kind: 'repeated', line_text: 'два раза' }), narrator,
      { text: 'This stands here twice:', quote: 'два раза', answers: [put('Take one out'), leave('Keep both')] }],
    ['another word', diff({ kind: 'changed', book_text: 'дом', line_text: 'дым', can_put_back: false }), narrator,
      { text: 'The book says «дом», the line says «дым».', answers: [edit, leave('Keep the line')] }],
    ['words moved', diff({ kind: 'moved', line_text: 'сюда', can_put_back: false }), narrator,
      { text: 'The book has this at another place:', quote: 'сюда', answers: [edit, leave('Keep it')] }],
    ['a lost speaker', { id: 'x', uid: 'a', kind: 'lost' }, narrator,
      { text: 'The text model could not tell who speaks here.', answers: [{ text: 'Ask it again', does: 'ask_again' }, ok('Narrator is right')] }],
    ['narration given to a character', spoke({ kind: 'narration_as_character', speaker: 'NARRATOR' }), berg,
      { text: 'The book has no speech mark here. Is this the narrator?', answers: [to('Change to Narrator', 'NARRATOR'), ok('Keep Вархенн')] }],
    ['speech in the narration', spoke({ kind: 'speech_in_narration', paragraph_speakers: ['БЕРГ', 'ЛИДИЯ', 'ЦИВ', 'АНДАН'] }), narrator,
      { text: 'The book marks this as speech. Who says it?', answers: [to('Change to Берг', 'БЕРГ'), to('Change to Лидия', 'ЛИДИЯ'), to('Change to Цив', 'ЦИВ'), ok('Keep Narrator')] }],
    ['the book names the speaker', spoke({}), berg,
      { text: 'The book says that Берг speaks here.', answers: [to('Change to Берг', 'БЕРГ'), ok('Keep Вархенн')] }],
    ['a mixed line', spoke({ kind: 'mixed_line' }), berg,
      { text: 'A part of this line is narration.', answers: [edit, ok('Keep it')] }],
    ['a gender that does not fit', spoke({ kind: 'gender', reason: 'the verb is a woman’s' }), berg,
      { text: 'The verb is a woman’s.', answers: [to('Change to Берг', 'БЕРГ'), ok('Keep Вархенн')] }],
    ['an unknown label without a suggestion', spoke({ kind: 'unknown_label', reason: 'nobody is called that', speaker: null }), berg,
      { text: 'Nobody is called that.', answers: [ok('Keep Вархенн')] }],
  ]

  it.each(wordings)('%s', (_name, check, row, expected) => expect(wording(check, row)).toEqual(expected))
})
