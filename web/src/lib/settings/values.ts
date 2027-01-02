// The values of the settings: read from the settings of the app, shown, asked about and refused.
import type { Capabilities, Config } from '../api/types'
import { ENGINES, SECTIONS, type Control, type Option, type Setting } from './list'

const ALL = new Map(
  SECTIONS.flatMap(section =>
    section.groups.flatMap(group => group.settings.map(setting => [setting.key, { setting, section: section.id }] as const)),
  ),
)

// The setting of a key and the section that has it, undefined for one that the page does not show.
export const settingOf = (key: string) => ALL.get(key)

export const savedOf = (config: Config, key: string): unknown =>
  key.split('.').reduce<unknown>((value, name) => (value as Record<string, unknown> | undefined)?.[name], config)

// The body that saves one setting.
export const partOf = (key: string, value: unknown): object =>
  key.split('.').reduceRight<unknown>((inner, name) => ({ [name]: inner }), value) as object

// How a field shows a value. A list stands with commas.
export const shownOf = (value: unknown): string =>
  Array.isArray(value) ? value.join(', ') : value === null || value === undefined ? '' : String(value)

// What is saved for the text of a field whose value was `saved` until now; `reason`: why it is none.
export function readAs({ control }: Setting, typed: string, saved: unknown, options: Option[]): { value: unknown } | { reason: string } {
  switch (control.type) {
    case 'number':
      if (typed.trim() && Number.isFinite(Number(typed))) return { value: Number(typed) }
      return !typed.trim() && control.empty === null ? { value: null } : { reason: 'Give a number.' }
    case 'choice':
      return { value: options.find(option => String(option.value) === typed)?.value ?? typed }
    case 'switch':
      return { value: typed === 'true' }
    case 'text':
    case 'folder':
      return { value: Array.isArray(saved) ? typed.split(',').map(word => word.trim()).filter(Boolean) : typed.trim() }
    default:
      return { value: typed }
  }
}

const nameOf = (value: unknown) => String(value).replace(/^cuda:(\d+)$/, 'NVIDIA card $1')

// The options of a choice here and now. What is saved stands among them in any case.
export function optionsOf(control: Control, saved: unknown, capabilities: Capabilities | null, canOpen: boolean): Option[] {
  if (control.type !== 'choice') return []
  let options: Option[]
  if (control.options === 'languages') options = (capabilities?.languages ?? []).map(name => ({ value: name, text: name }))
  else if (control.options === 'clone_engines')
    options = (capabilities?.clone_engines ?? []).map(name => ({ value: name, text: ENGINES[name] ?? name }))
  else options = control.options.filter(option => canOpen || option.value !== 'knyholos')
  if (saved === undefined || options.some(option => option.value === saved)) return options
  const listed = Array.isArray(control.options) && control.options.find(option => option.value === saved)
  return [...options, listed || { value: saved as string, text: nameOf(saved) }]
}

// The title of the question before recorded lines or voices are lost.
export function questionOf({ key, label, asked, control }: Setting, typed: string, options: Option[]): string {
  const name = asked ?? label
  // A key is shown nowhere, and a long text is no title.
  if (['password', 'long', 'prompt'].includes(control.type)) return `Change ${name}?`
  let value = typed
  if (control.type === 'switch') value = typed === 'true' ? 'On' : 'Off'
  if (control.type === 'choice') value = options.find(option => String(option.value) === typed)?.text ?? typed
  if (control.type === 'number' && !typed) value = control.placeholder ?? ''
  if (key === 'tts.clone_engine') value = value.split(',')[0]!
  return `Change ${name} to ${value}?`
}

// A problem of the app's settings, such as "tts.check_retry_passes: Input should be ... (value: 99)".
export function problemOf(problem: string): { key: string; reason: string } {
  const at = problem.indexOf(': ')
  return at < 0 ? { key: '', reason: problem } : { key: problem.slice(0, at), reason: problem.slice(at + 2) }
}

// The same with the words of the page, for the message above the screens.
export function problemText(problem: string): string {
  const { key, reason } = problemOf(problem)
  const known = settingOf(key)
  if (!known) return problem
  const value = / \(value: (.*)\)$/s.exec(reason)?.[1]
  return value === undefined ? `“${known.setting.label}”: ${reason}` : `“${known.setting.label}” is ${value}`
}
