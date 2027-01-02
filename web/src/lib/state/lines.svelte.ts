// The lines of the book, their edits and the drafts of open editors.
import { SvelteMap } from 'svelte/reactivity'
import { ApiError, getWithHeaders, send } from '../api/client'
import type { Line, LinesChange } from '../api/types'
import { notices } from './notices.svelte'
import { project } from './project.svelte'
import { changed, schedule, working } from './schedule'

export interface Draft {
  text: string
  instruct: string
  pause: string
  base: Line // the line that the draft was made from
}
export interface LineChange {
  text?: string
  instruct?: string
  speaker?: string
  pause_after?: number | null
}
interface Deleted {
  deleted: Line
  after_uid: string | null
  before_uid: string | null
}

const CHANGED_ELSEWHERE = 'This line was changed in another window. The list shows the new lines now.'

const same = (a: Line, b: Line) => a === b || JSON.stringify(a) === JSON.stringify(b)

export const pauseText = (line: Line): string => line.pause_after?.toString() ?? ''

// The fields that the user did not type in are those of the changed line.
const rebased = (draft: Draft, line: Line): Draft => ({
  text: draft.text === draft.base.text ? line.text : draft.text,
  instruct: draft.instruct === draft.base.instruct ? line.instruct : draft.instruct,
  pause: draft.pause === pauseText(draft.base) ? pauseText(line) : draft.pause,
  base: line,
})

class Lines {
  version: string | null = null
  drafts = new SvelteMap<string, Draft>()
  wanted = $state<string | null>(null) // the line that Recording opens next
  toType: string | null = null // the line whose editor takes the focus when it appears
  private shown = $state.raw<Line[]>([])
  private listed: Line[] = [] // the list that `version` names, without the edits made since
  private etag: string | null = null
  private changes = 0 // requests of this page that change lines and have not ended
  private saves = 0 // edits of this page: a list that was asked for before one is old
  private queue: Promise<unknown> = Promise.resolve()

  // Nothing while the script is of another book.
  all: Line[] = $derived(project.status?.stages?.other_book ? [] : this.shown)
  private rows = $derived(new Map(this.all.map((line, index) => [line.uid, index])))
  private counts = $derived.by(() => {
    const counts = new Map<string, number>()
    for (const line of this.all) if (line.speaker) counts.set(line.speaker, (counts.get(line.speaker) ?? 0) + 1)
    return counts
  })
  labels: string[] = $derived([...this.counts.keys()])
  speakers = $derived([...this.counts].map(([label, lines]) => ({ label, lines })).sort((a, b) => b.lines - a.lines))

  // Open the editor of a line; an open one keeps what was typed.
  open(uid: string): void {
    const line = this.get(uid)
    if (line && !this.drafts.has(uid))
      this.drafts.set(uid, { text: line.text, instruct: line.instruct, pause: pauseText(line), base: line })
  }

  // Open it at a press of the user, who types next.
  edit(uid: string): void {
    if (!this.drafts.has(uid)) this.toType = uid
    this.open(uid)
  }

  numberOf(uid: string): number {
    return (this.rows.get(uid) ?? -1) + 1
  }

  get(uid: string): Line | undefined {
    const index = this.rows.get(uid)
    return index === undefined ? undefined : this.all[index]
  }

  // One after the other: a change of the list is relative to the list that was asked about.
  refresh(): Promise<void> {
    const next = this.queue.then(() => this.load())
    this.queue = next.catch(() => {})
    return next
  }

  private async load(): Promise<void> {
    for (;;) {
      const saves = this.saves
      const reply = await getWithHeaders<Line[] | LinesChange>(
        this.version ? `/api/chunks?since=${this.version}` : '/api/chunks',
        this.etag ? { 'If-None-Match': this.etag } : {},
      )
      if (saves !== this.saves) continue
      if (!reply.body) return
      this.take(reply.body)
      // The app divides a new script into lines when it is asked for them, and only then knows what is left to record.
      if (Array.isArray(reply.body) || reply.body.order) schedule.now('project')
      this.version = reply.headers.get('x-chunks-version')
      this.etag = reply.headers.get('etag')
      return
    }
  }

  private take(body: Line[] | LinesChange): void {
    if (Array.isArray(body)) this.listed = body
    else {
      const had = new Map(this.listed.map(line => [line.uid, line]))
      for (const line of body.rows) had.set(line.uid, line)
      this.listed = (body.order ?? this.listed.map(line => line.uid)).map(uid => had.get(uid)!)
    }
    // A line that is equal keeps its object, so that only changed rows are drawn again.
    const before = new Map(this.shown.map(line => [line.uid, line]))
    this.shown = this.listed.map(line => {
      const was = before.get(line.uid)
      return was && same(was, line) ? was : line
    })
    this.checkDrafts(before.size > 0 && !this.listed.some(line => before.has(line.uid)))
  }

  // `replaced`: a new script, with no line of the one before.
  private checkDrafts(replaced: boolean): void {
    if (!this.drafts.size) return
    const now = new Map(this.shown.map(line => [line.uid, line]))
    let told = false
    for (const [uid, draft] of this.drafts) {
      const line = now.get(uid)
      if (!line) this.drafts.delete(uid)
      else if (line.text !== draft.base.text || line.instruct !== draft.base.instruct || line.speaker !== draft.base.speaker)
        this.drafts.set(uid, rebased(draft, line))
      else continue
      told = true
    }
    if (told && !this.changes && !replaced) this.tellChanged()
  }

  private tellChanged(): void {
    notices.show({ text: CHANGED_ELSEWHERE, tone: 'plain', buttons: [], seconds: 8 })
  }

  private async failed(error: unknown, uid?: string): Promise<void> {
    if (!(error instanceof ApiError && error.body.line_gone)) return void notices.failed(error)
    if (uid) this.drafts.delete(uid)
    this.tellChanged()
    await this.refresh().catch(() => {}) // the poll asks again
  }

  // A request that changes lines, with the new list: open editors take it over without a notice.
  async changing<T>(request: () => Promise<T>): Promise<T> {
    this.changes++
    try {
      const reply = await request()
      this.saves++
      await this.refresh().catch(() => {}) // the poll asks again
      return reply
    } finally {
      this.changes--
    }
  }

  // After an edit: the new list, and what else it changes.
  private async edited(): Promise<void> {
    this.saves++
    await this.refresh().catch(() => {})
    changed()
  }

  async save(uid: string, change: LineChange): Promise<boolean> {
    let line: Line
    try {
      line = await send<Line>('POST', `/api/chunks/${uid}`, change)
    } catch (error) {
      await this.failed(error, uid)
      return false
    }
    this.saves++
    this.shown = this.shown.map(old => (old.uid === uid ? { ...old, ...line } : old))
    const draft = this.drafts.get(uid)
    if (draft) this.drafts.set(uid, { ...draft, base: { ...draft.base, ...line } })
    changed()
    return true
  }

  // The uid of the new line, null when none was inserted.
  async insertAfter(uid: string): Promise<string | null> {
    try {
      await send('POST', `/api/chunks/${uid}/insert`)
    } catch (error) {
      await this.failed(error, uid)
      return null
    }
    await this.edited()
    return this.all[this.numberOf(uid)]?.uid ?? null
  }

  async remove(uid: string): Promise<boolean> {
    const number = this.numberOf(uid)
    let reply: Deleted
    try {
      reply = await send<Deleted>('DELETE', `/api/chunks/${uid}`)
    } catch (error) {
      await this.failed(error, uid)
      return false
    }
    this.drafts.delete(uid)
    await this.edited()
    const id: number = notices.show({
      text: `Line ${number} is deleted.`,
      tone: 'plain',
      seconds: 20,
      buttons: [{ text: 'Undo', press: () => void this.restore(id, reply) }],
    })
    return true
  }

  private async restore(notice: number, { deleted, after_uid, before_uid }: Deleted): Promise<void> {
    notices.close(notice)
    try {
      await send('POST', '/api/chunks/restore', { chunk: deleted, after_uid, before_uid })
    } catch (error) {
      return this.failed(error)
    }
    await this.edited()
  }
}

export let lines = new Lines()

export function reset(): void {
  lines = new Lines()
}

schedule.add({
  name: 'lines',
  wait: () => (working('render', 'line', 'check_clips', 'clip_check') ? 2000 : 10000),
  // A script run replaces the lines: they are asked for when it has ended.
  run: () => (working('script', 'review') ? Promise.resolve() : lines.refresh()),
})
