import { describe, expect, it } from 'vitest'
import { job } from '../../test/samples'
import type { Progress } from '../api/types'
import { type Facts, footerOf, stepStates } from './steps'

const facts = (change: Partial<Facts> = {}): Facts => ({
  book: 'example1.txt', scripted: false, single: false, lines: 0, speakers: 0, percent: 0, started: false, job: null,
  aliases: 0, described: 0, voiced: 0, recorded: 0, toRecord: 0, preview: false, final: false, toCheck: 0, unheard: 0, ...change,
})
const scripted = { scripted: true, lines: 1199, speakers: 19, toRecord: 1199 }
const run = (kind: 'script' | 'persona' | 'voices', step?: string, done = 0, total = 0) =>
  job({ kind, progress: step ? ({ step, done, total } as Progress) : null })
const line = (n: number, change: Partial<Facts>) => stepStates(facts(change))[n]!.line

describe('the steps', () => {
  it('names the five steps', () => {
    expect(stepStates(facts()).map(s => [s.id, s.name])).toEqual([
      ['book', 'Book'], ['script', 'Script'], ['voices', 'Voices'], ['recording', 'Recording'], ['audiobook', 'Audiobook'],
    ])
  })

  it.each([
    [0, { book: null }, 'No book'],
    [0, {}, 'example1.txt'],
    [1, {}, 'Not started'],
    [1, { job: run('script') }, 'Learning who is who'],
    [1, { job: run('script', 'guide', 1, 5) }, 'Learning who is who'],
    [1, { job: run('script', 'lines', 31, 51) }, '60% of the book'],
    [1, { started: true, percent: 60 }, 'Stopped'],
    [1, scripted, '19 speakers'],
    [1, { ...scripted, single: true, lines: 1142, speakers: 1 }, '1,142 lines'],
    [2, {}, 'Not started'],
    [2, scripted, 'Not started'],
    [2, { ...scripted, job: run('persona', 'discovery', 3, 30) }, 'Reading the lines'],
    [2, { ...scripted, job: run('persona', 'descriptions', 7, 19) }, '7 of 19 described'],
    [2, { ...scripted, described: 7 }, '7 of 19 described'],
    [2, { ...scripted, described: 19 }, 'Described'],
    [2, { ...scripted, aliases: 2, described: 17 }, 'Described'],
    [2, { ...scripted, aliases: 2, described: 7 }, '7 of 17 described'],
    [2, { ...scripted, described: 19, job: run('voices', 'voices', 7, 19) }, '7 of 19 voices'],
    [2, { ...scripted, described: 19, voiced: 7 }, '7 of 19 voices'],
    [2, { ...scripted, described: 19, voiced: 19 }, '19 voices'],
    [2, { ...scripted, single: true, speakers: 1 }, '1 voice'],
    [3, scripted, 'Not started'],
    [3, { ...scripted, recorded: 36, toRecord: 1163 }, '36 of 1,199 lines'],
    [3, { ...scripted, recorded: 1199, toRecord: 0 }, '1,199 lines'],
    [4, {}, 'Not made yet'],
    [4, { preview: true }, 'Preview made'],
    [4, { preview: true, final: true }, 'Ready'],
  ])('step %s of %j reads "%s"', (n, change, text) => expect(line(n, change)).toBe(text))

  it('marks the finished steps', () => {
    const done = (change: Partial<Facts>) => stepStates(facts(change)).map(s => s.done)
    expect(done({ book: null })).toEqual([false, false, false, false, false])
    expect(done({ ...scripted, voiced: 19 })).toEqual([true, true, true, false, false])
    expect(done({ ...scripted, voiced: 19, recorded: 1199, toRecord: 0, final: true })).toEqual([true, true, true, true, true])
    expect(done({ ...scripted, voiced: 18 })[2]).toBe(false)
  })
})

describe('the footer', () => {
  const voiced = { ...scripted, described: 19, voiced: 19 }
  it.each([
    ['book', { book: null }, null, 'Choose a book to start.', 'script', 'Continue to Script', false],
    ['book', {}, null, 'Next: the text model splits the book into lines.', 'script', 'Continue to Script', true],
    ['book', { single: true }, null, 'Next: the book is split into lines.', 'script', 'Continue to Script', true],
    ['book', scripted, null, '', 'script', 'Continue to Script', true],
    ['script', {}, 'book', 'Voices opens when the script is ready.', 'voices', 'Continue to Voices', false],
    ['script', scripted, 'book', 'Nothing left to check.', 'voices', 'Continue to Voices', true],
    ['script', { ...scripted, toCheck: 2 }, 'book', '', 'voices', 'Continue to Voices', true],
    ['script', { ...scripted, toCheck: null }, 'book', '', 'voices', 'Continue to Voices', true],
    ['voices', scripted, 'script', 'Recording opens when every speaker has a voice.', 'recording', 'Continue to Recording', false],
    ['voices', { ...voiced, unheard: 3 }, 'script', '3 voices not heard yet.', 'recording', 'Continue to Recording', true],
    ['voices', { ...voiced, unheard: 1 }, 'script', '1 voice not heard yet.', 'recording', 'Continue to Recording', true],
    ['voices', voiced, 'script', '', 'recording', 'Continue to Recording', true],
    ['recording', scripted, 'voices', 'Recording starts when every speaker has a voice.', 'audiobook', 'Continue to Audiobook', false],
    ['recording', voiced, 'voices', 'A preview needs at least one recorded line.', 'audiobook', 'Continue to Audiobook', false],
    ['recording', { ...voiced, recorded: 36, toRecord: 1163 }, 'voices', '1,163 lines are not recorded yet.', 'audiobook', 'Continue to Audiobook', true],
    ['recording', { ...voiced, recorded: 1199, toRecord: 0 }, 'voices', 'Every line is recorded.', 'audiobook', 'Continue to Audiobook', true],
    ['audiobook', voiced, 'recording', '', null, '', false],
    ['settings', {}, null, '', 'book', 'Back to the book', true],
    ['saved-voices', {}, null, '', 'book', 'Back to the book', true],
  ] as const)('on %s with %j', (screen, change, back, note, next, nextText, on) =>
    expect(footerOf(screen, facts(change as Partial<Facts>))).toEqual({ back, note, next, nextText, on }),
  )
})
