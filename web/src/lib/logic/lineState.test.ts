import { describe, expect, it } from 'vitest'
import type { Line, LineCheck } from '../api/types'
import { line } from '../../test/samples'
import { isRecorded, STATE_TEXT, stateOf, type LineState } from './lineState'

const check = (state: LineCheck['state'], change: Partial<LineCheck> = {}): LineCheck => ({
  state, take: 't1', reason: null, heard: null, accepted: null, ...change,
})
const done = (found: LineCheck | null, change: Partial<Line> = {}) =>
  line({ status: 'done', audio_path: 'voicelines/a.wav', clip_version: 't1', check: found, ...change })
const accepted = { take: 't1', at: '', note: 'fine', state: 'failed' }

const states: [string, Line, LineState][] = [
  ['a line without a word', line({ has_word: false, status: 'done' }), 'not_spoken'],
  ['being recorded', line({ status: 'generating' }), 'recording'],
  ['of the run, before its turn', line({ status: 'generating', queued: true }), 'waiting'],
  ['that failed to record', line({ status: 'error', error: 'x' }), 'error'],
  ['changed since it was recorded', line({ status: 'pending', audio_path: 'voicelines/a.wav' }), 'outdated'],
  ['never recorded', line({ status: 'pending' }), 'waiting'],
  ['accepted', done(check('failed', { accepted })), 'accepted'],
  ['being heard', done(check('checking'), { check_blocks: true }), 'checking'],
  ['waiting for its check', done(check('pending'), { check_blocks: true }), 'checking'],
  ['heard wrong', done(check('failed'), { check_blocks: true }), 'check'],
  ['that the check is not sure about', done(check('uncertain'), { check_blocks: true }), 'check'],
  ['that nobody heard', done(check('unverified'), { check_blocks: true }), 'not_checked'],
  ['without a check', done(null, { check_blocks: true }), 'not_checked'],
  ['with a passed check of an older take', done(check('passed', { take: 't0' }), { check_blocks: true }), 'not_checked'],
  ['that passed', done(check('passed')), 'passed'],
  ['too short', done(check('exempt')), 'too_short'],
  ['with a failed check while the checks are off', done(check('failed')), 'recorded'],
  ['without a check while the checks are off', done(null), 'recorded'],
  // An acceptance given to a clip that nobody had heard does not cover a later failure: the server says it blocks.
  ['whose acceptance does not cover its failure', done(check('failed', { accepted }), { check_blocks: true }), 'check'],
]

describe('the state of a line', () => {
  it.each(states)('%s', (_name, given, state) => {
    expect(stateOf(given)).toBe(state)
    expect(STATE_TEXT[state]).toBeTruthy()
  })

  it('is recorded once its clip is done', () => {
    expect(isRecorded(done(null))).toBe(true)
    expect(isRecorded(line({ status: 'pending' }))).toBe(false)
    expect(isRecorded(done(null, { has_word: false }))).toBe(false)
  })
})
