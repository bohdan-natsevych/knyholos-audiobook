import { describe, expect, it } from 'vitest'
import { pieces, placeOf } from './bookText'

describe('the pieces of the book', () => {
  it('finds the passage in the pieces', () => {
    const list = pieces('Глава 1\n\nОдин два.\n\nТри  четыре.\n')
    expect(list.map(p => [p.text, p.from, p.to])).toEqual([['Глава 1', 0, 6], ['Один два.', 6, 14], ['Три  четыре.', 14, 24]])
    expect(list.map(p => p.heading)).toEqual([true, false, false])
    expect(placeOf(list, [6, 24])).toEqual({ first: 1, last: 2 })
    expect(placeOf(list, null)).toBeNull()
  })

  it('takes the piece with the start when none lies mostly in the passage', () => {
    const list = pieces('abcdefghij\nklmnopqrst')
    expect(placeOf(list, [12, 14])).toEqual({ first: 1, last: 1 })
    expect(placeOf(list, [8, 14])).toEqual({ first: 0, last: 0 })
  })

  it('cuts a long line behind a sentence', () => {
    const sentence = 'Слово за слово. '
    const list = pieces(sentence.repeat(200))
    expect(list.every(p => p.text.length <= 1500 && p.text.endsWith('.'))).toBe(true)
    expect(list.map(p => p.text).join(' ')).toBe(sentence.repeat(200).trim())
    expect(list.at(-1)!.to).toBe(200 * 'Словозаслово.'.length)
  })
})

it('takes only chapter titles for headings, not the lines of a poem', () => {
  const list = pieces('I\n\nА в ненастные дни\n\nСобирались они\n\nГлава вторая\n\nПролог.\n\nChapter 3: The end\n\nМелом,\n')
  expect(list.map(p => p.heading)).toEqual([true, false, false, true, true, true, false])
})
