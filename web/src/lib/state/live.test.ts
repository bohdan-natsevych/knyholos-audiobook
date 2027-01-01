import { beforeEach, describe, expect, it } from 'vitest'
import { fakeApi } from '../../test/fakeApi'
import { live as reply } from '../../test/samples'
import { live, reset } from './live.svelte'

const rows = (from: number, n: number) => Array.from({ length: n }, (_, i) => ({ speaker: 'NARRATOR', text: `${from + i}`, instruct: '' }))

beforeEach(reset)

describe('the script while it is made', () => {
  it('goes on where the rows stand', async () => {
    const api = fakeApi({ 'GET /api/script/live': reply({ lines: { run: 'r', since: 0, total: 5, rows: rows(0, 5) } }) })
    await live.refresh()
    api.replies['GET /api/script/live'] = reply({ lines: { run: 'r', since: 5, total: 7, rows: rows(5, 2) } })
    await live.refresh()
    expect(live.rows.map(r => r.text)).toEqual(['0', '1', '2', '3', '4', '5', '6'])
    expect(api.calls.map(c => c.path)).toEqual(['/api/script/live?run=&since=0', '/api/script/live?run=r&since=5'])
    api.replies['GET /api/script/live'] = reply({ lines: { run: 's', since: 0, total: 1, rows: rows(9, 1) } })
    await live.refresh()
    expect(live.rows.map(r => r.text)).toEqual(['9'])
  })

  it('asks again at once while rows are missing', async () => {
    const api = fakeApi({
      'GET /api/script/live': (_: unknown, url: URL) => {
        const since = Number(url.searchParams.get('since'))
        return reply({ lines: { run: 'r', since, total: 900, rows: rows(since, Math.min(400, 900 - since)) } })
      },
    })
    await live.refresh()
    expect([live.rows.length, api.calls.length]).toEqual([900, 3])
  })
})
