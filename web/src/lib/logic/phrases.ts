// A sample cut into the phrases that are marked while it is heard. The phrase that is read is the one at the same share
// of the text as the sound is of its length, so it can be a little early or late.

export interface Phrase {
  text: string
  from: number // its places in the text
  to: number
}

const SHORT = 22 // a shorter phrase gets the next piece too

export function phrases(text: string): Phrase[] {
  const list: Phrase[] = []
  // Cut behind punctuation at the end of a word, with the blanks after it: never in "10:30" or before a closing quote.
  for (const piece of text.match(/[^]*?[,.!?;:]+[»"”“’')\]]*(?:\s+|$)|[^]+$/g) ?? []) {
    const last = list.at(-1)
    if (last && last.text.length < SHORT) {
      last.text += piece
      last.to += piece.length
    } else {
      const from = last?.to ?? 0
      list.push({ text: piece, from, to: from + piece.length })
    }
  }
  return list
}

// The index of the phrase at `at` of `length` seconds; the last one at the end.
export function phraseAt(list: Phrase[], at: number, length: number): number {
  const place = length > 0 ? (at / length) * (list.at(-1)?.to ?? 0) : 0
  const index = list.findIndex(phrase => place < phrase.to)
  return index < 0 ? list.length - 1 : index
}
