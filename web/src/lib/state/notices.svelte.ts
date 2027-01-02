// The short messages above the screen.
import { ApiError } from '../api/client'
import { log } from './log.svelte'
import { route } from './route.svelte'

export interface Button {
  text: string
  press(): void
}
export interface Notice {
  id: number
  text: string
  tone: 'ok' | 'bad' | 'plain'
  buttons: Button[]
  seconds?: number // goes by itself after so long
}

const SHOW_LOG: Button = { text: 'Show log', press: () => (log.open = true) }
export const OPEN_MODELS: Button = { text: 'Open Settings', press: () => route.go('settings', 'models') }

class Notices {
  list = $state.raw<Notice[]>([])
  private next = 1

  show(notice: Omit<Notice, 'id'>): number {
    const id = this.next++
    this.list = [...this.list, { ...notice, id }]
    if (notice.seconds) setTimeout(() => this.close(id), notice.seconds * 1000)
    return id
  }

  close(id: number): void {
    this.list = this.list.filter(notice => notice.id !== id)
  }

  // What the page could not do, with the way to the log. A model or a graphics card that is not there is settled in
  // Settings; `again` asks for the same once more.
  failed(error: unknown, again?: () => void): number {
    const text = error instanceof Error ? error.message : String(error)
    const { model_error, device_error } = error instanceof ApiError ? error.body : {}
    if (device_error) return this.show({ text, tone: 'plain', buttons: [OPEN_MODELS] })
    if (!model_error) return this.show({ text, tone: 'bad', buttons: [SHOW_LOG] })
    const retry = again ? [{ text: 'Try again', press: again }] : []
    return this.show({ text, tone: 'plain', buttons: [SHOW_LOG, OPEN_MODELS, ...retry] })
  }
}

export let notices = new Notices()

export function reset(): void {
  notices = new Notices()
}
