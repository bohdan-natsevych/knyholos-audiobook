// The jobs of the app: which are active, how the last one ended, and starting and stopping them.
import { SvelteSet } from 'svelte/reactivity'
import { ApiError, get, send } from '../api/client'
import type { Job, JobsReply, Kind, StartReply } from '../api/types'
import { notices, type Notice } from './notices.svelte'
import { changed, schedule, work } from './schedule'

// The kinds that the page shows, the first in front.
const SHOWN: Kind[] = [
  'script', 'review', 'persona', 'voices', 'render', 'merge', 'm4b_export', 'audacity_export', 'check_clips', 'line',
]
const DISMISSED = 'knyholos.dismissed' // in localStorage: the ended job whose card was closed

interface StartOptions {
  // The body to send once more after a refusal, null for none.
  renewed?(error: ApiError): Promise<object | null>
  // What to say of a refusal in place of its own text.
  tell?(error: ApiError): Omit<Notice, 'id'> | null
  // Called when the job has started, also by a later "Try again".
  started?(reply: StartReply): void
}

class Jobs {
  active = $state.raw<Job[]>([])
  stopping = new SvelteSet<string>()
  private ends = $state.raw<Partial<Record<Kind, Job>> | null>(null)
  private dismissed = $state(localStorage.getItem(DISMISSED))
  told = $state<string | null>(null) // what the page says itself, in the place of the work that ended
  private starting = false
  private refusal = 0 // the notice of the last start, when it was refused
  private asked = $state.raw<{ job: string; again(): void } | null>(null) // the last start of this page
  private listeners = new Set<(job: Job) => void>()

  shown: Job | null = $derived.by(() => {
    for (const kind of SHOWN) {
      const job = this.active.find(j => j.kind === kind)
      if (job) return job
    }
    return null
  })

  // How the last work ended, until its card is closed.
  ended: Job | null = $derived.by(() => {
    if (this.shown || this.told) return null
    let last: Job | null = null
    for (const job of Object.values(this.ends ?? {})) {
      if (job.kind === 'clip_check' || job.kind === 'lora_training') continue
      if (job.kind === 'line' && job.state === 'succeeded') continue
      if (job.kind === 'voices' && job.state === 'succeeded' && job.outputs.audio_url) continue // a sample for a saved voice
      if (!last || (job.finished_at ?? 0) > (last.finished_at ?? 0)) last = job
    }
    return last && last.id !== this.dismissed ? last : null
  })

  // Starts the work again that ended last; null when this page did not start it.
  again: (() => void) | null = $derived(this.ended && this.ended.id === this.asked?.job ? this.asked.again : null)

  async refresh(): Promise<void> {
    const reply = await get<JobsReply>('/api/jobs')
    const before = this.active.map(job => job.id)
    const now = new Set(reply.active.map(job => job.id))
    // Short work can begin and end between two looks. What ended before the first look is no news.
    const known = new Set([...before, ...Object.values(this.ends ?? reply.ended).map(job => job.id)])
    const short = Object.values(reply.ended).map(job => job.id).filter(id => !known.has(id))
    this.active = reply.active
    this.ends = reply.ended
    if (reply.active.length) this.told = null
    work.kinds = reply.active.map(job => job.kind)
    const over = [...before.filter(id => !now.has(id)), ...short]
    for (const id of this.stopping) if (!now.has(id)) this.stopping.delete(id)
    if (over.length || reply.active.some(job => !before.includes(job.id))) {
      changed()
      schedule.now('models', 'log')
    }
    for (const id of over) {
      // Another job of its kind can have ended since, and stands in `ended` instead.
      const job = Object.values(reply.ended).find(j => j.id === id) ?? (await get<Job>(`/api/jobs/${id}`).catch(() => null))
      if (job) for (const call of this.listeners) call(job)
    }
  }

  // Say how something of the page ended, until it is closed or work starts.
  tell(text: string): void {
    this.dismiss()
    this.told = text
  }

  dismiss(): void {
    if (this.told) {
      this.told = null
      return
    }
    const job = this.ended
    if (!job) return
    localStorage.setItem(DISMISSED, job.id)
    this.dismissed = job.id
  }

  // Null when no job was started; a notice says why. Null too while an earlier call is under way. `body` can be what
  // makes it at each start, also at a later "Try again"; null from it: there is nothing to do.
  async start(
    path: string,
    body?: object | (() => Promise<object | null>),
    options: StartOptions = {},
  ): Promise<StartReply | null> {
    if (this.starting) return null
    const { renewed, tell, started } = options
    const again = () => void this.start(path, body, options)
    this.starting = true
    notices.close(this.refusal)
    try {
      const first = typeof body === 'function' ? await body() : body
      if (first === null) return null
      const reply = await send<StartReply>('POST', path, first).catch(async error => {
        const next = error instanceof ApiError && renewed ? await renewed(error) : null
        if (!next) throw error
        return send<StartReply>('POST', path, next)
      })
      this.told = null
      this.dismiss()
      this.asked = { job: reply.job_id, again }
      await this.refresh().catch(() => {}) // the poll asks again
      started?.(reply)
      return reply
    } catch (error) {
      const text = error instanceof ApiError ? tell?.(error) : null
      if (error instanceof ApiError && error.status === 409 && error.body.job) {
        notices.show({ text: error.message, tone: 'plain', buttons: [], seconds: 8 })
        await this.refresh().catch(() => {})
      } else this.refusal = text ? notices.show(text) : notices.failed(error, again)
      return null
    } finally {
      this.starting = false
    }
  }

  async stop(job: Job): Promise<void> {
    this.stopping.add(job.id)
    try {
      await send('POST', `/api/jobs/${job.id}/cancel`)
    } catch (error) {
      this.stopping.delete(job.id)
      notices.failed(error)
    }
    await this.refresh().catch(() => {})
  }

  // `call` for each job that ends from now on; returns what takes it back.
  whenEnded(call: (job: Job) => void): () => void {
    this.listeners.add(call)
    return () => this.listeners.delete(call)
  }
}

export let jobs = new Jobs()

export function reset(): void {
  jobs = new Jobs()
  work.kinds = []
}

schedule.add({ name: 'jobs', wait: () => (work.kinds.length ? 1000 : 3000), run: () => jobs.refresh() })
