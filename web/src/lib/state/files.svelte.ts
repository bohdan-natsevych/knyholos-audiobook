// The exported files.
import { get } from '../api/client'
import type { ExportsReply } from '../api/types'
import { schedule, working } from './schedule'

class Files {
  reply = $state.raw<ExportsReply | null>(null)

  async refresh(): Promise<void> {
    this.reply = await get<ExportsReply>('/api/exports')
  }
}

export let files = new Files()

export function reset(): void {
  files = new Files()
}

schedule.add({
  name: 'files',
  wait: () => (working('merge', 'm4b_export', 'audacity_export') ? 5000 : 60000),
  run: () => files.refresh(),
})
