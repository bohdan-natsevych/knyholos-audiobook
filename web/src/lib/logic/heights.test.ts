import { expect, it } from 'vitest'
import { Heights } from './heights'

it('heights: offsets and the row at a place', () => {
  const h = new Heights([10, 20, 30])
  h.set(1, 50)
  expect([h.offset(0), h.offset(1), h.offset(2), h.total]).toEqual([0, 10, 60, 90])
  expect([h.indexAt(0), h.indexAt(9), h.indexAt(10), h.indexAt(59), h.indexAt(60), h.indexAt(500)]).toEqual([0, 0, 1, 1, 2, 2])
})

it('agrees with plain sums on many rows', () => {
  const values = Array.from({ length: 1000 }, (_, i) => 20 + ((i * 37) % 91))
  const h = new Heights(values)
  for (const i of [0, 1, 511, 512, 999]) {
    const offset = values.slice(0, i).reduce((a, b) => a + b, 0)
    expect([h.offset(i), h.indexAt(offset), h.indexAt(offset + values[i]! - 1)]).toEqual([offset, i, i])
  }
})

it('has no row without rows', () => {
  const h = new Heights([])
  expect([h.total, h.offset(0), h.indexAt(10)]).toEqual([0, 0, 0])
})
