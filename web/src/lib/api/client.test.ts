import { describe, expect, it, vi } from 'vitest'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { ApiError, get, getWithHeaders, send } from './client'

describe('requests', () => {
  it('reads the reason of an error', async () => {
    fakeApi({ 'POST /api/x': new Refused(409, { detail: 'In use.', job: { id: '1', kind: 'render' } }) })
    await expect(send('POST', '/api/x', {})).rejects.toMatchObject({ status: 409, message: 'In use.', body: { job: { id: '1' } } })
  })

  it('names the field of a request that is not valid', async () => {
    fakeApi({ 'POST /api/x': new Refused(422, { detail: [{ loc: ['body', 'window_size'], msg: 'Input should be 12 or less' }] }) })
    await expect(send('POST', '/api/x', {})).rejects.toMatchObject({ status: 422, message: 'window_size: Input should be 12 or less' })
  })

  it('says that the app failed when the reply is not JSON', async () => {
    vi.stubGlobal('fetch', async () => new Response('<html>oops</html>', { status: 500 }))
    await expect(get('/api/x')).rejects.toMatchObject({ status: 500, message: 'Knyholos answered with an error (500).' })
    vi.unstubAllGlobals()
  })

  it('has status 0 without an answer', async () => {
    vi.stubGlobal('fetch', async () => {
      throw new TypeError('fetch failed')
    })
    const error = (await get('/api/x').catch((e: unknown) => e)) as ApiError
    expect(error).toBeInstanceOf(ApiError)
    expect(error.status).toBe(0)
    vi.unstubAllGlobals()
  })

  it('sends JSON, and a form as it is', async () => {
    const api = fakeApi({ 'PUT /api/x': { ok: 1 }, 'POST /api/upload': { ok: 2 } })
    await send('PUT', '/api/x', { a: 1 })
    const form = new FormData()
    await send('POST', '/api/upload', form)
    expect(api.calls.map(c => [c.method, c.path, c.headers['content-type']])).toEqual([
      ['PUT', '/api/x', 'application/json'],
      ['POST', '/api/upload', undefined],
    ])
    expect(api.calls[1]!.body).toBe(form)
  })

  it('gives the headers, and no body for 304', async () => {
    const api = fakeApi({ 'GET /api/chunks': new Answer(null, { ETag: '"a"' }, 304) })
    const reply = await getWithHeaders('/api/chunks', { 'If-None-Match': '"a"' })
    expect([reply.status, reply.headers.get('etag'), reply.body]).toEqual([304, '"a"', null])
    expect(api.calls[0]!.headers['if-none-match']).toBe('"a"')
  })
})
