// How far the recording is, and how long the rest of it takes.
import type { Job, Line } from '../api/types'
import { checkOf, isRecorded, stateOf } from './lineState'
import { num } from './numbers'

export interface Counts {
  total: number // lines with a word
  recorded: number
  passed: number
  checking: number
  toCheck: number
  waiting: number // not recorded
  notChecked: number
}

export function countsOf(lines: Line[]): Counts {
  const counts = { total: 0, recorded: 0, passed: 0, checking: 0, toCheck: 0, waiting: 0, notChecked: 0 }
  for (const line of lines) {
    if (!line.has_word) continue
    counts.total++
    if (!isRecorded(line)) {
      counts.waiting++
      continue
    }
    counts.recorded++
    const state = stateOf(line)
    if (state === 'passed') counts.passed++
    else if (state === 'checking') counts.checking++
    else if (state === 'check') counts.toCheck++
    else if (state === 'not_checked') counts.notChecked++
  }
  return counts
}

export function charactersLeft(lines: Line[], toRender: string[]): number {
  const left = new Set(toRender)
  return lines.reduce((sum, line) => (left.has(line.uid) ? sum + line.text.length : sum), 0)
}

// How a recording of lines ended for the user. A line that was recorded and failed its check is no failure: it is one of
// those that need an ear. Null while the list of the lines is still that of before the end.
export function endOfRecording(job: Job, lines: Line[]): Job | null {
  if (job.state !== 'failed') return job
  const reasons = (job.outputs.reasons ?? {}) as Record<string, string>
  const named = lines.filter(line => line.uid in reasons)
  if (named.some(line => line.status === 'generating')) return null
  const failed = named.filter(line => line.status === 'error')
  if (failed.length) return { ...job, error: reasons[failed[0]!.uid]!, outputs: { ...job.outputs, failed: failed.length } }
  return named.some(line => line.check_blocks && checkOf(line)?.state === 'failed') ? { ...job, state: 'succeeded' } : job
}

// `numbers`: the lines whose direction leaves no room for their words.
export function tooLongText(numbers: number[]): string {
  if (numbers.length === 1)
    return `The direction of line ${num(numbers[0]!)} is too long for the speech model. Shorten it.`
  const all = numbers.map(num)
  const named = all.length > 6 ? [...all.slice(0, 5), `${all.length - 5} more`] : all
  return `The directions of lines ${named.slice(0, -1).join(', ')} and ${named.at(-1)} are too long for the speech model. Shorten them.`
}

const FIRST_GUESS = 6.8 // characters a second, until enough lines were seen getting done
const ENOUGH = 20 // lines

// The speed of one recording run, from the lines that are seen getting done.
export class Speed {
  private since: number | null = null
  private last = 0
  private waiting = new Set<string>()
  private done = 0
  private characters = 0

  // `now` in milliseconds.
  see(lines: Line[], now: number): void {
    this.since ??= now
    for (const line of lines) {
      if (!line.has_word) continue
      if (line.status !== 'done') this.waiting.add(line.uid)
      else if (this.waiting.delete(line.uid)) {
        this.done++
        this.characters += line.text.length
        this.last = now
      }
    }
  }

  secondsFor(characters: number): number {
    const seconds = this.since === null ? 0 : (this.last - this.since) / 1000
    const speed = this.done >= ENOUGH && seconds > 0 ? this.characters / seconds : FIRST_GUESS
    return characters / speed
  }
}
