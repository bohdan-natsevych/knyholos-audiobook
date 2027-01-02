// What the Script screen asks about its lines: differences from the book, lost speakers and doubtful ones.
import type { Difference, Line, SpeakerFlag, TextCheck } from '../api/types'
import { displayName } from './names'

export type Check = { id: string; uid: string } & (
  | { kind: 'difference'; difference: Difference }
  | { kind: 'lost' }
  | { kind: 'speaker'; flag: SpeakerFlag }
)

export interface Answer {
  text: string
  does: 'put_back' | 'leave' | 'ask_again' | 'speaker_ok' | 'speaker' | 'edit'
  speaker?: string
}

// In the order of the lines.
export function checksOf(lines: Line[], text: TextCheck | null, flags: SpeakerFlag[]): Check[] {
  const found = new Map<string, Check[]>()
  const add = (check: Check) => {
    const list = found.get(check.uid)
    if (list) list.push(check)
    else found.set(check.uid, [check])
  }
  const fine = new Set<string>()
  const readAs = new Map(lines.map(line => [line.uid, displayName(line.speaker)]))
  for (const line of lines) {
    if (line.speaker_ok) fine.add(line.uid)
    else if (line.fallback) add({ id: `l:${line.uid}`, uid: line.uid, kind: 'lost' })
  }
  for (const flag of flags) {
    // One narrator who is called "Narrator" is no other speaker than NARRATOR for the user.
    const asks = !flag.speaker || displayName(flag.speaker) !== readAs.get(flag.uid)
    if (asks && !fine.has(flag.uid)) add({ id: `s:${flag.uid}:${flag.kind}`, uid: flag.uid, kind: 'speaker', flag })
  }
  for (const difference of text?.discrepancies ?? []) {
    // A script of another book is no difference to answer.
    if (difference.approved || difference.other_book) continue
    const uid = difference.uids[0] ?? lines[difference.rows[0] ?? 0]?.uid
    if (uid) add({ id: `d:${difference.id}`, uid, kind: 'difference', difference })
  }
  return lines.flatMap(line => found.get(line.uid) ?? [])
}

const edit: Answer = { text: 'Edit the line', does: 'edit' }
const leave = (text: string): Answer => ({ text, does: 'leave' })
const fine = (text: string): Answer => ({ text, does: 'speaker_ok' })
const changeTo = (label: string): Answer => ({ text: `Change to ${displayName(label)}`, does: 'speaker', speaker: label })

function ofDifference(d: Difference): { text: string; quote?: string; answers: Answer[] } {
  const putBack = (text: string): Answer => (d.can_put_back ? { text, does: 'put_back' } : edit)
  switch (d.kind) {
    case 'missing': {
      const words = d.book_text.trim().split(/\s+/).length
      return {
        text: words === 1 ? 'The book has one more word here:' : `The book has ${words} more words here:`,
        quote: d.book_text,
        answers: [putBack('Put it back'), leave('Leave it out')],
      }
    }
    case 'extra':
      return { text: 'This is not in the book:', quote: d.line_text, answers: [putBack('Take it out'), leave('Keep it')] }
    case 'repeated':
      return { text: 'This stands here twice:', quote: d.line_text, answers: [putBack('Take one out'), leave('Keep both')] }
    case 'changed':
      return {
        text: `The book says «${d.book_text}», the line says «${d.line_text}».`,
        answers: [putBack("Take the book's words"), leave('Keep the line')],
      }
    case 'moved':
      return { text: 'The book has this at another place:', quote: d.line_text || d.book_text, answers: [edit, leave('Keep it')] }
  }
}

function ofSpeaker(flag: SpeakerFlag, line: Line): { text: string; answers: Answer[] } {
  const keep = fine(`Keep ${displayName(line.speaker)}`)
  const suggested = flag.speaker ? [changeTo(flag.speaker)] : []
  switch (flag.kind) {
    case 'narration_as_character':
      return { text: 'The book has no speech mark here. Is this the narrator?', answers: [changeTo(flag.speaker ?? 'NARRATOR'), keep] }
    case 'speech_in_narration':
      return { text: 'The book marks this as speech. Who says it?', answers: [...flag.paragraph_speakers.slice(0, 3).map(changeTo), keep] }
    case 'attribution':
      return {
        text: flag.speaker ? `The book says that ${displayName(flag.speaker)} speaks here.` : 'The book names another speaker here.',
        answers: [...suggested, keep],
      }
    case 'mixed_line':
      return { text: 'A part of this line is narration.', answers: [edit, fine('Keep it')] }
    default:
      return { text: `${flag.reason.charAt(0).toUpperCase()}${flag.reason.slice(1)}.`, answers: [...suggested, keep] }
  }
}

export function wording(check: Check, line: Line): { text: string; quote?: string; answers: Answer[] } {
  if (check.kind === 'difference') return ofDifference(check.difference)
  if (check.kind === 'speaker') return ofSpeaker(check.flag, line)
  return {
    text: 'The text model could not tell who speaks here.',
    answers: [{ text: 'Ask it again', does: 'ask_again' }, fine(`${displayName(line.speaker)} is right`)],
  }
}
