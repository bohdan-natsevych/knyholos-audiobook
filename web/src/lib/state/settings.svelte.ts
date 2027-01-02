// The settings of the app.
import { ApiError, get, send } from '../api/client'
import type { Capabilities, Config, ConfigRefused, Impact, Language } from '../api/types'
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
  prompts = $state.raw<Record<string, string>>({}) // those that Knyholos comes with, for the language of the settings
  private queue: Promise<unknown> = Promise.resolve()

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

  async loadPrompts(language: Language): Promise<void> {
    this.prompts = await get<Record<string, string>>(`/api/default_prompts?language=${language}`)
  }

  // False when nothing was saved; a notice says why.
  async save(partial: object, question: { title: string; yes: string }): Promise<boolean> {
    try {
      return await this.put(partial, question)
    } catch (error) {
      notices.failed(error)
      return false
    }
  }

  // One after the other. False when the user said no; rejects with the error when the app did.
  // `question`: asked when recorded lines or voices are lost.
  put(partial: object, question: { title: string; yes: string }): Promise<boolean> {
    const next = this.queue.then(() => this.write(partial, question))
    this.queue = next.catch(() => {})
    return next
  }

  private async write(partial: object, question: { title: string; yes: string }): Promise<boolean> {
    const impact = await send<Impact>('POST', '/api/config/impact', partial)
    const losses = []
    if (impact.stale_lines)
      losses.push(`${count(impact.stale_lines, 'recorded line is', 'recorded lines are')} recorded again with it.`)
    const names = impact.loses_route.map(displayName)
    if (names.length) losses.push(`${listed(names)} then ${names.length === 1 ? 'has' : 'have'} no voice.`)
    if (losses.length && !(await questions.ask({ ...question, text: losses.join(' ') }))) return false
    await send('POST', '/api/config', partial)
    changed()
    schedule.now('models')
    await this.refresh().catch(() => {}) // saved: the poll asks again
    return true
  }
}

export let settings = new Settings()

export function reset(): void {
  settings = new Settings()
}

schedule.add({ name: 'settings', wait: () => (work.kinds.length ? 10000 : 60000), run: () => settings.refresh() })
