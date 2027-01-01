// The question that the page asks in a dialog, one at a time.

export interface Field {
  name: string
  label: string
  kind: 'text' | 'number' | 'tick' | 'choice'
  value: string | number | boolean
  help?: string
  min?: number
  max?: number
  options?: { value: string; text: string }[] // of a choice
  required?: boolean // of a text
  placeholder?: string
}
export interface Question {
  title: string
  text: string
  yes: string | ((values: Answers) => string) // can follow what is chosen
  no?: string
  tell?: string // stands beside the buttons: which model is started
  fields?: Field[]
}

export type Answers = Record<string, unknown>

class Questions {
  current = $state.raw<Question | null>(null)
  private resolve: ((answers: Answers | null) => void) | null = null

  // The values of the fields; null when cancelled.
  ask(question: Question): Promise<Answers | null> {
    this.answer(null)
    this.current = question
    return new Promise(resolve => (this.resolve = resolve))
  }

  answer(answers: Answers | null): void {
    const resolve = this.resolve
    this.resolve = null
    this.current = null
    resolve?.(answers)
  }
}

export let questions = new Questions()

export function reset(): void {
  questions = new Questions()
}
