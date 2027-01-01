// How the labels of the speakers are shown.

const capital = (word: string) => word.charAt(0).toUpperCase() + word.slice(1)

export function displayName(label: string): string {
  if (label !== label.toUpperCase()) return label
  return label
    .toLowerCase()
    .split(' ')
    .map(word => {
      const last = word.split('-').length - 1
      return word
        .split('-')
        .map((part, i) => (i === 0 || i === last ? capital(part) : part))
        .join('-')
    })
    .join(' ')
}

// The label that the user means with `typed`.
export function labelFor(typed: string, labels: string[]): string {
  const text = typed.trim()
  const lower = text.toLowerCase()
  const known = labels.find(l => l.toLowerCase() === lower || displayName(l).toLowerCase() === lower)
  if (known) return known
  return labels.length && labels.every(l => l === l.toUpperCase()) ? text.toUpperCase() : text
}

const INKS = ['var(--blue)', '#8A4B00', '#7A2E8C']

// `labels`: in the order of their first line.
export function inkOf(label: string, labels: string[]): string {
  if (label === 'NARRATOR') return 'var(--sub)'
  return INKS[labels.filter(l => l !== 'NARRATOR').indexOf(label)] ?? 'var(--ink)'
}
