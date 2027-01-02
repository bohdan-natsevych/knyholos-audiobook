// What stands in the field of a setting: the saved value, or what was typed until the app has taken it.
import { ApiError } from '../api/client'
import { models } from '../state/models.svelte'
import { notices } from '../state/notices.svelte'
import { settings } from '../state/settings.svelte'
import type { Option, Setting } from './list'
import { optionsOf, partOf, problemOf, questionOf, readAs, savedOf, shownOf } from './values'

const SAVED_FOR = 2000 // ms

export class SettingDraft {
  private typed = $state<string | null>(null)
  private refusal = $state<string | null>(null)
  private sending: string | null = null // on the way to the app
  private timer: ReturnType<typeof setTimeout> | undefined
  justSaved = $state(false)

  constructor(private setting: () => Setting) {}

  private get saved(): unknown {
    return settings.config ? savedOf(settings.config, this.setting().key) : undefined
  }
  get text(): string {
    return this.typed ?? shownOf(this.saved)
  }
  get options(): Option[] {
    return optionsOf(this.setting().control, this.saved, settings.capabilities, !!models.reply?.can_open)
  }
  // Why the app does not take what was typed, or cannot use what config.json has.
  get reason(): string | null {
    return this.refusal ?? this.problem
  }
  private get problem(): string | null {
    return settings.problems.map(problemOf).find(problem => problem.key === this.setting().key)?.reason ?? null
  }

  type(text: string): void {
    this.typed = text
  }

  // Save what was typed, if anything was.
  async save(): Promise<void> {
    const { typed, saved } = this
    if (typed === null || typed === this.sending) return
    const setting = this.setting()
    const read = readAs(setting, typed, saved, this.options)
    if ('reason' in read) {
      this.refusal = read.reason
      return
    }
    // The same value again corrects an invalid config.json.
    if (!this.problem && JSON.stringify(read.value) === JSON.stringify(saved)) return this.forget()
    this.sending = typed
    try {
      const question = { title: questionOf(setting, typed, this.options), yes: 'Change' }
      const done = await settings.put(partOf(setting.key, read.value), question)
      if (this.typed === typed) this.forget()
      if (done) this.tell()
    } catch (error) {
      if (this.typed !== typed) return
      const problems = error instanceof ApiError && error.status === 422 ? ((error.body.problems ?? []) as string[]) : null
      if (!problems) return void notices.failed(error)
      const own = problems.map(problemOf).find(problem => problem.key === setting.key)
      this.refusal = own ? own.reason.replace(/ \(value: .*\)$/s, '') : problems.join('; ') // the field shows the value
    } finally {
      this.sending = null
    }
  }

  // Show the saved value again.
  private forget(): void {
    this.typed = this.refusal = null
  }

  private tell(): void {
    clearTimeout(this.timer)
    this.justSaved = true
    this.timer = setTimeout(() => (this.justSaved = false), SAVED_FOR)
  }
}
