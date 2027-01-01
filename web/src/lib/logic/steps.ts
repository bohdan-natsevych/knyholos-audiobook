// The lines of the sidebar and of the footer, from the facts about the book (spec section 5).
import type { Job, Screen } from '../api/types'
import { count, num } from './numbers'

export interface Facts {
  book: string | null
  scripted: boolean
  single: boolean // one narrator
  lines: number
  speakers: number
  percent: number // of the book that a script run has read
  started: boolean // a script run has done something
  job: Job | null
  aliases: number // speakers that use the voice of another
  described: number // of the others
  voiced: number
  recorded: number
  toRecord: number
  preview: boolean
  final: boolean
  toCheck: number | null // null while the lines are not checked
  unheard: number // voices
}

export const SCREEN_NAMES: Record<Screen, string> = {
  book: 'Book', script: 'Script', voices: 'Voices', recording: 'Recording', audiobook: 'Audiobook',
  'saved-voices': 'Saved voices', settings: 'Settings',
}

export interface Step {
  id: Screen
  name: string
  line: string
  done: boolean
}

function scriptLine(f: Facts): string {
  if (f.job?.kind === 'script') {
    const p = f.job.progress
    return p?.step === 'lines' && p.total ? `${Math.floor((100 * p.done) / p.total)}% of the book` : 'Learning who is who'
  }
  if (f.scripted) return f.single ? count(f.lines, 'line') : count(f.speakers, 'speaker')
  return f.started ? 'Stopped' : 'Not started'
}

const allVoiced = (f: Facts) => f.scripted && f.speakers > 0 && f.voiced === f.speakers

function voicesLine(f: Facts): string {
  if (!f.scripted) return 'Not started'
  if (f.single) return '1 voice'
  const p = f.job?.progress
  if (f.job?.kind === 'persona') {
    if (p?.step === 'descriptions') return `${num(p.done)} of ${num(p.total)} described`
    if (p?.step === 'voices') return `${num(p.done)} of ${num(p.total)} voices`
    return 'Reading the lines'
  }
  if (f.job?.kind === 'voices' && p) return `${num(p.done)} of ${num(p.total)} voices`
  if (allVoiced(f)) return count(f.voiced, 'voice')
  if (f.voiced) return `${num(f.voiced)} of ${num(f.speakers)} voices`
  if (!f.described) return 'Not started'
  const toDescribe = f.speakers - f.aliases
  return f.described >= toDescribe ? 'Described' : `${num(f.described)} of ${num(toDescribe)} described`
}

function recordingLine(f: Facts): string {
  if (!f.scripted || !f.recorded) return 'Not started'
  return f.toRecord ? `${num(f.recorded)} of ${count(f.recorded + f.toRecord, 'line')}` : count(f.recorded, 'line')
}

export function stepStates(f: Facts): Step[] {
  const step = (id: Screen, line: string, done: boolean): Step => ({ id, name: SCREEN_NAMES[id], line, done })
  return [
    step('book', f.book ?? 'No book', !!f.book),
    step('script', scriptLine(f), f.scripted),
    step('voices', voicesLine(f), allVoiced(f)),
    step('recording', recordingLine(f), f.scripted && f.recorded > 0 && !f.toRecord),
    step('audiobook', f.final ? 'Ready' : f.preview ? 'Preview made' : 'Not made yet', f.final),
  ]
}

export interface Footer {
  back: Screen | null
  note: string
  next: Screen | null
  nextText: string
  on: boolean // whether the next step can work
}

const footer = (back: Screen | null, note: string, next: Screen | null, nextText: string, on: boolean): Footer => ({
  back, note, next, nextText, on,
})

export function footerOf(screen: Screen, f: Facts): Footer {
  switch (screen) {
    case 'book': {
      let note = ''
      if (!f.book) note = 'Choose a book to start.'
      else if (!f.scripted)
        note = f.single ? 'Next: the book is split into lines.' : 'Next: the text model splits the book into lines.'
      return footer(null, note, 'script', 'Continue to Script', !!f.book)
    }
    case 'script': {
      const note = !f.scripted ? 'Voices opens when the script is ready.' : f.toCheck === 0 ? 'Nothing left to check.' : ''
      return footer('book', note, 'voices', 'Continue to Voices', f.scripted)
    }
    case 'voices': {
      let note = 'Recording opens when every speaker has a voice.'
      if (allVoiced(f)) note = f.unheard ? `${count(f.unheard, 'voice')} not heard yet.` : ''
      return footer('script', note, 'recording', 'Continue to Recording', allVoiced(f))
    }
    case 'recording': {
      let note = 'Recording starts when every speaker has a voice.'
      if (allVoiced(f)) {
        if (!f.recorded) note = 'A preview needs at least one recorded line.'
        else note = f.toRecord ? `${count(f.toRecord, 'line is', 'lines are')} not recorded yet.` : 'Every line is recorded.'
      }
      return footer('voices', note, 'audiobook', 'Continue to Audiobook', f.recorded > 0)
    }
    case 'audiobook':
      return footer('recording', '', null, '', false)
    default:
      return footer(null, '', 'book', 'Back to the book', true)
  }
}
