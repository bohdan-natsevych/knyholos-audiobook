import { describe, expect, it } from 'vitest'
import { job, model, models, plan } from '../../test/samples'
import type { Job, Kind, Progress } from '../api/types'
import { cardSteps, endedText, modelNote, planNote, progressNote, screenOf, waits } from './work'

const rows = models().models
const at = (step: string, done: number, total: number): Job => job({ progress: { step, done, total } as Progress })

describe('texts about work', () => {
  it('names the screen of each kind', () => {
    const kinds: Kind[] = ['script', 'review', 'persona', 'voices', 'render', 'line', 'check_clips', 'clip_check', 'merge', 'm4b_export', 'audacity_export']
    expect(kinds.map(screenOf)).toEqual([
      'script', 'script', 'voices', 'voices', 'recording', 'recording', 'recording', 'recording', 'audiobook', 'audiobook', 'audiobook',
    ])
  })

  it.each([
    ['guide', 2, 5, 'Learning who is who'],
    ['lines', 31, 51, '60% of the book'],
    ['review', 11, 52, 'Batch 12 of 52'],
    ['review', 52, 52, 'Batch 52 of 52'],
    ['discovery', 3, 30, 'Reading the lines, 3 of 30'],
    ['descriptions', 4, 19, 'Writing, 4 of 19'],
    ['voices', 4, 19, '4 of 19'],
    ['record', 36, 1199, '36 of 1,199'],
  ])('progress %s %s of %s', (step, done, total, text) => expect(progressNote(at(step, done, total))).toBe(text))

  it('says Working without progress', () => expect(progressNote(job())).toBe('Working'))

  const change = (state: 'closing' | 'opening' | 'ready', closes: string[] = ['speech'], opens: string[] = ['text']) =>
    job({ models: { needs: ['text'], closes, opens, why: 'Why.', state } as Job['models'] })

  it('shows what closes, what opens and the work', () => {
    expect(cardSteps(change('closing'), rows)).toEqual([
      { label: 'Close the speech model', note: 'Closing', state: 'now' },
      { label: 'Start the text model', note: 'Waiting', state: 'waiting' },
      { label: 'Split the book into lines', note: 'Waiting', state: 'waiting' },
    ])
    expect(cardSteps(change('opening'), rows)).toEqual([
      { label: 'Close the speech model', note: 'Closed, 11.8 GB free', state: 'done' },
      { label: 'Start the text model', note: 'Starting, needs 10.4 GB', state: 'now' },
      { label: 'Split the book into lines', note: 'Waiting', state: 'waiting' },
    ])
    expect(cardSteps(change('ready', ['speech', 'voice']), rows)).toEqual([
      { label: 'Close the speech model and the voice model', note: 'Closed, 17.4 GB free', state: 'done' },
      { label: 'Start the text model', note: 'Ready, uses 10.4 GB', state: 'done' },
      { label: 'Split the book into lines', note: 'Working', state: 'now' },
    ])
  })

  it('leaves out the steps without a model and knows no size', () => {
    expect(cardSteps(change('opening', [], ['text']), [model({ gb: null })])).toEqual([
      { label: 'Start the text model', note: 'Starting', state: 'now' },
      { label: 'Split the book into lines', note: 'Waiting', state: 'waiting' },
    ])
    expect(cardSteps(job({ kind: 'merge', state: 'queued' }), rows)).toEqual([
      { label: 'Join the recorded lines', note: 'Waits for other work', state: 'now' },
    ])
  })

  it.each([
    ['review', 'Check the speakers'],
    ['persona', 'Describe the voices'],
    ['voices', 'Create the voices'],
    ['render', 'Record the lines'],
    ['line', 'Record the line'],
    ['check_clips', 'Check the recordings'],
    ['m4b_export', 'Join the recorded lines'],
    ['audacity_export', 'Join the recorded lines'],
  ])('the work of %s is "%s"', (kind, label) => expect(cardSteps(job({ kind: kind as Kind }), rows)[0]!.label).toBe(label))

  it('says what a plan does', () => {
    expect(planNote(plan({ closes: ['speech'] }), rows)).toBe('Closes the speech model, starts the text model')
    expect(planNote(plan(), rows)).toBe('Starts the text model')
    expect(planNote(plan({ opens: [] }), rows)).toBe('The text model is open already')
    expect(planNote(plan({ needs: [], opens: [] }), rows)).toBe('Needs no model')
    expect(planNote(plan({ problem: 'The text model is not downloaded yet.' }), rows)).toBe('The text model is not downloaded yet.')
    expect(planNote(null, rows)).toBe('')
  })

  it.each([
    [{ state: 'closed' }, 'Closed'],
    [{ state: 'opening' }, 'Starting, needs 10.4 GB'],
    [{ state: 'open' }, 'Open, 10.4 GB'],
    [{ state: 'open', in_use: true }, 'Working, 10.4 GB'],
    [{ state: 'closing' }, 'Closing'],
    [{ state: 'online', gb: null }, 'Online'],
    [{ state: 'not_answering', gb: null }, 'Not answering'],
    [{ state: 'open', gb: null }, 'Open'],
  ])('a model %j is "%s"', (change, text) => expect(modelNote(model(change as never))).toBe(text))

  it('says what is waited for', () => expect(waits(job())).toBe('Waits: making the script is running'))

  const now = { lines: 1199, speakers: 19, percent: 60 }
  it.each([
    [job({ state: 'succeeded' }), now, 'The script is ready: 1,199 lines, 19 speakers.'],
    [job({ state: 'cancelled' }), now, 'Stopped. The lines of the first 60% of the book are kept. The next start goes on from there.'],
    [job({ state: 'cancelled' }), { ...now, percent: 0 }, 'Stopped. Nothing was made yet.'],
    [job({ kind: 'review', state: 'succeeded' }), now, 'The speakers are checked.'],
    [job({ kind: 'review', state: 'cancelled' }), now, 'Stopped. What was checked is kept. The next start goes on from there.'],
    [job({ kind: 'merge', title: 'Making the MP3', state: 'succeeded' }), now, 'Making the MP3: done.'],
    [job({ kind: 'render', state: 'cancelled' }), now, 'Stopped. What was finished is kept.'],
    [job({ state: 'failed', error: 'The run wrote no script.' }), now, 'The run wrote no script.'],
  ])('tells how %# ended', (ended, facts, text) => expect(endedText(ended, facts)).toBe(text))
})
