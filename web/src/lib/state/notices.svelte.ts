// The short messages at the foot of the page.
import { log } from './log.svelte'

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

  // What the page could not do, with the way to the log.
  failed(error: unknown): void {
    const text = error instanceof Error ? error.message : String(error)
    this.show({ text, tone: 'bad', buttons: [{ text: 'Show log', press: () => (log.open = true) }] })
  }
}

export let notices = new Notices()

export function reset(): void {
  notices = new Notices()
}
