// The questions of the Recording screen.
import type { Question } from '../state/questions.svelte'
import { displayName } from './names'
import { count, num } from './numbers'

export function speakerAgainQuestion(speakers: { label: string; recorded: number }[], note: string): Question {
  const recorded = (label: unknown) => speakers.find(speaker => speaker.label === label)?.recorded ?? 0
  return {
    title: 'Record one speaker again',
    text: 'Choose the speaker.',
    yes: values => `Record ${count(recorded(values.speaker), 'line')} again`,
    tell: note,
    fields: [
      {
        name: 'speaker',
        label: 'Speaker',
        kind: 'choice',
        value: speakers[0]?.label ?? '',
        options: speakers.map(s => ({ value: s.label, text: `${displayName(s.label)}, ${count(s.recorded, 'recorded line')}` })),
      },
    ],
  }
}

export const allAgainQuestion = (recorded: number, note: string): Question => ({
  title: 'Record everything again?',
  text: recorded === 1 ? 'The recorded line is recorded again.' : `All ${num(recorded)} recorded lines are recorded again.`,
  yes: 'Record again',
  tell: note,
})

export const acceptUncheckedQuestion = (n: number): Question => ({
  title: `Accept ${count(n, 'recording')} without a check?`,
  text:
    n === 1
      ? 'It was recorded while the checks were off and goes into the audiobook as it is.'
      : 'They were recorded while the checks were off and go into the audiobook as they are.',
  yes: `Accept ${num(n)}`,
  fields: [{ name: 'note', label: 'Note', kind: 'text', value: '', placeholder: 'Why they are fine', required: true }],
})
