// The text of the book in pieces that can be drawn and found one by one.

export interface Piece {
  text: string
  from: number // counted in characters that are no whitespace, as the passage of a script run is
  to: number
  heading: boolean
}

const LIMIT = 1500
const SENTENCE_END = /[.!?…]["»”’)\]]*(?=\s|$)/g
const NUMBERED = /^(?:[IVXLC]+|\d+)\.?$/
const TITLE = /^(?:глава|часть|книга|пролог|эпилог|chapter|part|book|prologue|epilogue)(?=[\s.:]|$)/i

// A long line, cut behind the last sentence end before the limit.
function cut(line: string): string[] {
  const parts = []
  let rest = line
  while (rest.length > LIMIT) {
    let at = 0
    for (const match of rest.matchAll(SENTENCE_END)) {
      const end = match.index + match[0].length
      if (end > LIMIT) break
      at = end
    }
    if (!at) at = rest.lastIndexOf(' ', LIMIT)
    if (at <= 0) at = LIMIT
    parts.push(rest.slice(0, at).trim())
    rest = rest.slice(at).trim()
  }
  if (rest) parts.push(rest)
  return parts
}

// A short line that stands alone and is a number or begins like the title of a chapter.
const isHeading = (line: string, alone: boolean): boolean =>
  alone && line.length <= 60 && (NUMBERED.test(line) || TITLE.test(line))

export function pieces(text: string): Piece[] {
  const lines = text.split(/\r\n|\r|\n/).map(line => line.trim())
  const list: Piece[] = []
  let from = 0
  lines.forEach((line, n) => {
    if (!line) return
    const heading = isHeading(line, !lines[n - 1] && !lines[n + 1])
    for (const part of cut(line)) {
      const to = from + part.replace(/\s+/g, '').length
      list.push({ text: part, from, to, heading })
      from = to
    }
  })
  return list
}

// The pieces of which more than half lies in the passage, or else the one with its start.
export function placeOf(list: Piece[], passage: [number, number] | null): { first: number; last: number } | null {
  if (!passage) return null
  const [start, end] = passage
  let first = -1
  let last = -1
  list.forEach(({ from, to }, i) => {
    if (Math.min(to, end) - Math.max(from, start) <= (to - from) / 2) return
    if (first < 0) first = i
    last = i
  })
  if (first >= 0) return { first, last }
  const at = list.findIndex(piece => start >= piece.from && start < piece.to)
  return at < 0 ? null : { first: at, last: at }
}
