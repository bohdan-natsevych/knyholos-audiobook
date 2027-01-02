// The checks of the finished script, their answers, and what the last check of the speakers changed.
import { ApiError, get, send } from '../api/client'
import type { ProjectStatus, ReviewChanges, SpeakerChecks, SpeakerFlag, TextCheck } from '../api/types'
import { checksOf, type Answer, type Check } from '../logic/scriptChecks'
import { jobs } from './jobs.svelte'
import { lines } from './lines.svelte'
import { notices } from './notices.svelte'
import { project } from './project.svelte'
import { route } from './route.svelte'
import { changed, schedule } from './schedule'
import { settings } from './settings.svelte'

// A check that cannot be made (no lines, no book) gives nothing.
async function asked<T>(path: string): Promise<T | null> {
  try {
    return await get<T>(path)
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 409)) return null
    throw error
  }
}

class ScriptChecks {
  text = $state.raw<TextCheck | null>(null)
  changed = $state.raw<Record<string, string>>({}) // uid: the speaker before the last check of the speakers
  private flags = $state.raw<SpeakerFlag[]>([])
  private seen: string | null = null // the version of the lines that was checked
  private refused: ProjectStatus | null = null // the project for which there was no comparison with the book
  private asking = false

  list: Check[] = $derived(checksOf(lines.all, this.text, this.flags))
  private byUid = $derived.by(() => {
    const byUid = new Map<string, Check[]>()
    for (const check of this.list) byUid.set(check.uid, [...(byUid.get(check.uid) ?? []), check])
    return byUid
  })

  of(uid: string): Check[] {
    return this.byUid.get(uid) ?? []
  }

  async refresh(): Promise<void> {
    if (this.asking) return
    this.asking = true
    const [version, status] = [lines.version, project.status]
    try {
      const [text, speakers, review] = await Promise.all([
        asked<TextCheck>('/api/text_check'),
        asked<SpeakerChecks>('/api/speaker_checks'),
        asked<ReviewChanges>('/api/script/review_changes'),
      ])
      this.text = text
      this.flags = speakers?.flags ?? []
      this.changed = review?.speakers ?? {}
      this.seen = version
      this.refused = text ? null : status
    } finally {
      this.asking = false
    }
  }

  // Asked again only for other lines, or when the project may have a comparison now: it takes a while for a long book.
  async poll(): Promise<void> {
    const status = project.status
    const scripted = !!status?.lines && !status.stages?.other_book && !status.interrupted_open
    if (!['script', 'recording', 'audiobook'].includes(route.screen) || !scripted || lines.version === null) return
    if (lines.version === this.seen && (!this.refused || this.refused === status)) return
    await this.refresh()
  }

  async askAgain(): Promise<void> {
    await jobs.start('/api/generate_script', { source_id: settings.config?.source_id, only_failed: true })
  }

  async answer(check: Check, answer: Answer): Promise<void> {
    if (answer.does === 'edit') return lines.open(check.uid)
    if (answer.does === 'speaker') return void (await lines.save(check.uid, { speaker: answer.speaker }))
    if (answer.does === 'ask_again') return this.askAgain()
    try {
      if (answer.does === 'speaker_ok') await send('POST', `/api/chunks/${check.uid}/speaker_ok`, { ok: true })
      else if (check.kind !== 'difference') return
      else if (answer.does === 'leave')
        this.text = await send<TextCheck>('POST', '/api/text_check/approve', {
          ids: [check.difference.id],
          note: 'Checked on the page',
        })
      else {
        const body = { id: check.difference.id }
        const reply = await lines.changing(() => send<{ text_check: TextCheck }>('POST', '/api/text_check/put_back', body))
        this.text = reply.text_check
      }
    } catch (error) {
      notices.failed(error)
    }
    await lines.refresh().catch(() => {}) // the poll asks again
    changed()
  }
}

export let scriptChecks = new ScriptChecks()

export function reset(): void {
  scriptChecks = new ScriptChecks()
}

schedule.add({ name: 'scriptChecks', wait: () => 2000, run: () => scriptChecks.poll() })
