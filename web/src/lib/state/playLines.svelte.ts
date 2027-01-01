// Plays the recorded lines one after another, also while another screen is open.
import type { Line } from '../api/types'
import { clipUrl } from '../logic/clips'
import { isRecorded } from '../logic/lineState'
import { lines } from './lines.svelte'
import { player, type Track } from './player.svelte'

const keyOf = (uid: string | null) => `line:${uid}`

// The sound of the recording of a line, null without one.
export function trackOfLine(line: Line): Track | null {
  const src = isRecorded(line) && line.audio_path ? clipUrl(line.audio_path) : null
  return src ? { key: keyOf(line.uid), src } : null
}

class PlayLines {
  uid = $state<string | null>(null) // the line that plays, or played last
  private running = $state(false)
  // Not while it is paused, or another sound plays.
  on = $derived(this.running && player.playing && player.key === keyOf(this.uid))

  // From the line `from`, or from the first one.
  start(from?: string): void {
    this.running = true
    this.playFrom(Math.max(0, lines.all.findIndex(line => line.uid === from)))
  }

  stop(): void {
    this.running = false
    player.pause()
  }

  private playFrom(at: number): void {
    for (const line of lines.all.slice(at)) {
      const track = trackOfLine(line)
      if (!track) continue
      this.uid = line.uid
      player.play({ ...track, ended: () => this.after(line.uid) })
      return
    }
    this.running = false
  }

  private after(uid: string): void {
    const at = lines.all.findIndex(line => line.uid === uid)
    if (this.running && at >= 0) this.playFrom(at + 1)
    else this.running = false
  }
}

export let playLines = new PlayLines()

export function reset(): void {
  playLines = new PlayLines()
}
