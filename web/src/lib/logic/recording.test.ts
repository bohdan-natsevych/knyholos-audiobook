import { describe, expect, it } from 'vitest'
import type { Line, LineCheck } from '../api/types'
import { job, line } from '../../test/samples'
import { charactersLeft, countsOf, failureOf, Speed, tooLongText } from './recording'

const check = (state: LineCheck['state']): LineCheck => ({ state, take: 't1', reason: null, heard: null, accepted: null })
const done = (uid: string, state: LineCheck['state'], blocks: boolean) =>
  line({ uid, status: 'done', audio_path: 'voicelines/a.wav', clip_version: 't1', check: check(state), check_blocks: blocks })

const sample: Line[] = [
  done('a', 'passed', false),
  done('b', 'checking', true),
  done('c', 'failed', true),
  done('d', 'uncertain', true),
  done('e', 'unverified', true),
  line({ uid: 'f', status: 'pending' }),
  line({ uid: 'g', status: 'error' }),
  line({ uid: 'h', status: 'pending', audio_path: 'voicelines/h.wav' }),
  line({ uid: 'i', text: '* * *', has_word: false }),
]

describe('the progress of the recording', () => {
  it('counts', () =>
    expect(countsOf(sample)).toEqual({ total: 8, recorded: 5, passed: 1, checking: 1, toCheck: 2, waiting: 3, notChecked: 1 }))

  it('counts the characters that are left', () => {
    const rows = [line({ uid: 'a', text: 'abc' }), line({ uid: 'b', text: 'de' })]
    expect(charactersLeft(rows, ['a', 'gone'])).toBe(3)
    expect(charactersLeft(rows, [])).toBe(0)
  })

  it('measures its own speed after 20 lines', () => {
    const speed = new Speed()
    expect(speed.secondsFor(6800)).toBe(1000)
    const text = 'x'.repeat(100)
    const rows = (status: Line['status']) => Array.from({ length: 20 }, (_, i) => line({ uid: `u${i}`, status, text }))
    speed.see(rows('pending'), 0)
    speed.see(rows('done'), 100_000)
    expect(speed.secondsFor(2000)).toBeCloseTo(100)
  })

  it('keeps the first guess until 20 lines are seen getting done', () => {
    const speed = new Speed()
    speed.see([line({ uid: 'a', status: 'pending' })], 0)
    speed.see([line({ uid: 'a', status: 'done' })], 1000)
    expect(speed.secondsFor(6800)).toBe(1000)
  })
})

describe('why lines were not recorded', () => {
  it('is the reason of the first line that has one of its own', () => {
    const failed = job({ kind: 'render', outputs: { reasons: { a: 'it has no words', b: 'No GPU.', c: 'ends early' } } })
    const rows = [line({ uid: 'a', has_word: false }), line({ uid: 'b', status: 'error' }), sample[2]!]
    expect(failureOf(failed, rows)).toBe('No GPU.')
    expect(failureOf(failed, [sample[2]!])).toBe('ends early')
    expect(failureOf(failed, [])).toBeUndefined()
  })
})

it('names the lines whose direction is too long', () => {
  expect(tooLongText([41])).toBe('The direction of line 41 is too long for the speech model. Shorten it.')
  expect(tooLongText([2, 41])).toBe('The directions of lines 2 and 41 are too long for the speech model. Shorten them.')
  expect(tooLongText([1, 2, 3, 4, 5, 1006, 7])).toBe(
    'The directions of lines 1, 2, 3, 4, 5 and 2 more are too long for the speech model. Shorten them.',
  )
})
