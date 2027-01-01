// Who reads the book, for the next script. Kept in localStorage for each book.
import { project } from './project.svelte'
import { settings } from './settings.svelte'

export type Mode = 'multi' | 'single'
interface Choice {
  mode?: Mode
  name?: string
  how?: string
}

const stored = (book: string): Choice => {
  try {
    return JSON.parse(localStorage.getItem(`knyholos.reader.${book}`) ?? '{}') as Choice
  } catch {
    return {}
  }
}

class Reader {
  private choices = $state.raw<Record<string, Choice>>({})

  private get book(): string {
    return project.book?.source_id ?? settings.config?.source_id ?? ''
  }

  private get choice(): Choice {
    return this.choices[this.book] ?? stored(this.book)
  }

  private put(change: Choice): void {
    const next = { ...this.choice, ...change }
    this.choices = { ...this.choices, [this.book]: next }
    localStorage.setItem(`knyholos.reader.${this.book}`, JSON.stringify(next))
  }

  // Without a choice: as the script of the project was made.
  get mode(): Mode {
    return this.choice.mode ?? project.status?.narration?.mode ?? 'multi'
  }
  set mode(mode: Mode) {
    this.put({ mode })
  }

  get name(): string {
    const narration = project.status?.narration
    return this.choice.name ?? (narration?.mode === 'single' ? narration.narrator : 'Narrator')
  }
  set name(name: string) {
    this.put({ name })
  }

  get how(): string {
    return this.choice.how ?? 'Neutral narration.'
  }
  set how(how: string) {
    this.put({ how })
  }

  // The choice as /api/generate_script takes it, but for the book.
  get request() {
    return { only_failed: false, single_speaker: this.mode === 'single', speaker_name: this.name, instruct: this.how }
  }
}

export let reader = new Reader()

export function reset(): void {
  reader = new Reader()
}
