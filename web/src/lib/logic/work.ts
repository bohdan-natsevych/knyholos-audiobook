// The texts about work and models.
import type { Job, Kind, ModelId, ModelRow, Plan, Screen } from '../api/types'
import { displayName } from './names'
import { count, gb, num } from './numbers'

const SCREENS: Record<Kind, Screen> = {
  script: 'script', review: 'script', persona: 'voices', voices: 'voices', render: 'recording', line: 'recording',
  check_clips: 'recording', clip_check: 'recording', merge: 'audiobook', m4b_export: 'audiobook',
  audacity_export: 'audiobook', lora_training: 'saved-voices',
}
export const screenOf = (kind: Kind): Screen => SCREENS[kind]

const WORK: Partial<Record<Kind, string>> = {
  script: 'Split the book into lines', review: 'Check the speakers', persona: 'Describe the voices',
  voices: 'Create the voices', render: 'Record the lines', line: 'Record the line', check_clips: 'Check the recordings',
  merge: 'Join the recorded lines', m4b_export: 'Join the recorded lines', audacity_export: 'Join the recorded lines',
}

export function progressNote(job: Job): string {
  const p = job.progress
  if (!p) return 'Working'
  const of = `${num(p.done)} of ${num(p.total)}`
  switch (p.step) {
    case 'guide':
      return 'Learning who is who'
    case 'lines':
      return `${p.total ? Math.floor((100 * p.done) / p.total) : 0}% of the book`
    case 'review':
      return `Batch ${Math.min(p.done + 1, p.total)} of ${p.total}`
    case 'discovery':
      return `Reading the lines, ${of}`
    case 'descriptions':
      return `Writing, ${of}`
    case 'voices':
    case 'record':
      return of
    default:
      return 'Working'
  }
}

const modelName = (id: ModelId, rows: ModelRow[]): string => {
  const name = rows.find(row => row.id === id)?.name ?? `${id} model`
  return name.charAt(0).toLowerCase() + name.slice(1)
}
const theModels = (ids: ModelId[], rows: ModelRow[]) => ids.map(id => `the ${modelName(id, rows)}`).join(' and ')

// The GPU memory of the models together, null when that of one is not known.
function size(ids: ModelId[], rows: ModelRow[]): number | null {
  let sum = 0
  for (const id of ids) {
    const own = rows.find(row => row.id === id)?.gb
    if (own === null || own === undefined) return null
    sum += own
  }
  return sum
}

export interface CardStep {
  label: string
  note: string
  state: 'done' | 'now' | 'waiting'
}

export function cardSteps(job: Job, rows: ModelRow[]): CardStep[] {
  const closes = job.models?.closes ?? []
  const opens = job.models?.opens ?? []
  const phase = job.models?.state ?? 'ready'
  const steps: CardStep[] = []
  if (closes.length) {
    const freed = size(closes, rows)
    steps.push({
      label: `Close ${theModels(closes, rows)}`,
      note: phase === 'closing' ? 'Closing' : freed === null ? 'Closed' : `Closed, ${gb(freed)} GB free`,
      state: phase === 'closing' ? 'now' : 'done',
    })
  }
  if (opens.length) {
    const needed = size(opens, rows)
    const label = `Start ${theModels(opens, rows)}`
    if (phase === 'closing') steps.push({ label, note: 'Waiting', state: 'waiting' })
    else if (phase === 'opening')
      steps.push({ label, note: needed === null ? 'Starting' : `Starting, needs ${gb(needed)} GB`, state: 'now' })
    else steps.push({ label, note: needed === null ? 'Ready' : `Ready, uses ${gb(needed)} GB`, state: 'done' })
  }
  const working = phase === 'ready'
  steps.push({
    label: WORK[job.kind] ?? job.title,
    note: !working ? 'Waiting' : job.state === 'queued' ? 'Waits for other work' : progressNote(job),
    state: working ? 'now' : 'waiting',
  })
  return steps
}

export function planNote(plan: Plan | null, rows: ModelRow[]): string {
  if (!plan) return ''
  if (plan.problem) return plan.problem
  if (!plan.needs.length) return 'Needs no model'
  const parts = []
  if (plan.closes.length) parts.push(`closes ${theModels(plan.closes, rows)}`)
  if (plan.opens.length) parts.push(`starts ${theModels(plan.opens, rows)}`)
  if (parts.length) return parts.join(', ').replace(/^./, c => c.toUpperCase())
  const open = theModels(plan.needs, rows).replace(/^./, c => c.toUpperCase())
  return `${open} ${plan.needs.length === 1 ? 'is' : 'are'} open already`
}

export function modelNote(row: ModelRow): string {
  const holds = row.gb === null ? '' : `, ${gb(row.gb)} GB`
  switch (row.state) {
    case 'closed':
      return 'Closed'
    case 'opening':
      return row.gb === null ? 'Starting' : `Starting, needs ${gb(row.gb)} GB`
    case 'open':
      return `${row.in_use ? 'Working' : 'Open'}${holds}`
    case 'closing':
      return 'Closing'
    case 'online':
      return 'Online'
    case 'not_answering':
      return 'Not answering'
  }
}

export const waits = (job: Job): string => `Waits: ${job.title.replace(/^[A-Z](?=[a-z]+ )/, c => c.toLowerCase())} is running`

// What the book has when a job has ended. `voiced`: the speakers whose voice works.
export interface Made {
  lines: number
  speakers: number
  percent: number
  voiced: number
  toCheck: number // recordings that the user has to hear
  toRecord: number
  notChecked: number
  failure?: string // why a render failed
  file?: string | null // the name of the file that an export made
  preview?: boolean // whether that file is a preview
}

// A run that only describes names the speakers that it left without a description.
function describedText(job: Job, now: Made): string | null {
  if (job.state === 'cancelled') return 'Stopped. The descriptions made so far are kept.'
  const without = job.outputs.without_description as string[] | undefined
  if (without === undefined) return null
  if (job.state === 'failed')
    return without.length
      ? `${count(without.length, 'speaker has', 'speakers have')} no description: ${without.map(displayName).join(', ')}.`
      : null
  const one = now.speakers === 1
  const done = one ? 'The voice is described.' : `All ${num(now.speakers)} voices are described.`
  if (now.voiced === now.speakers) return done
  return `${done} ${one ? 'Read the text, then create the voice.' : 'Read the texts, then create the voices.'}`
}

function voicesText(job: Job, now: Made): string | null {
  if (job.state === 'cancelled') return 'Stopped. The voices made so far are kept.'
  const { made = [], versions = [], failed = {} } = job.outputs as {
    made?: string[]
    versions?: string[]
    failed?: Record<string, string>
  }
  if (job.state === 'failed') {
    const why = Object.entries(failed).map(([label, reason]) => `${displayName(label)}: ${reason}`)
    return why.length ? `${count(why.length, 'voice')} could not be made: ${why.join('; ')}` : null
  }
  const texts = []
  if (made.length) {
    if (now.voiced === now.speakers && now.speakers > 1) texts.push(`All ${num(now.speakers)} voices are ready to listen to.`)
    else if (made.length === 1) texts.push(`${displayName(made[0]!)} has a voice.`)
    else texts.push(`${num(made.length)} voices are ready to listen to.`)
  }
  if (versions.length)
    texts.push(
      versions.length === 1
        ? `A new version of ${displayName(versions[0]!)} is ready to compare.`
        : `${num(versions.length)} new versions are ready to compare.`,
    )
  return texts.join(' ') || null
}

function recordedText(job: Job, now: Made): string {
  if (job.state === 'cancelled') return 'Paused. The recorded lines are kept.'
  if (job.state === 'failed') {
    const failed = Number(job.outputs.failed ?? 0)
    if (failed) return `${count(failed, 'line was', 'lines were')} not recorded: ${now.failure ?? job.error}`
    return job.error ?? `${job.title}: failed.`
  }
  // Lines that were changed while they were recorded wait for the next start.
  if (now.toRecord) return `${job.title}: done.`
  if (!now.toCheck) return 'All lines are recorded.'
  return `All lines are recorded, ${num(now.toCheck)} of them ${now.toCheck === 1 ? 'needs' : 'need'} your ear.`
}

function checkedText(job: Job, now: Made): string {
  if (job.state === 'cancelled') return 'Stopped. What was checked is kept.'
  if (job.state === 'failed') return job.error ?? `${job.title}: failed.`
  // A check of one line leaves others unheard.
  if (now.notChecked) return `${job.title}: done.`
  if (!now.toCheck) return 'All recordings are checked.'
  return `All recordings are checked: ${num(now.toCheck)} ${now.toCheck === 1 ? 'needs' : 'need'} your ear.`
}

function exportedText(job: Job, now: Made): string {
  if (job.state === 'cancelled') return 'Stopped. No file was made.'
  if (job.state === 'failed') return job.error ?? `${job.title}: failed.`
  if (!now.file) return `${job.title}: done.`
  return now.preview ? `The preview is ready: ${now.file}.` : `The audiobook is ready: ${now.file}.`
}

// Whether a job failed because its models could not be there.
export const withoutModel = (job: Job): boolean => job.state === 'failed' && job.models?.state === 'failed'

export function endedText(job: Job, now: Made): string {
  if (withoutModel(job) && job.error) return job.error
  const voices = job.kind === 'persona' ? describedText(job, now) : job.kind === 'voices' ? voicesText(job, now) : null
  if (voices) return voices
  if (job.kind === 'render') return recordedText(job, now)
  if (job.kind === 'check_clips') return checkedText(job, now)
  if (screenOf(job.kind) === 'audiobook') return exportedText(job, now)
  if (job.state === 'failed') return job.error ?? `${job.title}: failed.`
  const done = job.state === 'succeeded'
  if (job.kind === 'script') {
    if (done) return `The script is ready: ${count(now.lines, 'line')}, ${count(now.speakers, 'speaker')}.`
    return now.percent > 0
      ? `Stopped. The lines of the first ${now.percent}% of the book are kept. The next start goes on from there.`
      : 'Stopped. Nothing was made yet.'
  }
  if (job.kind === 'review')
    return done ? 'The speakers are checked.' : 'Stopped. What was checked is kept. The next start goes on from there.'
  return done ? `${job.title}: done.` : 'Stopped. What was finished is kept.'
}
