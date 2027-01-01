import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { connection } from './connection.svelte'
import { Poller } from './poller'

let hidden = false
Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
const show = (value: boolean) => {
  hidden = !value
  document.dispatchEvent(new Event('visibilitychange'))
}

let poller: Poller | null = null
const started = (...polls: ConstructorParameters<typeof Poller>[0] & object) => {
  poller = new Poller(polls)
  poller.start()
  return poller
}

beforeEach(() => vi.useFakeTimers())
afterEach(() => {
  poller?.stop()
  vi.useRealTimers()
  hidden = false
  connection.lost = false
})

describe('the schedule', () => {
  it('asks again only after the answer', async () => {
    let open!: () => void
    let runs = 0
    const p = started({
      name: 'a',
      wait: () => 1000,
      run: () => {
        runs++
        return new Promise<void>(r => {
          open = r
        })
      },
    })
    await vi.advanceTimersByTimeAsync(5000)
    expect(runs).toBe(1)
    p.now('a')
    expect(runs).toBe(1)
    open()
    await vi.advanceTimersByTimeAsync(0)
    expect(runs).toBe(2)
  })

  it('waits as long as the poll asks after each run', async () => {
    let runs = 0
    started({ name: 'a', wait: () => (runs > 1 ? 10000 : 1000), run: async () => void runs++ })
    await vi.advanceTimersByTimeAsync(999)
    expect(runs).toBe(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(runs).toBe(2)
    await vi.advanceTimersByTimeAsync(9999)
    expect(runs).toBe(2)
    await vi.advanceTimersByTimeAsync(1)
    expect(runs).toBe(3)
  })

  it('rests while the page is hidden, and runs at once when it is shown', async () => {
    let runs = 0
    started({ name: 'a', wait: () => 1000, run: async () => void runs++ })
    await vi.advanceTimersByTimeAsync(0)
    show(false)
    runs = 0
    await vi.advanceTimersByTimeAsync(60000)
    expect(runs).toBe(0)
    show(true)
    expect(runs).toBe(1)
  })

  it('says that the app is gone and goes on by itself', async () => {
    let gone = true
    let runs = 0
    let other = 0
    const ask = (count: () => void) => async () => {
      count()
      if (gone) throw new ApiError(0, {}, 'Knyholos does not answer.')
    }
    started({ name: 'a', wait: () => 60000, run: ask(() => runs++) }, { name: 'b', wait: () => 60000, run: ask(() => other++) })
    await vi.advanceTimersByTimeAsync(0)
    expect(connection.lost).toBe(true)
    await vi.advanceTimersByTimeAsync(1999)
    expect(runs).toBe(1)
    gone = false
    await vi.advanceTimersByTimeAsync(1)
    expect(runs).toBe(2)
    expect(connection.lost).toBe(false)
    expect(other).toBeGreaterThan(1)
  })

  it('asks again after an error of the app, which is no loss', async () => {
    let runs = 0
    started({
      name: 'a',
      wait: () => 3000,
      run: async () => {
        runs++
        throw new ApiError(409, {}, 'no')
      },
    })
    await vi.advanceTimersByTimeAsync(3000)
    expect(runs).toBe(2)
    expect(connection.lost).toBe(false)
  })

  it('runs a poll that is added later', async () => {
    let runs = 0
    const p = started()
    p.add({ name: 'late', wait: () => 1000, run: async () => void runs++ })
    await vi.advanceTimersByTimeAsync(1000)
    expect(runs).toBe(2)
  })
})
