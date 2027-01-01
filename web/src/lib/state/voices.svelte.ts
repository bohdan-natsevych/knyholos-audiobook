// The voices of the speakers.
import { getWithHeaders } from '../api/client'
import type { VoiceRow } from '../api/types'
import { project } from './project.svelte'
import { schedule, working } from './schedule'

class Voices {
  revision = $state.raw<string | null>(null)
  private listed = $state.raw<VoiceRow[]>([])

  // Nothing while the script is of another book.
  rows: VoiceRow[] = $derived(project.status?.stages?.other_book ? [] : this.listed)

  async refresh(): Promise<void> {
    const reply = await getWithHeaders<VoiceRow[]>('/api/voices')
    this.listed = reply.body ?? []
    this.revision = reply.headers.get('x-voices-revision')
  }

  // Whether lines of this speaker can be recorded: its voice, or the one that its alias leads to, has a route and no problem.
  works(label: string): boolean {
    let row = this.rows.find(voice => voice.name === label)
    const seen = new Set<string>()
    while (row?.config.alias_of && !seen.has(row.name)) {
      seen.add(row.name)
      const target = row.config.alias_of
      const next = this.rows.find(voice => voice.name === target)
      if (!next) break // a speaker without lines has no row: the alias has its route
      row = next
    }
    return !!row?.route && !row.problems.length
  }
}

export let voices = new Voices()

export function reset(): void {
  voices = new Voices()
}

schedule.add({
  name: 'voices',
  wait: () => (working('persona', 'voices') ? 2000 : 60000),
  run: () => voices.refresh(),
})
