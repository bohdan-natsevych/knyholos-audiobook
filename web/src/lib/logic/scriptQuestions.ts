// The questions of the Book and Script screens.
import type { Question } from '../state/questions.svelte'
import { count, roughly } from './numbers'

const toRecord = (recorded: number) => count(recorded, 'recorded line has', 'recorded lines have')

export function againQuestion(f: { lines: number; recorded: number; note: string }): Question {
  const recorded = f.recorded ? `, and ${toRecord(f.recorded)} to be recorded again` : ''
  return {
    title: 'Make the script again?',
    text: `The ${count(f.lines, 'line')} and your changes to them are replaced${recorded}. The voices stay. A backup is saved first.`,
    yes: 'Make it again',
    tell: f.note,
  }
}

export function reviewQuestion(f: { lines: number; edited: boolean; recorded: number; note: string; seconds: number }): Question {
  const text = [
    'The text model reads the lines again and corrects wrong speakers.',
    f.edited ? 'Your changes to the lines are replaced.' : '',
    f.recorded ? `${toRecord(f.recorded)} to be recorded again.` : '',
    'A backup is saved first.',
  ]
  const time = roughly(f.seconds)
  return {
    title: 'Check the speakers?',
    text: text.filter(Boolean).join(' '),
    yes: 'Check',
    tell: f.note ? `${f.note}, ${time}` : time.replace(/^./, c => c.toUpperCase()),
    fields: [
      { name: 'around', label: 'Read the lines around each line', kind: 'tick', value: true },
      { name: 'window', label: 'Lines before and after', kind: 'number', value: 4, min: 1, max: 12 },
    ],
  }
}

export function loadQuestion(name: string, current: string, hasWork: boolean): Question {
  const work = ' with its script, voices, recordings and audiobook files. Saved voices stay. A backup is saved first.'
  return { title: 'Load another book?', text: `${name} replaces ${current}${hasWork ? work : '.'}`, yes: 'Load it' }
}

export const openQuestion = (name: string): Question => ({
  title: `Open “${name}”?`,
  text: 'It replaces the book, script, voices, recordings and settings you have now. A backup is saved first.',
  yes: 'Open it',
})

export const deleteQuestion = (name: string): Question => ({
  title: `Delete “${name}”?`,
  text: 'This cannot be undone.',
  yes: 'Delete',
})
