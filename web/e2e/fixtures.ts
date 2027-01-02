// The app of the tests (server.py) and a page of it that fails on console errors and on requests to other hosts.
import { expect, test as base, type Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import path from 'node:path'
import { createInterface } from 'node:readline'

const repo = path.resolve(import.meta.dirname, '../..')
const python = path.join(repo, 'app', 'env', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

interface Asked {
  text: string
  description: string | null
  voice: string | null
}

export interface TestApp {
  url: string
  control(path: string, body?: object): Promise<void>
  // What a model server was asked for since the project began.
  asked(server?: 'design' | 'drama3'): Promise<Asked[]>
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
        asked: async (server = 'design') => (await (await fetch(`${control}/asked/${server}`)).json()) as Asked[],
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

// The keys scroll smoothly: wait until the last line is there.
export async function toEnd(page: Page, last: string) {
  const lines = page.getByRole('region', { name: 'The lines' })
  await expect(async () => {
    await lines.press('End')
    await expect(lines.getByText(last, { exact: true })).toBeInViewport({ timeout: 1000 })
  }).toPass()
}

export { expect }
