// The one sound of the page. It goes on when another screen is opened.
import { heard } from './heard.svelte'
import { notices } from './notices.svelte'

export interface Track {
  key: string // what is played: the button of this key shows Pause
  src: string
  length?: number // seconds, until the file itself says it
  clip?: string // a voice sample: its clip is remembered as heard
  ended?(): void
}

const BROKEN = 'This recording cannot be played: the file is missing or damaged.'
const HEARD = 0.9 // of the length

class Player {
  key = $state<string | null>(null)
  src = $state<string | null>(null)
  playing = $state(false)
  at = $state(0)
  length = $state(0)
  private audio: HTMLAudioElement | null = null // made at the first press
  private track: Track | null = null

  // Another sound starts it at the start; the same one pauses or goes on.
  toggle(track: Track): void {
    if (this.playing && this.holds(track)) this.pause()
    else this.play(track)
  }

  play(track: Track): void {
    const audio = this.sound()
    if (!this.holds(track)) {
      this.key = track.key
      this.src = track.src
      this.at = 0
      this.length = track.length ?? 0
      audio.src = track.src
      audio.currentTime = 0
    }
    this.track = track
    this.playing = true
    // A file that cannot be played sends an error; anything else that refuses leaves it paused.
    void audio.play().catch(() => {
      if (audio.paused) this.playing = false
    })
  }

  pause(): void {
    this.audio?.pause()
    this.playing = false
  }

  stop(): void {
    this.pause()
    this.key = this.src = null
    this.track = null
    this.at = this.length = 0
  }

  seek(key: string, at: number): void {
    if (key !== this.key || !this.audio) return
    this.audio.currentTime = at
    this.at = at
  }

  // The clip of `key` is gone: its sound stops.
  forget(key: string): void {
    if (key === this.key) this.stop()
  }

  private holds(track: Track): boolean {
    return track.key === this.key && track.src === this.src
  }

  private sound(): HTMLAudioElement {
    if (this.audio) return this.audio
    const audio = (this.audio = new Audio())
    audio.addEventListener('timeupdate', () => {
      if (!this.key) return
      this.at = audio.currentTime
      if (this.playing && this.length && this.at >= HEARD * this.length) this.remember()
    })
    const measured = () => {
      if (this.key && Number.isFinite(audio.duration) && audio.duration > 0) this.length = audio.duration
    }
    audio.addEventListener('loadedmetadata', measured)
    audio.addEventListener('durationchange', measured)
    // Also by the keys of the keyboard or of a headset.
    audio.addEventListener('pause', () => {
      if (audio.paused) this.playing = false
    })
    audio.addEventListener('play', () => {
      if (!audio.paused && this.key) this.playing = true
    })
    audio.addEventListener('ended', () => {
      if (!this.key) return
      this.remember()
      this.playing = false
      this.at = 0
      audio.currentTime = 0
      this.track?.ended?.()
    })
    audio.addEventListener('error', () => {
      if (!this.key) return
      this.stop()
      notices.show({ text: BROKEN, tone: 'bad', buttons: [] })
    })
    return audio
  }

  private remember(): void {
    if (this.track?.clip) heard.add(this.track.clip)
  }
}

export let player = new Player()

export function reset(): void {
  player.stop()
  player = new Player()
}

// The address of a clip of the project; null for a file elsewhere on this PC.
export function clipUrl(path: string): string | null {
  const normal = path.replaceAll('\\', '/')
  if (/^(\/|[A-Za-z]:)/.test(normal)) return null
  return '/' + normal.split('/').map(encodeURIComponent).join('/')
}
