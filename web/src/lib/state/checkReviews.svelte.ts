// The words of the checks of the lines that are shown: asked once for each take and verdict.
import { SvelteMap } from 'svelte/reactivity'
import { get } from '../api/client'
import type { Line } from '../api/types'
import type { CheckReview } from '../logic/checkTexts'
import { checkOf } from '../logic/lineState'

type Reply = Omit<CheckReview, 'take'> & { clip_version: string }

class CheckReviews {
  private known = new SvelteMap<string, CheckReview | null>()
  private asked = new Set<string>()

  // Null until the reply is here, and for a line without one.
  of(line: Line): CheckReview | null {
    const check = checkOf(line)
    if (!check) return null
    const key = `${line.uid}:${check.take}:${check.state}:${check.reason}`
    if (!this.asked.has(key)) {
      this.asked.add(key)
      void this.load(line.uid, key)
    }
    return this.known.get(key) ?? null
  }

  // Asked again at the next look: what can be done with the line can have changed.
  forget(uid: string): void {
    for (const key of this.asked)
      if (key.startsWith(`${uid}:`)) {
        this.asked.delete(key)
        this.known.delete(key)
      }
  }

  private async load(uid: string, key: string): Promise<void> {
    try {
      const reply = await get<Reply>(`/api/chunks/${uid}/check_review`)
      this.known.set(key, { ...reply, take: reply.clip_version })
    } catch {
      this.known.set(key, null)
    }
  }
}

export let checkReviews = new CheckReviews()

export function reset(): void {
  checkReviews = new CheckReviews()
}
