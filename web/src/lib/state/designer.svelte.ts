// The voice that is designed on the Saved voices screen. It stays when another screen is opened.
import { get, send } from '../api/client'
import type { Job, Language } from '../api/types'
import { changeQuestion, designChangeQuestion } from '../logic/voiceQuestions'
import { own } from '../logic/voiceRows'
import { jobs } from './jobs.svelte'
import { library, type Saved } from './library.svelte'
import { notices } from './notices.svelte'
import { player } from './player.svelte'
import { questions } from './questions.svelte'
import { changed } from './schedule'
import { settings } from './settings.svelte'
import { voices } from './voices.svelte'

const SENTENCES: Record<Language, string> = {
  Russian: 'Долгая дорога вела через холмы к старому городу, где на площади уже зажигали фонари.',
  English: 'The long road led over the hills to the old town, where the lamps were being lit on the square.',
}

// The sound of the new sample (player.toggle).
export const PREVIEW = 'preview'

export interface Preview {
  file: string // preview_file of a save
  url: string
  language: string
  seconds: number
  warning?: string // why it cannot be saved
  text: string // what it says
}

const key = (clip: string | null | undefined) => (clip ?? '').replaceAll('\\', '/')

class Designer {
  editing = $state<string | null>(null) // the id of the designed voice that is changed
  name = $state('')
  description = $state('')
  typed = $state<string | null>(null) // the sample; null: the sentence of the book's language
  speaker = $state('') // who gets the voice when it is saved; '' is no one
  preview = $state.raw<Preview | null>(null)
  busy = $state(false)
  private waits: { job: string; text: string } | null = null

  constructor() {
    jobs.whenEnded(job => this.take(job))
  }

  get sample(): string {
    return this.typed ?? SENTENCES[settings.config?.language ?? 'Russian']
  }
  set sample(text: string) {
    this.typed = text
  }

  // A new voice.
  clear(): void {
    this.editing = this.typed = null
    this.name = this.description = this.speaker = ''
    this.drop()
  }

  edit(entry: Saved): void {
    this.clear()
    this.editing = entry.id
    this.name = entry.name
    this.description = entry.description ?? ''
    this.typed = entry.text
  }

  private drop(): void {
    player.forget(PREVIEW)
    this.preview = null
    this.waits = null
  }

  async make(): Promise<void> {
    const text = this.sample
    this.drop()
    const body = { description: this.description, sample_text: text }
    await jobs.start('/api/voice_design/sample', body, { started: reply => void this.wait(reply.job_id, text) })
  }

  private async wait(id: string, text: string): Promise<void> {
    this.drop()
    this.waits = { job: id, text }
    // One that has ended already is in no list of active jobs, so nothing tells when it ends.
    if (!jobs.active.some(job => job.id === id)) this.take(await get<Job>(`/api/jobs/${id}`).catch(() => null))
  }

  private take(job: Job | null): void {
    const waits = this.waits
    if (!job || !waits || job.id !== waits.job || job.state === 'queued' || job.state === 'running') return
    this.waits = null
    if (job.state !== 'succeeded') return // the foot of the page says why
    const out = job.outputs as { audio_url: string; language: string; duration: number; warning?: string }
    this.preview = {
      file: out.audio_url.split('/').at(-1)!,
      url: out.audio_url,
      language: out.language,
      seconds: out.duration,
      warning: out.warning,
      text: waits.text,
    }
  }

  private async once(work: () => Promise<void>): Promise<void> {
    if (this.busy) return
    this.busy = true
    try {
      await work()
    } catch (error) {
      notices.failed(error)
    } finally {
      this.busy = false
    }
  }

  // Give the saved entry to the speaker that was chosen, as its voice.
  private async give(speaker: string, id: string, text: string, description: string): Promise<void> {
    const entry = library.entries.find(e => e.kind === 'designed' && e.id === id)
    const row = voices.list.find(r => r.label === speaker)
    if (!entry || !row || key(row.voice.config.ref_audio) === entry.clip && row.source !== 'same') return
    if (row.recorded && !(await questions.ask(changeQuestion([row.name], row.recorded)))) return
    const alias = row.voice.config.alias_of ? { alias_of: null } : {}
    await voices.save({ [speaker]: { ...alias, type: 'clone', ref_audio: entry.clip, ref_text: text, description } })
  }

  saveNew(): Promise<void> {
    return this.once(async () => {
      const preview = this.preview
      const { speaker, description } = this
      const text = preview?.text ?? this.sample
      const source = preview ? { preview_file: preview.file, language: preview.language } : { copy_of: this.editing }
      const reply = await send<{ voice_id: string }>('POST', '/api/voice_design/save', {
        name: this.name,
        description,
        sample_text: text,
        ...source,
      })
      await library.refresh()
      this.clear()
      if (speaker) await this.give(speaker, reply.voice_id, text, description)
    })
  }

  // The voices of this book that use the entry get the new sound too.
  saveChanges(): Promise<void> {
    return this.once(async () => {
      const id = this.editing!
      const preview = this.preview
      const { speaker, description } = this
      const text = preview?.text ?? this.sample
      const clip = library.entries.find(e => e.kind === 'designed' && e.id === id)?.clip
      const users = preview
        ? own(voices.list).filter(r => r.voice.config.type === 'clone' && key(r.voice.config.ref_audio) === clip)
        : []
      const recorded = users.reduce((sum, row) => sum + row.recorded, 0)
      if (users.length && !(await questions.ask(designChangeQuestion(users.map(r => r.name), recorded)))) return
      await send('PUT', `/api/voice_design/${encodeURIComponent(id)}`, {
        name: this.name,
        description,
        text,
        preview_file: preview?.file ?? null,
        ...(preview ? { language: preview.language } : {}),
      })
      this.drop()
      this.typed = text
      changed()
      await Promise.all([library.refresh(), voices.refresh()])
      if (speaker) await this.give(speaker, id, text, description)
    })
  }
}

export let designer = new Designer()

export function reset(): void {
  designer = new Designer()
}
