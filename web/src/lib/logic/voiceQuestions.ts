// The questions of the screens of the voices.
import type { Question } from '../state/questions.svelte'
import { count } from './numbers'

const recordedAgain = (lines: number) => `${count(lines, 'recorded line is', 'recorded lines are')} recorded again with it.`
const listed = (names: string[]) =>
  names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`

export const samePersonQuestion = (name: string, other: string, recorded: number): Question => ({
  title: `Use the voice of ${other} for ${name}?`,
  text: recordedAgain(recorded),
  yes: 'Use it',
})

export const changeQuestion = (names: string[], recorded: number): Question => ({
  title: `Change the voice of ${listed(names)}?`,
  text: recordedAgain(recorded),
  yes: 'Change',
})

// A designed voice gets new audio, and voices of the book use it: the app saves a backup first.
export const designChangeQuestion = (names: string[], recorded: number): Question => ({
  ...changeQuestion(names, recorded),
  text: [recorded ? recordedAgain(recorded) : '', 'A backup is saved first.'].filter(Boolean).join(' '),
})

export const makeAllQuestion = (voices: number, tell: string): Question => ({
  title: voices === 1 ? 'Make the voice again?' : `Make all ${voices} voices again?`,
  text: 'Every voice gets a new version. You compare it with the current one and choose.',
  yes: `Make ${count(voices, 'version')}`,
  tell,
})

export const describeAgainQuestion = (descriptions: number, tell: string): Question => ({
  title: 'Describe all voices again?',
  text:
    (descriptions === 1
      ? 'A new description replaces the one you have, also if you edited it.'
      : `New descriptions replace the ${descriptions} you have, also those you edited.`) +
    ' The voices stay until you make new versions. A backup is saved first.',
  yes: 'Describe again',
  tell,
})

export const keepQuestion = (name: string): Question => ({
  title: 'Keep this voice for other books',
  text: '',
  yes: 'Keep it',
  fields: [{ name: 'name', label: 'Name', kind: 'text', value: name }],
})

export const deleteSavedQuestion = (name: string): Question => ({
  title: `Delete ${name}?`,
  text: 'Voices of this book that use it keep their sound. This cannot be undone.',
  yes: 'Delete',
})
