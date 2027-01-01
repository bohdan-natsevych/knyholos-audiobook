// The models, and what each action would open and close.
import { get, send } from '../api/client'
import type { Action, ModelId, ModelsReply, Plan } from '../api/types'
import { notices } from './notices.svelte'
import { schedule } from './schedule'

class Models {
  reply = $state.raw<ModelsReply | null>(null)

  async refresh(): Promise<void> {
    this.reply = await get<ModelsReply>('/api/models')
  }

  planOf(action: Action): Plan | null {
    return this.reply?.plans[action] ?? null
  }

  async close(id: ModelId): Promise<void> {
    try {
      await send('POST', `/api/models/${id}/close`)
    } catch (error) {
      notices.failed(error)
    }
    await this.refresh().catch(() => {}) // the poll asks again
  }

  get changing(): boolean {
    return !!this.reply?.models.some(row => row.state === 'opening' || row.state === 'closing')
  }
}

export let models = new Models()

export function reset(): void {
  models = new Models()
}

schedule.add({ name: 'models', wait: () => (models.changing ? 1000 : 5000), run: () => models.refresh() })
