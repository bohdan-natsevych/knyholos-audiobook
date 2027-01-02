// What the clip check of a line found, in words.
import type { LineCheck } from '../api/types'

export const PAGE_NOTE = 'Accepted on the page'
export const CHECKS_OFF = 'the clip checks are off' // the reason of the server for a clip that was not heard then

// The words of a line and of what was heard, each with how it was matched (clip_check.compare_words).
export interface CheckReview {
  take: string
  line: [string, string][]
  heard: [string, string][]
  can_accept: boolean
  confirmable: { identifier: string; heard: string } | null
  confirmed: [string, string][]
}

export const DIFFERS = new Set(['similar', 'missing', 'extra', 'uncertain'])

const REASONS: Record<string, string> = {
  'ends early': 'The end was not heard.',
  'misses words': 'Words were left out.',
  'repeats words': 'Words were repeated.',
  'extra words': 'More was heard than the line says.',
  'too long': 'The recording is too long for its text.',
  identifier: 'A code or a number was heard in another form.',
  'latin word': 'A word in Latin letters was heard in another form.',
  'protected word': 'A number or a “not” was heard differently.',
}

export const reasonText = (check: LineCheck): string =>
  REASONS[check.reason ?? ''] ?? `The check is not sure: ${check.reason}.`

// A reason of the server as a sentence.
export const sentence = (reason: string): string =>
  `${reason.charAt(0).toUpperCase()}${reason.slice(1)}${/[.!?]$/.test(reason) ? '' : '.'}`
