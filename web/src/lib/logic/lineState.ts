// What the recording of a line is, and the word for it.
import type { Line, LineCheck } from '../api/types'

export type LineState =
  | 'not_spoken' | 'recording' | 'error' | 'waiting' | 'outdated' | 'checking' | 'check' | 'not_checked' | 'accepted'
  | 'passed' | 'too_short' | 'recorded'

export const STATE_TEXT: Record<LineState, string> = {
  not_spoken: 'Not spoken',
  recording: 'Recording',
  error: 'Not recorded',
  waiting: 'Waiting',
  outdated: 'Out of date',
  checking: 'Checking',
  check: 'To check',
  not_checked: 'Not checked',
  accepted: 'Accepted',
  passed: 'Passed',
  too_short: 'Too short to check',
  recorded: 'Recorded',
}

// The check of the recording that the line has now.
export const checkOf = (line: Line): LineCheck | null =>
  line.check && line.check.take === line.clip_version ? line.check : null

// The first that applies.
export function stateOf(line: Line): LineState {
  if (!line.has_word) return 'not_spoken'
  if (line.status === 'generating') return line.queued ? 'waiting' : 'recording'
  if (line.status === 'error') return 'error'
  if (line.status === 'pending') return line.audio_path ? 'outdated' : 'waiting'
  const check = checkOf(line)
  if (check?.accepted && !line.check_blocks) return 'accepted'
  if (check?.state === 'pending' || check?.state === 'checking') return 'checking'
  if (line.check_blocks) return check?.state === 'failed' || check?.state === 'uncertain' ? 'check' : 'not_checked'
  if (check?.state === 'passed') return 'passed'
  if (check?.state === 'exempt') return 'too_short'
  return 'recorded'
}

export const isRecorded = (line: Line): boolean => line.has_word && line.status === 'done'
