// A fake of the app's API for tests: replies by "METHOD /path", without the query.
import { onTestFinished, vi } from 'vitest'

// As a reply: an error of the API.
export class Refused {
  constructor(
    readonly status: number,
    readonly body: object,
  ) {}
}

// As a reply: an answer with headers of its own, or a status such as 304.
export class Answer {
  constructor(
    readonly body: unknown,
    readonly headers: Record<string, string> = {},
    readonly status = 200,
  ) {}
}

export interface Call {
  method: string
  path: string
  body: any
  headers: Record<string, string>
}

type Reply = unknown | ((body: any, url: URL) => unknown)

// A request without a reply in `replies` fails the test. A reply can be a promise, which holds the answer back.
export function fakeApi(replies: Record<string, Reply>): { calls: Call[]; replies: Record<string, Reply> } {
  const calls: Call[] = []
  const unknown: string[] = []
  vi.stubGlobal('fetch', async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, 'http://app')
    const method = init.method ?? 'GET'
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : (init.body ?? null)
    const headers = Object.fromEntries(new Headers(init.headers).entries())
    calls.push({ method, path: url.pathname + url.search, body, headers })
    const key = `${method} ${url.pathname}`
    if (!(key in replies)) {
      unknown.push(key)
      return new Response(JSON.stringify({ detail: `no fake reply for ${key}` }), { status: 404 })
    }
    let reply = replies[key]
    if (typeof reply === 'function') reply = reply(body, url)
    reply = await reply
    if (reply instanceof Refused) return new Response(JSON.stringify(reply.body), { status: reply.status })
    if (reply instanceof Answer) {
      const empty = reply.status === 304 || reply.body === null
      return new Response(empty ? null : JSON.stringify(reply.body), { status: reply.status, headers: reply.headers })
    }
    return new Response(JSON.stringify(reply), { status: 200 })
  })
  onTestFinished(() => {
    vi.unstubAllGlobals()
    if (unknown.length) throw new Error(`requests without a fake reply: ${unknown.join(', ')}`)
  })
  return { calls, replies }
}
