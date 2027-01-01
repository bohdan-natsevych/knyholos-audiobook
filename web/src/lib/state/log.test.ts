import { beforeEach, describe, expect, it } from 'vitest'
import { fakeApi } from '../../test/fakeApi'
import { log, reset } from './log.svelte'

const entry = (n: number) => ({ n, time: '12:00:00', who: 'Work', text: `line ${n}` })

beforeEach(reset)

describe('the log', () => {
  it('asks for what is new, and keeps the last 5,000', async () => {
    const api = fakeApi({
      'GET /api/activity': (_: unknown, url: URL) =>
        url.searchParams.get('since') === '0'
          ? { last: 5000, entries: Array.from({ length: 5000 }, (_, i) => entry(i + 1)) }
          : { last: 5001, entries: [entry(5001)] },
    })
    await log.refresh()
    await log.refresh()
    expect(api.calls.map(c => c.path)).toEqual(['/api/activity?since=0', '/api/activity?since=5000'])
    expect([log.entries.length, log.entries[0]!.n, log.entries.at(-1)!.n]).toEqual([5000, 2, 5001])
  })

  it('empties the log of an app that was started again', async () => {
    const api = fakeApi({ 'GET /api/activity': { last: 3, entries: [entry(1), entry(2), entry(3)] } })
    await log.refresh()
    api.replies['GET /api/activity'] = { last: 1, entries: [{ ...entry(1), text: 'new' }] }
    await log.refresh()
    expect(log.entries.map(e => e.text)).toEqual(['new'])
  })
})
