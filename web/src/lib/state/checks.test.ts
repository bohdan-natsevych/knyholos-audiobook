import { beforeEach, describe, expect, it } from 'vitest'
import { checks, reset } from './checks.svelte'

const shown: string[] = []
const show = (id: string) => void shown.push(id)

beforeEach(() => {
  reset()
  shown.length = 0
})

describe('the items to check', () => {
  it('goes around at both ends', () => {
    checks.set(['a', 'b', 'c'], show)
    expect(checks.at).toBeNull()
    checks.next()
    checks.next()
    checks.next()
    checks.next()
    checks.previous()
    expect(shown).toEqual(['a', 'b', 'c', 'a', 'c'])
    expect(checks.at).toBe('c')
  })

  it('starts at the last with Previous', () => {
    checks.set(['a', 'b'], show)
    checks.previous()
    expect(checks.at).toBe('b')
  })

  it('goes on behind an item that was decided', () => {
    checks.set(['a', 'b', 'c', 'd'], show)
    checks.next()
    checks.next() // b
    checks.set(['a', 'd'], show) // b and c are decided
    expect(checks.at).toBeNull()
    checks.next()
    expect(checks.at).toBe('d')
    checks.set(['a'], show)
    checks.previous()
    expect(checks.at).toBe('a')
  })

  it('is empty when cleared', () => {
    checks.set(['a'], show)
    checks.next()
    checks.clear()
    checks.next()
    expect([checks.items, checks.at, shown]).toEqual([[], null, ['a']])
  })
})
