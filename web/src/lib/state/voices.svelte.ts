// The voices of the speakers, and their changes.
import { ApiError, getWithHeaders, send } from '../api/client'
import type { StartReply, VoiceDescription, VoiceRow } from '../api/types'
import { clipUrl } from '../logic/clips'
import { clipOfKey, rowsOf, samePerson, type Row } from '../logic/voiceRows'
import { heard } from './heard.svelte'
import { jobs } from './jobs.svelte'
import { lines } from './lines.svelte'
import { notices } from './notices.svelte'
import { player } from './player.svelte'
import { project } from './project.svelte'
import { changed, schedule, working } from './schedule'

const CHANGED_ELSEWHERE = 'The voices were changed in another window. The list shows them now.'

const pathOf = (label: string, what: string) => `/api/voices/${encodeURIComponent(label)}/${what}`
// Another one once a voice or a version of the speaker was made.
const signature = (voice: VoiceRow | undefined) =>
  `${voice?.has_voice}|${voice?.config.ref_audio ?? ''}|${voice?.version?.id ?? ''}`

// A job of this page that makes voices, and what each of its speakers had when it started.
interface Making {
  job: string
  before: Map<string, { signature: string; kind: 'voice' | 'version' }>
}

class Voices {
  revision = $state.raw<string | null>(null)
  private listed = $state.raw<VoiceRow[]>([])
  private started = $state.raw<Making | null>(null)
  private asked = 0 // a reply that is older than a later request is left

  // Nothing while the script is of another book.
  rows: VoiceRow[] = $derived(project.status?.stages?.other_book ? [] : this.listed)
  // What the screens show of them.
  list: Row[] = $derived(rowsOf(this.rows, lines.all, clip => heard.has(clip)))
  // Who may be the same person as another speaker, by the speaker that is asked. Only once the other one has a voice:
  // the app takes no alias of a speaker without one.
  pairs = $derived(
    new Map(
      samePerson(this.list)
        .filter(pair => this.rows.find(voice => voice.name === pair.other)?.has_voice)
        .map(pair => [pair.label, pair.other]),
    ),
  )

  async refresh(): Promise<void> {
    const number = ++this.asked
    const reply = await getWithHeaders<VoiceRow[]>('/api/voices')
    if (number !== this.asked) return
    this.listed = reply.body ?? []
    this.revision = reply.headers.get('x-voices-revision')
    this.silence()
  }

  // Stop a sound whose clip was replaced or deleted.
  private silence(): void {
    const key = player.key
    if (!key) return
    const clip = clipOfKey(this.list, key)
    if (clip !== undefined && (!clip || clipUrl(clip) !== player.src)) player.forget(key)
  }

  // Whether lines of this speaker can be recorded: its voice, or the one that its alias leads to, has a route and no problem.
  works(label: string): boolean {
    let row = this.rows.find(voice => voice.name === label)
    const seen = new Set<string>()
    while (row?.config.alias_of && !seen.has(row.name)) {
      seen.add(row.name)
      const target = row.config.alias_of
      const next = this.rows.find(voice => voice.name === target)
      if (!next) break // a speaker without lines has no row: the alias has its route
      row = next
    }
    return !!row?.route && !row.problems.length
  }

  // Whether a job of this page is making a voice of this speaker now.
  making(label: string): 'voice' | 'version' | null {
    const started = this.started
    const before = started?.before.get(label)
    if (!started || !before || !jobs.active.some(job => job.id === started.job)) return null
    return signature(this.rows.find(voice => voice.name === label)) === before.signature ? before.kind : null
  }

  private async failed(error: unknown, refused?: (detail: string) => void): Promise<void> {
    if (error instanceof ApiError && error.body.voices_changed) {
      notices.show({ text: CHANGED_ELSEWHERE, tone: 'plain', buttons: [], seconds: 8 })
      await this.refresh().catch(() => {}) // the poll asks again
    } else if (refused && error instanceof ApiError && (error.status === 422 || error.status === 409)) {
      refused(error.message)
    } else notices.failed(error)
  }

  // A request that changes voices; false when nothing was changed, and who asked or a notice says why.
  private async change(request: () => Promise<unknown>, refused?: (detail: string) => void): Promise<boolean> {
    try {
      await request()
    } catch (error) {
      await this.failed(error, refused)
      return false
    }
    changed()
    await this.refresh().catch(() => {}) // the poll asks again
    return true
  }

  // Settings of the voices, by speaker.
  save(change: Record<string, object>, refused?: (detail: string) => void): Promise<boolean> {
    return this.change(async () => {
      const body = { revision: this.revision, voices: change }
      this.revision = (await send<{ revision: string }>('POST', '/api/save_voice_config', body)).revision
    }, refused)
  }

  async describe(again: boolean): Promise<void> {
    await jobs.start('/api/voices/describe', { again })
  }

  // The texts of the user for a voice. False when they were not saved.
  async write(label: string, description: string, sample: string): Promise<boolean> {
    let reply: { description: VoiceDescription }
    try {
      reply = await send('PUT', pathOf(label, 'description'), { description, ref_text: sample })
    } catch (error) {
      await this.failed(error)
      return false
    }
    this.asked++ // a list that was asked for before has the texts of before
    this.listed = this.listed.map(voice => (voice.name === label ? { ...voice, description: reply.description } : voice))
    await this.refresh().catch(() => {}) // saved: the poll asks again
    return true
  }

  // `labels`: null for every speaker without a voice; one that has a voice gets a version beside it.
  async create(labels: string[] | null): Promise<StartReply | null> {
    const rows = this.rows
    const reply = (await jobs.start('/api/voices/create', { speakers: labels })) as
      | (StartReply & { speakers?: string[] })
      | null
    if (reply) {
      const before = (reply.speakers ?? []).map(label => {
        const voice = rows.find(v => v.name === label)
        const has = !!voice?.has_voice && !voice.type_refused && !voice.problems.length
        return [label, { signature: signature(voice), kind: has ? 'version' : 'voice' }] as const
      })
      this.started = { job: reply.job_id, before: new Map(before) }
    }
    return reply
  }

  private versionOf(label: string): string | undefined {
    return this.rows.find(voice => voice.name === label)?.version?.id
  }

  useVersion(label: string): Promise<boolean> {
    const id = this.versionOf(label)
    return this.change(() => send('POST', pathOf(label, 'version'), { id }))
  }

  dropVersion(label: string): Promise<boolean> {
    const id = this.versionOf(label) ?? ''
    return this.change(() => send('DELETE', `${pathOf(label, 'version')}?id=${encodeURIComponent(id)}`))
  }

  // Into the saved voices, for other books.
  keep(label: string, name: string): Promise<boolean> {
    return this.change(() => send('POST', pathOf(label, 'keep'), { name }))
  }

  // The take of a sample that was heard differently, and the text that is right.
  settle(label: string, take: number, use: 'script' | 'heard'): Promise<boolean> {
    const clip = this.rows.find(voice => voice.name === label)?.config.ref_audio
    return this.change(() => send('POST', pathOf(label, 'ref_check'), { take, use, ref_audio: clip }))
  }
}

export let voices = new Voices()

export function reset(): void {
  voices = new Voices()
}

schedule.add({
  name: 'voices',
  wait: () => (working('persona', 'voices') ? 2000 : 60000),
  run: () => voices.refresh(),
})
