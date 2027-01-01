// The settings of the app.
import { ApiError, get, send } from '../api/client'
import type { Capabilities, Config, ConfigRefused, Impact } from '../api/types'
import { displayName } from '../logic/names'
import { count } from '../logic/numbers'
import { notices } from './notices.svelte'
import { questions } from './questions.svelte'
import { changed, schedule, work } from './schedule'

const listed = (names: string[]) =>
  names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`

class Settings {
  config = $state.raw<Config | null>(null)
  problems = $state.raw<string[]>([]) // why config.json cannot be used as it is
  capabilities = $state.raw<Capabilities | null>(null)

  async refresh(): Promise<void> {
    try {
      this.config = await get<Config>('/api/config')
      this.problems = []
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 409 || !error.body.config) throw error
      const { config, current_file, source_id, uploaded_sha256, problems } = error.body as unknown as ConfigRefused
      this.config = { ...config, current_file, source_id, uploaded_sha256 }
      this.problems = problems
    }
    this.capabilities ??= await get<Capabilities>('/api/capabilities')
  }

  // False when nothing was saved. `question`: asked when recorded lines or voices are lost.
  async save(partial: object, question: { title: string; yes: string }): Promise<boolean> {
    try {
      const impact = await send<Impact>('POST', '/api/config/impact', partial)
      const losses = []
      if (impact.stale_lines)
        losses.push(`${count(impact.stale_lines, 'recorded line is', 'recorded lines are')} recorded again with it.`)
      const names = impact.loses_route.map(displayName)
      if (names.length) losses.push(`${listed(names)} then ${names.length === 1 ? 'has' : 'have'} no voice.`)
      if (losses.length && !(await questions.ask({ ...question, text: losses.join(' ') }))) return false
      await send('POST', '/api/config', partial)
    } catch (error) {
      notices.failed(error)
      return false
    }
    changed()
    await this.refresh().catch(() => {}) // saved: the poll asks again
    return true
  }
}

export let settings = new Settings()

export function reset(): void {
  settings = new Settings()
}

schedule.add({ name: 'settings', wait: () => (work.kinds.length ? 10000 : 60000), run: () => settings.refresh() })
