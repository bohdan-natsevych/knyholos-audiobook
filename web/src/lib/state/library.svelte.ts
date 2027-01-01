// The two libraries of saved voices, which every book can use.
import { get, send } from '../api/client'
import type { LibraryEntry } from '../api/types'
import { clipUrl } from '../logic/clips'
import { displayName } from '../logic/names'
import { notices } from './notices.svelte'
import { player } from './player.svelte'
import { project } from './project.svelte'

export interface Saved {
  id: string
  kind: 'designed' | 'recording'
  name: string
  clip: string
  text: string | null // what the clip says
  description: string | null
  language: string | null
  from: 'you' | 'book' | 'other' // who made it: you, or persona generation for this book or another one
  seconds: number | null // of a recording
}

const KINDS = {
  designed: { api: '/api/voice_design', folder: 'designed_voices' },
  recording: { api: '/api/clone_voices', folder: 'clone_voices' },
}

// A voice that persona generation made has the label of its speaker as its name.
export const savedName = (entry: Saved): string => (entry.from === 'you' ? entry.name : displayName(entry.name))

// Where a saved voice is from, as a list of them says it.
export const originText = (entry: Saved): string => {
  if (entry.from === 'book') return 'From this book'
  if (entry.from === 'other') return 'From another book'
  return entry.kind === 'designed' ? 'Designed by you' : 'Your recording'
}

// The key of the sound of a saved voice (player.toggle).
export const savedSound = (entry: Saved): string => `saved:${entry.kind}:${entry.id}`

class Library {
  private lists = $state.raw<Record<'designed' | 'recording', LibraryEntry[]>>({ designed: [], recording: [] })

  entries: Saved[] = $derived.by(() => {
    const book = project.book?.source_id
    return (['designed', 'recording'] as const).flatMap(kind =>
      this.lists[kind].map(entry => ({
        id: entry.id,
        kind,
        name: entry.name,
        clip: `${KINDS[kind].folder}/${entry.filename}`,
        text: entry.sample_text || null,
        description: entry.description || null,
        language: entry.language ?? null,
        from: !entry.persona || !entry.source_id ? 'you' : entry.source_id === book ? 'book' : 'other',
        seconds: entry.seconds ?? null,
      })),
    )
  })

  async refresh(): Promise<void> {
    const [designed, recording] = await Promise.all([
      get<LibraryEntry[]>('/api/voice_design/list'),
      get<LibraryEntry[]>('/api/clone_voices/list'),
    ])
    this.lists = { designed, recording }
    this.silence()
  }

  // Stop the sound of a saved voice that got other audio, or is gone.
  private silence(): void {
    const key = player.key
    if (!key?.startsWith('saved:')) return
    const entry = this.entries.find(e => savedSound(e) === key)
    if (!entry || clipUrl(entry.clip) !== player.src) player.forget(key)
  }

  // Delete a voice from its library. False when it is still there; a notice says why.
  async remove(entry: Saved): Promise<boolean> {
    try {
      await send('DELETE', `${KINDS[entry.kind].api}/${encodeURIComponent(entry.id)}`)
    } catch (error) {
      notices.failed(error)
      return false
    }
    player.forget(savedSound(entry))
    await this.refresh().catch(() => {}) // it is asked for again when it is shown
    return true
  }
}

export let library = new Library()

export function reset(): void {
  library = new Library()
}
