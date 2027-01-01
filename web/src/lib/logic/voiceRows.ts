// What a row of a voice shows, from the reply of GET /api/voices.
import type { Line, VoiceRow } from '../api/types'
import type { Track } from '../state/player.svelte'
import { clipUrl } from './clips'
import { displayName } from './names'

export type VoiceState =
  | 'waiting' | 'no_audio' | 'edited' | 'changed' | 'version' | 'check' | 'unheard' | 'heard' | 'alias' | 'broken' | 'other'
export type Source = 'description' | 'recording' | 'saved' | 'ready' | 'same'

export interface Row {
  label: string
  name: string
  lines: number
  recorded: number // of its lines and those of its aliases
  state: VoiceState
  note: string
  description: string | null
  sample: string | null // what the clip says, or is to say
  clip: string | null // that of `target` for an alias
  length: number
  source: Source
  voice: VoiceRow
  target: string | null // whose voice an alias uses in the end
}

export const presetName = (voice: string): string =>
  voice.split('_').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ')

const aliasOf = (voice: VoiceRow): string => {
  const alias = (voice.config.alias_of ?? voice.config.alias) as unknown
  const label = typeof alias === 'string' ? alias.trim() : ''
  return label === voice.name ? '' : label
}

// The end of the chain of aliases of `voice`, or the circle that it runs into.
function follow(voice: VoiceRow, byName: Map<string, VoiceRow>): { target: string | null; circle: string[] | null } {
  const chain = [voice.name]
  for (let next = aliasOf(voice); next; ) {
    if (chain.includes(next)) return { target: null, circle: [...chain, next] }
    chain.push(next)
    const row = byName.get(next)
    next = row ? aliasOf(row) : ''
  }
  return { target: chain.length > 1 ? chain.at(-1)! : null, circle: null }
}

const broken = (voice: VoiceRow) => voice.type_refused ?? (voice.problems.join('; ') || null)
const presetOf = (voice: VoiceRow) => (voice.config.type === 'custom' && voice.has_voice ? (voice.config.voice ?? '') : '')
const clipOf = (voice: VoiceRow) =>
  voice.config.type === 'clone' && voice.has_voice ? (voice.config.ref_audio ?? null) : null

function sourceOf(voice: VoiceRow): Source {
  if (aliasOf(voice)) return 'same'
  if (presetOf(voice)) return 'ready'
  const clip = clipOf(voice)?.replaceAll('\\', '/')
  if (!clip || voice.config.ref_designer || voice.config.text_digest) return 'description'
  return clip.startsWith('designed_voices/') ? 'saved' : 'recording'
}

// What the clip of a voice says, else what it is to say.
const sampleOf = (voice: VoiceRow): string | null =>
  (clipOf(voice) && voice.config.ref_text) || voice.description?.ref_text || null

function stateOf(voice: VoiceRow, heard: (clip: string) => boolean): { state: VoiceState; note: string } {
  const at = (state: VoiceState, note: string) => ({ state, note })
  const why = broken(voice)
  if (why) return at('broken', `No voice works: ${why}`)
  if (voice.version) return at('version', 'New version to compare')
  if (voice.sample_check) return at('check', 'Sample to check')
  if (voice.text_changed) return at('changed', 'Text changed, voice not yet')
  const clip = clipOf(voice)
  if (clip && !clipUrl(clip)) return at('other', 'Your recording') // a file elsewhere on this PC, which the page cannot play
  if (clip) return heard(clip) ? at('heard', 'Heard') : at('unheard', 'Not heard yet')
  const preset = presetOf(voice)
  if (preset) return at('other', `Ready-made voice, ${presetName(preset)}`)
  if (!voice.description) return at('waiting', 'No description yet')
  return voice.description.edited ? at('edited', 'Edited by you') : at('no_audio', 'No audio yet')
}

// Most lines first, the narrator as one of them.
export function rowsOf(voices: VoiceRow[], lines: Line[], heard: (clip: string) => boolean): Row[] {
  const byName = new Map(voices.map(voice => [voice.name, voice]))
  const chains = new Map(voices.map(voice => [voice.name, follow(voice, byName)]))
  const recorded = new Map<string, number>() // of each speaker and its aliases
  const add = (label: string) => recorded.set(label, (recorded.get(label) ?? 0) + 1)
  for (const line of lines) {
    if (line.status !== 'done' || !line.has_word) continue
    add(line.speaker)
    const owner = chains.get(line.speaker)?.target
    if (owner) add(owner)
  }

  const rows = voices.map((voice): Row => {
    const { target, circle } = chains.get(voice.name)!
    const alias = !!(target || circle)
    const shown = (target && byName.get(target)) || voice
    let state = stateOf(voice, heard)
    if (circle)
      state = { state: 'broken', note: `No voice works: its aliases lead in a circle: ${circle.map(displayName).join(' -> ')}` }
    else if (target)
      state = { state: 'alias', note: `Same voice as ${displayName(target)}${voice.has_voice ? '' : ', who has none'}` }
    const clip = circle ? null : clipOf(shown)
    return {
      label: voice.name,
      name: displayName(voice.name),
      lines: voice.lines,
      recorded: recorded.get(voice.name) ?? 0,
      ...state,
      description: shown.description?.description || null,
      sample: sampleOf(shown),
      clip,
      length: clip ? (shown.seconds ?? 0) : 0,
      source: alias ? 'same' : sourceOf(voice),
      voice,
      target,
    }
  })
  return rows.sort((a, b) => b.lines - a.lines)
}

// Whether the aliases of `from` go through `to`: `to` cannot use its voice then.
export function leadsTo(voices: VoiceRow[], from: string, to: string): boolean {
  const byName = new Map(voices.map(voice => [voice.name, voice]))
  const seen = new Set<string>()
  for (let label = from; !seen.has(label); ) {
    seen.add(label)
    const voice = byName.get(label)
    label = voice ? aliasOf(voice) : ''
    if (label === to) return true
    if (!label) return false
  }
  return false
}

// --- What comes next ------------------------------------------------------------------------------------------------

// The speakers that have a voice of their own, or need one.
export const own = (rows: Row[]): Row[] => rows.filter(row => row.source !== 'same')
export const works = (row: Row): boolean => row.voice.has_voice && !broken(row.voice)
export const needsVoice = (rows: Row[]): Row[] => own(rows).filter(row => !works(row))
export const undescribed = (rows: Row[]): Row[] => own(rows).filter(row => !row.description)

// Those that a run for the speakers without a voice makes one for: never over a clip that the user chose.
export const creatable = (rows: Row[]): Row[] =>
  needsVoice(rows).filter(
    row => !row.voice.has_voice || row.voice.config.type !== 'clone' || !!row.voice.config.ref_designer,
  )

export function phaseOf(rows: Row[]): 'describe' | 'create' | 'listen' {
  const needed = needsVoice(rows)
  if (needed.some(row => !row.description)) return 'describe'
  return needed.length ? 'create' : 'listen'
}

// Each pair once, asked at the speaker with fewer lines.
export function samePerson(rows: Row[]): { label: string; other: string }[] {
  const place = new Map(own(rows).map((row, index) => [row.label, index]))
  const asked = new Map<string, { label: string; other: string }>()
  for (const row of own(rows)) {
    for (const other of row.voice.similar) {
      const there = place.get(other)
      if (there === undefined) continue
      const [first, later] = place.get(row.label)! < there ? [row.label, other] : [other, row.label]
      asked.set(`${first}\n${later}`, { label: later, other: first }) // `rows` has the most lines first
    }
  }
  return [...asked.values()].sort((a, b) => place.get(a.label)! - place.get(b.label)!)
}

// --- The sounds of the rows -----------------------------------------------------------------------------------------

export function trackOf(row: Row): Track | null {
  const src = row.clip && clipUrl(row.clip)
  return row.clip && src ? { key: `voice:${row.label}`, src, length: row.length, clip: row.clip } : null
}

// The file that the sound `key` is of now, null when it is gone; undefined for a key that is not of a voice of the book.
export function clipOfKey(rows: Row[], key: string): string | null | undefined {
  const [kind, ...rest] = key.split(':')
  if (kind !== 'voice' && kind !== 'version' && kind !== 'take') return undefined
  const take = kind === 'take' ? Number(rest.shift()) : 0
  const row = rows.find(r => r.label === rest.join(':'))
  if (!row) return null
  if (kind === 'voice') return row.clip
  if (kind === 'version') return row.voice.version?.ref_audio ?? null
  return row.voice.sample_check?.takes[take]?.audio ?? null
}

// --- A narrator without a description -------------------------------------------------------------------------------

const SHORTEST = 200 // of a first sample
const LONGEST = 300

// The first lines of the script, up to the end of the first sentence past 200 characters, 300 at most.
export function openingSample(lines: Line[]): string {
  const text = lines.map(line => line.text.trim()).filter(Boolean).join(' ')
  if (text.length <= SHORTEST) return text
  const end = /[.!?…]+["'»”)]*(?=\s|$)/g
  end.lastIndex = SHORTEST
  const found = end.exec(text)
  if (found && end.lastIndex <= LONGEST) return text.slice(0, end.lastIndex)
  if (text.length <= LONGEST) return text
  const cut = text.lastIndexOf(' ', LONGEST)
  return text.slice(0, cut > SHORTEST ? cut : LONGEST)
}
