// The script while it is made.
import { get } from '../api/client'
import type { LiveRow, LiveScript } from '../api/types'
import { schedule, working } from './schedule'

class Live {
  reply = $state.raw<LiveScript | null>(null)
  rows = $state.raw<LiveRow[]>([])
  private run = ''

  async refresh(): Promise<void> {
    for (;;) {
      const reply = await get<LiveScript>(`/api/script/live?run=${this.run}&since=${this.rows.length}`)
      const { run, since, total, rows } = reply.lines
      this.reply = reply
      this.run = run
      if (since === 0) {
        if (rows.length || this.rows.length) this.rows = rows
      } else if (rows.length) this.rows = [...this.rows.slice(0, since), ...rows]
      if (this.rows.length >= total || !rows.length) return
    }
  }
}

export let live = new Live()

export function reset(): void {
  live = new Live()
}

schedule.add({ name: 'live', wait: () => (working('script') ? 1500 : 60000), run: () => live.refresh() })
