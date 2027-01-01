// Asks the app on one schedule: a poll never overlaps itself, and all rest while the page is hidden.
import { ApiError } from '../api/client'
import { connection } from './connection.svelte'

const RETRY_MS = 2000 // between the requests while the app does not answer

export interface Poll {
  name: string
  wait(): number // ms until the next run, asked after each run
  run(): Promise<void>
}

interface Slot {
  poll: Poll
  timer: ReturnType<typeof setTimeout> | undefined
  running: boolean
  again: boolean // asked for while it ran
}

export class Poller {
  private slots = new Map<string, Slot>()
  private on = false

  constructor(polls: Poll[] = []) {
    for (const poll of polls) this.add(poll)
  }

  add(poll: Poll): void {
    const slot: Slot = { poll, timer: undefined, running: false, again: false }
    this.slots.set(poll.name, slot)
    this.run(slot)
  }

  start(): void {
    if (this.on) return
    this.on = true
    document.addEventListener('visibilitychange', this.shown)
    this.runAll()
  }

  stop(): void {
    this.on = false
    document.removeEventListener('visibilitychange', this.shown)
    for (const slot of this.slots.values()) this.rest(slot)
  }

  now(...names: string[]): void {
    for (const name of names) {
      const slot = this.slots.get(name)
      if (slot) this.run(slot)
    }
  }

  private shown = (): void => {
    if (document.hidden) for (const slot of this.slots.values()) this.rest(slot)
    else this.runAll()
  }

  private runAll(but?: Slot): void {
    for (const slot of this.slots.values()) if (slot !== but) this.run(slot)
  }

  private rest(slot: Slot): void {
    clearTimeout(slot.timer)
    slot.timer = undefined
    slot.again = false
  }

  private run(slot: Slot): void {
    if (!this.on || document.hidden) return
    if (slot.running) {
      slot.again = true
      return
    }
    this.rest(slot)
    slot.running = true
    let result: Promise<void>
    try {
      result = slot.poll.run()
    } catch (error) {
      result = Promise.reject(error)
    }
    result
      .then(
        () => this.answered(slot),
        error => this.failed(slot, error),
      )
      .finally(() => {
        slot.running = false
        if (slot.again) this.run(slot)
        else this.schedule(slot)
      })
  }

  private schedule(slot: Slot): void {
    clearTimeout(slot.timer)
    if (!this.on || document.hidden) return
    slot.timer = setTimeout(() => this.run(slot), connection.lost ? RETRY_MS : slot.poll.wait())
  }

  private answered(slot: Slot): void {
    if (!connection.lost) return
    connection.lost = false
    this.runAll(slot)
  }

  private failed(slot: Slot, error: unknown): void {
    if (!(error instanceof ApiError)) console.error(error)
    else if (error.status !== 0) this.answered(slot)
    else if (!connection.lost) {
      connection.lost = true
      for (const other of this.slots.values()) if (other !== slot && !other.running) this.schedule(other)
    }
  }
}
