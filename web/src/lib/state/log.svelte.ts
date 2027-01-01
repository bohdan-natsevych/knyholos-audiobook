// The activity log of the app.
import { get } from '../api/client'
import type { ActivityReply, LogEntry } from '../api/types'
import { schedule, work } from './schedule'

const KEEP = 5000

class Log {
  entries = $state.raw<LogEntry[]>([])
  open = $state(false)
  tab = $state<'all' | 'Models' | 'Work'>('all')
  private last = 0

  async refresh(): Promise<void> {
    const reply = await get<ActivityReply>(`/api/activity?since=${this.last}`)
    const restarted = reply.last < this.last
    if (reply.entries.length || restarted)
      this.entries = [...(restarted ? [] : this.entries), ...reply.entries].slice(-KEEP)
    this.last = reply.last
  }
}

export let log = new Log()

export function reset(): void {
  log = new Log()
}

schedule.add({ name: 'log', wait: () => (work.kinds.length || log.open ? 1000 : 5000), run: () => log.refresh() })
