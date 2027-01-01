import { afterEach, describe, expect, it, vi } from 'vitest'
import { reviewSeconds, scriptSeconds } from './estimates'
import { clock, count, gb, num, roughly, when } from './numbers'

afterEach(() => vi.useRealTimers())

describe('numbers', () => {
  it('writes numbers and counts', () => {
    expect([num(1199), num(7), gb(10.44), gb(12), clock(65), clock(5.9), clock(0)]).toEqual(['1,199', '7', '10.4', '12.0', '1:05', '0:05', '0:00'])
    expect([count(1, 'line'), count(1199, 'line'), count(0, 'line'), count(2, 'voice is', 'voices are')]).toEqual([
      '1 line', '1,199 lines', '0 lines', '2 voices are',
    ])
  })

  it.each([
    [0, 'less than a minute'],
    [59, 'less than a minute'],
    [60, 'about 1 minute'],
    [120, 'about 2 minutes'],
    [scriptSeconds(104175), 'about 30 minutes'],
    [reviewSeconds(1199), 'about 30 minutes'],
    [54 * 60, 'about 50 minutes'],
    [57 * 60, 'about 1 hour'],
    [4 * 3600, 'about 4 hours'],
  ])('%s seconds is %s', (seconds, text) => expect(roughly(seconds)).toBe(text))

  it('estimates the text model', () => {
    expect([scriptSeconds(3150), reviewSeconds(40)]).toEqual([60, 60])
  })

  it('writes a time with the year only when it is another one', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2027-01-01T10:00:00'))
    expect(when('2027-01-01T09:05:00')).toBe('1 January, 09:05')
    expect(when('2026-12-31T12:41:30')).toBe('31 December 2026, 12:41')
  })
})
