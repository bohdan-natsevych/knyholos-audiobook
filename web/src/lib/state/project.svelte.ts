// The working project and its book.
import { ApiError, get, send } from '../api/client'
import type { Book, OpenReply, ProjectStatus } from '../api/types'
import { count } from '../logic/numbers'
import { jobs } from './jobs.svelte'
import { notices, type Button } from './notices.svelte'
import { route } from './route.svelte'
import { changed, schedule, work } from './schedule'

const named = (files: string[]) => files.slice(0, 5).join(', ') + (files.length > 5 ? ` and ${files.length - 5} more` : '')

// What an open did not restore or replace.
function openNotes({ config_damaged, skipped_outputs: skipped, left_files: left, changed_clips: clips }: OpenReply) {
  const notes: { text: string; buttons: Button[] }[] = []
  const note = (text: string, ...buttons: Button[]) => notes.push({ text, buttons })
  if (config_damaged) note("The settings were not restored: the version's copy of config.json is damaged.")
  if (skipped.length) {
    const files = count(skipped.length, 'file was damaged and is', 'files were damaged and are')
    note(`${files} not in the opened version: ${named(skipped)}.`)
  }
  if (left.length) note(`In use, so not deleted: ${named(left)}. Close what uses them.`)
  if (clips) {
    const recordings = count(clips, 'recording was', 'recordings were')
    note(`${recordings} changed outside Knyholos. ${clips === 1 ? 'It is' : 'They are'} recorded again with the rest.`, {
      text: clips === 1 ? 'Show it' : 'Show them',
      press: () => route.go('recording', 'waiting'),
    })
  }
  return notes
}

class Project {
  status = $state.raw<ProjectStatus | null>(null)
  book = $state.raw<Book | null>(null)

  async refresh(): Promise<void> {
    const status = await get<ProjectStatus>('/api/project/status')
    let book: Book | null = null
    try {
      book = await get<Book>('/api/book')
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 404) throw error
    }
    // Both at once: the screens would else show the new state with the old book for a moment.
    this.status = status
    // The same book stays the same object, so that its view is not drawn again.
    if (book?.source_id !== this.book?.source_id || book?.name !== this.book?.name) this.book = book
  }

  // Make a saved version the working project. False when it was not opened; a notice says why.
  async open(name: string): Promise<boolean> {
    let reply: OpenReply
    try {
      reply = await send<OpenReply>('POST', `/api/projects/${encodeURIComponent(name)}/open`)
    } catch (error) {
      notices.failed(error)
      return false
    }
    jobs.dismiss() // it was about the lines that are replaced
    for (const note of openNotes(reply)) notices.show({ ...note, tone: 'plain' })
    changed()
    await this.refresh().catch(() => {}) // the poll asks again
    return true
  }
}

export let project = new Project()

export function reset(): void {
  project = new Project()
}

schedule.add({ name: 'project', wait: () => (work.kinds.length ? 10000 : 60000), run: () => project.refresh() })
