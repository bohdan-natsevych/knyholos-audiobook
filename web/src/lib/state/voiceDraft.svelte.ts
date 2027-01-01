// The texts of the voice that the panel edits. What is typed is saved 800 ms after the last key, and before anything
// else is done with the voice.
import type { Row, Source } from '../logic/voiceRows'
import { voices } from './voices.svelte'

const WAIT = 800

interface Texts {
  description: string
  sample: string
}
const same = (a: Texts, b: Texts) => a.description === b.description && a.sample === b.sample

class VoiceDraft {
  label = $state<string | null>(null)
  source = $state<Source>('description') // the one that the panel shows
  description = $state('')
  sample = $state('')
  private base = $state.raw<Texts>({ description: '', sample: '' }) // those of the app
  private sent = $state.raw<{ label: string; texts: Texts; done: Promise<boolean> } | null>(null) // on the way to it
  private queue: Promise<unknown> = Promise.resolve()
  private timer: ReturnType<typeof setTimeout> | undefined

  private get pending() {
    return this.sent && this.sent.label === this.label ? this.sent : null
  }
  // Typed, and not on the way.
  get dirty(): boolean {
    return !same(this, this.pending?.texts ?? this.base)
  }
  // The app takes no empty text.
  get filled(): boolean {
    return !!this.description.trim() && !!this.sample.trim()
  }
  // Something that can be saved is not saved yet.
  get unsaved(): boolean {
    return !!this.label && (!!this.pending || (this.dirty && this.filled))
  }

  // `opening`: the sample of a speaker that has no texts. An open one keeps what was typed.
  open(row: Row, opening = ''): void {
    if (row.label === this.label) return
    clearTimeout(this.timer)
    this.label = row.label
    this.source = row.source
    const entry = row.voice.description
    this.base = { description: entry?.description ?? '', sample: entry?.ref_text ?? opening }
    this.description = this.base.description
    this.sample = this.base.sample
  }

  // The texts of the app changed: what was not typed follows them. The app takes the blanks off the ends of a text.
  // While a write is on its way, a reply can still have the texts of before.
  follow(row: Row): void {
    const entry = row.voice.description
    if (row.label !== this.label || this.pending || !entry) return
    const next = { ...this.base }
    if (entry.description.trim() !== this.base.description.trim()) {
      if (this.description === this.base.description) this.description = entry.description
      next.description = entry.description
    }
    if (entry.ref_text.trim() !== this.base.sample.trim()) {
      if (this.sample === this.base.sample) this.sample = entry.ref_text
      next.sample = entry.ref_text
    }
    if (!same(next, this.base)) this.base = next
  }

  typed(): void {
    clearTimeout(this.timer)
    this.timer = setTimeout(() => void this.flush(), WAIT)
  }

  // Save what was typed. False when a text is empty, or when it could not be saved; a notice says why.
  flush(): Promise<boolean> {
    clearTimeout(this.timer)
    const label = this.label
    if (!label || !this.dirty) return this.pending?.done ?? Promise.resolve(true)
    if (!this.filled) return Promise.resolve(false)
    const texts = { description: this.description, sample: this.sample }
    const done = this.queue.then(async () => {
      const saved = await voices.write(label, texts.description, texts.sample)
      if (saved && this.label === label) this.base = texts
      if (this.sent?.texts === texts) this.sent = null
      return saved
    })
    this.queue = done.catch(() => false)
    this.sent = { label, texts, done }
    return done
  }

  // Forget the draft; what could not be saved keeps it.
  async close(): Promise<void> {
    const label = this.label
    if (this.unsaved && !(await this.flush())) return
    if (this.label === label) this.discard()
  }

  discard(): void {
    clearTimeout(this.timer)
    this.label = null
  }
}

export let voiceDraft = new VoiceDraft()

export function reset(): void {
  voiceDraft.discard()
  voiceDraft = new VoiceDraft()
}
