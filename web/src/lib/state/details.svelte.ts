// The details of the audiobook, saved shortly after the last change, and which file is asked for.
import { get, send } from '../api/client'
import type { Details } from '../api/types'
import type { FileKind } from '../logic/finals'
import { notices } from './notices.svelte'

const SAVE_AFTER = 800 // ms

class AudiobookDetails {
  value = $state.raw<Details | null>(null)
  kind = $state<FileKind>('m4b')
  private pending: Partial<Details> = {}
  private timer: ReturnType<typeof setTimeout> | undefined
  private saved: Promise<unknown> = Promise.resolve()

  async load(): Promise<void> {
    const reply = await get<Details>('/api/project/details')
    this.value = { ...reply, ...this.pending }
  }

  change(part: Partial<Details>): void {
    if (!this.value) return
    this.value = { ...this.value, ...part }
    this.pending = { ...this.pending, ...part }
    clearTimeout(this.timer)
    this.timer = setTimeout(() => void this.flush().catch(error => notices.failed(error)), SAVE_AFTER)
  }

  // Save what was typed; rejects when it was not saved.
  async flush(): Promise<void> {
    clearTimeout(this.timer)
    const part = this.pending
    if (Object.keys(part).length) {
      this.pending = {}
      this.saved = this.saved
        .catch(() => {})
        .then(() => send('PUT', '/api/project/details', part))
        .catch(error => {
          this.pending = { ...part, ...this.pending }
          throw error
        })
    }
    await this.saved
  }

  stop(): void {
    clearTimeout(this.timer)
  }
}

export let details = new AudiobookDetails()

export function reset(): void {
  details.stop()
  details = new AudiobookDetails()
}
