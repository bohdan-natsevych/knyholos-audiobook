// The saved versions of the project. Asked for while the Book screen is open.
import { get } from '../api/client'
import type { Revision } from '../api/types'
import { route } from './route.svelte'
import { schedule } from './schedule'

class Revisions {
  list = $state.raw<Revision[]>([])

  async refresh(): Promise<void> {
    if (route.screen === 'book') this.list = await get<Revision[]>('/api/projects')
  }
}

export let revisions = new Revisions()

export function reset(): void {
  revisions = new Revisions()
}

schedule.add({ name: 'revisions', wait: () => 30000, run: () => revisions.refresh() })
