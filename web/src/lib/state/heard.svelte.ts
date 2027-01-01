// Which clips were heard, as this browser remembers them.

const KEY = 'knyholos.heard'
const KEEP = 2000

function stored(): string[] {
  try {
    const list: unknown = JSON.parse(localStorage.getItem(KEY) ?? '[]')
    return Array.isArray(list) ? list.filter(clip => typeof clip === 'string') : []
  } catch {
    return []
  }
}

class Heard {
  private clips = $state.raw(new Set(stored()))

  has(clip: string): boolean {
    return this.clips.has(clip)
  }

  add(clip: string): void {
    if (this.clips.has(clip)) return
    const list = [...this.clips, clip].slice(-KEEP)
    this.clips = new Set(list)
    try {
      localStorage.setItem(KEY, JSON.stringify(list))
    } catch {
      // remembered until the page is closed
    }
  }
}

export let heard = new Heard()

export function reset(): void {
  heard = new Heard()
}
