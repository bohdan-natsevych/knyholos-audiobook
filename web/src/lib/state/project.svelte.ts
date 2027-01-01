// The working project and its book.
import { ApiError, get } from '../api/client'
import type { Book, ProjectStatus } from '../api/types'
import { schedule, work } from './schedule'

class Project {
  status = $state.raw<ProjectStatus | null>(null)
  book = $state.raw<Book | null>(null)

  async refresh(): Promise<void> {
    this.status = await get<ProjectStatus>('/api/project/status')
    let book: Book | null = null
    try {
      book = await get<Book>('/api/book')
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 404) throw error
    }
    // The same book stays the same object, so that its view is not drawn again.
    if (book?.source_id !== this.book?.source_id || book?.name !== this.book?.name) this.book = book
  }
}

export let project = new Project()

export function reset(): void {
  project = new Project()
}

schedule.add({ name: 'project', wait: () => (work.kinds.length ? 10000 : 60000), run: () => project.refresh() })
