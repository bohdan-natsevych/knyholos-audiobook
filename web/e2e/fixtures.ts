// The app of the tests (server.py) and a page of it that fails on console errors and on requests to other hosts.
import { expect, test as base } from '@playwright/test'
import { spawn } from 'node:child_process'
import path from 'node:path'
import { createInterface } from 'node:readline'

const repo = path.resolve(import.meta.dirname, '../..')
const python = path.join(repo, 'app', 'env', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

export interface TestApp {
  url: string
  control(path: string, body?: object): Promise<void>
  // What the voice design server was asked for since the project began.
  asked(): Promise<{ text: string; description: string }[]>
  get<T>(path: string): Promise<T>
}

// What the browser logs for an answer that the page expects and handles.
const EXPECTED = [
  { status: 404, path: '/api/book' }, // a project without a book
  { status: 404, path: '/api/m4b_cover' }, // an audiobook without a cover
]

export const test = base.extend<{ allowed: RegExp[] }, { app: TestApp }>({
  app: [
    async ({}, use) => {
      const server = spawn(python, ['-B', path.join(import.meta.dirname, 'server.py')], {
        cwd: repo,
        stdio: ['pipe', 'pipe', 'inherit'],
        env: { ...process.env, PYTHONUTF8: '1' },
      })
      const first = await new Promise<string>((resolve, reject) => {
        createInterface({ input: server.stdout }).once('line', resolve)
        server.once('exit', code => reject(new Error(`server.py ended with ${code}`)))
      })
      const { url, control } = JSON.parse(first) as { url: string; control: string }
      await use({
        url,
        asked: async () => (await (await fetch(control + '/asked')).json()) as { text: string; description: string }[],
        async control(action, body = {}) {
          const reply = await fetch(control + action, { method: 'POST', body: JSON.stringify(body) })
          if (!reply.ok) throw new Error(`${action}: ${await reply.text()}`)
        },
        get: async <T>(at: string) => (await (await fetch(url + at)).json()) as T,
      })
      const ended = new Promise(resolve => server.once('exit', resolve))
      server.stdin.end()
      await ended
    },
    { scope: 'worker', timeout: 120_000 },
  ],
  // Console errors that a test expects.
  allowed: async ({}, use) => use([]),
  page: async ({ page, app, allowed }, use) => {
    const errors: string[] = []
    page.on('console', message => {
      if (message.type() !== 'error') return
      const url = message.location().url
      if (EXPECTED.some(e => url.split('?')[0]!.endsWith(e.path) && message.text().includes(`status of ${e.status}`))) return
      errors.push(`${message.text()} ${url}`)
    })
    page.on('pageerror', error => errors.push(String(error)))
    page.on('request', request => {
      if (!request.url().startsWith(app.url)) errors.push(`a request to ${request.url()}`)
    })
    await use(page)
    expect(errors.filter(error => !allowed.some(pattern => pattern.test(error)))).toEqual([])
  },
})

export { expect }
