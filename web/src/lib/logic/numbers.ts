// Numbers, times and dates as the page writes them.

export const num = (n: number): string => n.toLocaleString('en-US')

export const count = (n: number, one: string, many = `${one}s`): string => `${num(n)} ${n === 1 ? one : many}`

export const gb = (n: number): string => n.toFixed(1)

const two = (n: number) => String(n).padStart(2, '0')

export const clock = (seconds: number): string => `${Math.floor(seconds / 60)}:${two(Math.floor(seconds % 60))}`

export function roughly(seconds: number): string {
  const minutes = seconds / 60
  if (minutes < 1) return 'less than a minute'
  const rounded = minutes < 10 ? Math.round(minutes) : Math.round(minutes / 10) * 10
  return rounded < 60 ? `about ${count(rounded, 'minute')}` : `about ${count(Math.round(minutes / 60), 'hour')}`
}

const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December',
]

export function when(iso: string): string {
  const date = new Date(iso)
  const year = date.getFullYear() === new Date().getFullYear() ? '' : ` ${date.getFullYear()}`
  return `${date.getDate()} ${MONTHS[date.getMonth()]}${year}, ${two(date.getHours())}:${two(date.getMinutes())}`
}
