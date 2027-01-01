// Requests to the API of the app. Every failure is an ApiError.

export class ApiError extends Error {
  constructor(
    readonly status: number, // 0: there was no answer
    readonly body: Record<string, unknown>,
    message: string,
  ) {
    super(message)
  }
}

interface Detail {
  loc?: unknown[]
  msg?: string
}

function reason(status: number, detail: unknown): string {
  if (typeof detail === 'string') return detail
  const first = Array.isArray(detail) ? (detail[0] as Detail | undefined) : undefined
  if (first?.msg) return `${first.loc?.at(-1) ?? 'request'}: ${first.msg}`
  return `Knyholos answered with an error (${status}).`
}

async function answer(path: string, init: RequestInit): Promise<{ status: number; headers: Headers; body: unknown }> {
  let response: Response
  let text: string
  try {
    response = await fetch(path, init)
    text = await response.text()
  } catch {
    throw new ApiError(0, {}, 'Knyholos does not answer.')
  }
  if (response.status === 304) return { status: 304, headers: response.headers, body: null }
  let body: unknown
  try {
    body = JSON.parse(text)
  } catch {
    throw new ApiError(response.status, {}, reason(response.status, undefined))
  }
  if (!response.ok) {
    const fields = typeof body === 'object' && body ? (body as Record<string, unknown>) : {}
    throw new ApiError(response.status, fields, reason(response.status, fields.detail))
  }
  return { status: response.status, headers: response.headers, body }
}

export async function get<T>(path: string): Promise<T> {
  return (await answer(path, {})).body as T
}

export async function send<T>(method: 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method }
  if (body instanceof FormData) init.body = body
  else if (body !== undefined) {
    init.body = JSON.stringify(body)
    init.headers = { 'Content-Type': 'application/json' }
  }
  return (await answer(path, init)).body as T
}

// `body` is null for 304.
export async function getWithHeaders<T>(
  path: string,
  headers: Record<string, string> = {},
): Promise<{ status: number; headers: Headers; body: T | null }> {
  // The browser would answer a 304 from its own cache as 200.
  const reply = await answer(path, { headers, cache: 'no-store' })
  return { status: reply.status, headers: reply.headers, body: reply.body as T | null }
}
