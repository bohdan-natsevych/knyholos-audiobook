// The Book and Script screens against the app.
import path from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test, type TestApp } from './fixtures'

interface Line {
  uid: string
  speaker: string
  text: string
  instruct: string
}

const BOOK = path.resolve(import.meta.dirname, '../../qualification/books/book1_pikovaya_dama_ch1.txt')

const chunks = (app: TestApp) => app.get<Line[]>('/api/chunks')
const said = (lines: Line[]) => lines.map(({ speaker, text, instruct }) => ({ speaker, text, instruct }))
const row = (page: Page, uid: string) => page.locator(`[data-uid="${uid}"]`)
const go = (page: Page, app: TestApp, screen: string) => page.goto(`${app.url}/next/#/${screen}`)

// The keys scroll smoothly: wait until the last line is there.
async function toEnd(page: Page, last: string) {
  const lines = page.getByRole('region', { name: 'The lines' })
  await expect(async () => {
    await lines.press('End')
    await expect(lines.getByText(last, { exact: true })).toBeInViewport({ timeout: 1000 })
  }).toPass()
}
const ready = (lines: Line[]) =>
  `The script is ready: ${lines.length} lines, ${new Set(lines.map(l => l.speaker)).size} speakers.`

// A project with its script, and the Script screen with its lines.
async function withScript(page: Page, app: TestApp): Promise<Line[]> {
  await app.control('/project', { script: true })
  await go(page, app, 'script')
  await expect(page.getByRole('button', { name: 'Edit line 1', exact: true })).toBeVisible()
  await expect(page.getByText('Every word is there')).toBeVisible()
  return chunks(app)
}

test('a book becomes a script', async ({ page, app }) => {
  await app.control('/project', { book: false })
  await go(page, app, 'book')
  await page.locator('input[type=file]').setInputFiles(BOOK)
  await expect(page.getByRole('heading', { name: 'book1_pikovaya_dama_ch1.txt' })).toBeVisible()

  await go(page, app, 'script')
  const book = page.getByRole('region', { name: 'The text of the book' })
  await expect(book).toContainText('ненастные')

  await app.control('/hold', { server: 'llm' })
  await page.getByRole('button', { name: 'Make the script' }).click()
  await expect(page.getByRole('button', { name: 'Stop' })).toBeVisible()
  await app.control('/delay', { llm: 1.5 })
  await app.control('/release')
  await expect(page.getByRole('region', { name: 'The new lines' }).getByRole('listitem').first()).toBeVisible()
  await expect(page.locator('[data-now=yes]').first()).toBeInViewport()
  await expect(page.getByRole('button', { name: 'Stop' })).toBeVisible()

  await app.control('/delay', { llm: 0 })
  await expect(page.getByRole('button', { name: 'Edit line 1', exact: true })).toBeVisible()
  await expect(page.getByText(ready(await chunks(app)))).toBeVisible()
})

test('stop and go on', async ({ page, app }) => {
  const whole = said(await withScript(page, app))
  await page.goto('about:blank') // a page that stays open would ask about lines that are gone
  await app.control('/project')
  await go(page, app, 'script')
  await app.control('/delay', { llm: 2 })
  await page.getByRole('button', { name: 'Make the script' }).click()
  await expect(page.getByRole('region', { name: 'Making the script' })).toContainText(/[1-9]\d?% of the book/)
  await page.getByRole('button', { name: 'Stop' }).click()
  await expect(page.getByText(/^Stopped\. The lines of the first [1-9]\d?% of the book are kept\./)).toBeVisible()

  await app.control('/delay', { llm: 0 })
  await page.getByRole('button', { name: 'Go on with the script' }).click()
  await expect(page.getByRole('button', { name: 'Edit line 1', exact: true })).toBeVisible()
  expect(said(await chunks(app))).toEqual(whole)
})

test('correct a line', async ({ page, app }) => {
  const lines = await withScript(page, app)
  const index = lines.findIndex(line => line.text.split(/\s+/).length > 3)
  const line = lines[index]!
  await page.getByRole('button', { name: `Edit line ${index + 1}`, exact: true }).click()
  const words = line.text.split(' ')
  words[1] = 'ошибка'
  await row(page, line.uid).getByRole('textbox', { name: 'Text' }).fill(words.join(' '))
  await row(page, line.uid).getByRole('button', { name: 'Save' }).click()

  await expect(page.getByRole('region', { name: 'Making the script' })).toContainText('1 difference')
  await expect(page.getByText(/^To check: /)).toBeVisible()
  await toEnd(page, `Line ${lines.length}`)
  const next = page.getByRole('button', { name: 'Next' })
  await expect(async () => {
    await next.click()
    await expect(row(page, line.uid)).toHaveAttribute('data-marked', 'yes', { timeout: 1000 })
  }).toPass()
  await expect(row(page, line.uid)).toBeInViewport()
  await row(page, line.uid).getByRole('button', { name: "Take the book's words" }).click()
  await expect(page.getByText('Every word is there')).toBeVisible()
  expect((await chunks(app))[index]!.text).toBe(line.text)
})

test('rename and give away', async ({ page, app }) => {
  const lines = await withScript(page, app)
  const count = (label: string) => lines.filter(l => l.speaker === label).length
  const speakers = page.getByRole('region', { name: 'Speakers' })
  const rename = async (name: string) => {
    await page.getByRole('button', { name: 'Rename' }).click()
    await page.getByRole('combobox', { name: 'New name' }).fill(name)
  }

  await speakers.getByRole('button', { name: /^Сурин/ }).click()
  await rename('Анна')
  await page.getByRole('button', { name: 'Rename' }).click()
  await expect(page.getByText('Сурин is called Анна now.')).toBeVisible()
  expect((await chunks(app)).filter(l => l.speaker === 'АННА')).toHaveLength(count('СУРИН'))

  await rename('германн')
  await page.getByRole('button', { name: `Give ${count('СУРИН')} line to Германн` }).click()
  await expect(page.getByRole('heading', { name: 'Германн' })).toBeVisible()
  await expect.poll(async () => (await chunks(app)).filter(l => l.speaker === 'АННА')).toHaveLength(0)
  expect((await chunks(app)).filter(l => l.speaker === 'ГЕРМАНН')).toHaveLength(count('ГЕРМАНН') + count('СУРИН'))
})

test('delete and undo', async ({ page, app }) => {
  const lines = await withScript(page, app)
  await page.getByRole('button', { name: 'Edit line 5', exact: true }).click()
  await row(page, lines[4]!.uid).getByRole('button', { name: 'Delete' }).click()
  await expect(page.getByText('Line 5 is deleted.')).toBeVisible()
  expect(await chunks(app)).toHaveLength(lines.length - 1)
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect.poll(async () => said(await chunks(app))).toEqual(said(lines))
})

test('the log stays open over screens, and opening a screen changes nothing', async ({ page, app }) => {
  await withScript(page, app)
  const writes: string[] = []
  page.on('request', r => r.method() !== 'GET' && writes.push(`${r.method()} ${r.url()}`))
  await page.getByRole('button', { name: 'Show log' }).click()
  for (const screen of [/^Book/, /^Voices/, /^Recording/, /^Audiobook/, /^Script/, 'Saved voices', 'Settings']) {
    await page.getByRole('link', { name: screen }).click()
    await expect(page.getByRole('button', { name: 'Hide log' })).toBeVisible()
    await page.waitForTimeout(500)
  }
  expect(writes).toEqual([])
})

test.describe('while the app is away', () => {
  test.use({ allowed: [/net::ERR_/] })
  test('the app starts again', async ({ page, app }) => {
    await withScript(page, app)
    const away = page.getByText('Knyholos does not answer. Start it again, and this page goes on.')
    await app.control('/stop')
    await expect(away).toBeVisible()
    await app.control('/start')
    await expect(away).toBeHidden()
    await expect(page.getByRole('button', { name: 'Edit line 1', exact: true })).toBeVisible()
  })
})

test('the smallest window shows the whole sidebar', async ({ page, app }) => {
  await go(page, app, 'book')
  await expect(page.getByText(/^Disk /)).toBeVisible()
  const nav = page.getByRole('navigation', { name: 'Steps' })
  expect(await nav.evaluate(e => e.scrollHeight - e.clientHeight)).toBe(0)
})

test('a long book', async ({ page, app }) => {
  await app.control('/project', { lines: 5000 })
  await page.addInitScript(() => {
    const longest = window as unknown as { longest: number }
    longest.longest = 0
    new PerformanceObserver(list => {
      for (const entry of list.getEntries()) longest.longest = Math.max(longest.longest, entry.duration)
    }).observe({ type: 'longtask', buffered: true })
  })
  await go(page, app, 'script')
  await page.reload()
  await expect(page.getByRole('button', { name: 'Edit line 1', exact: true })).toBeVisible()
  await expect(page.getByText('Every word is there')).toBeVisible()
  const lines = page.getByRole('region', { name: 'The lines' })
  await toEnd(page, 'Line 5000')
  expect(await lines.getByRole('listitem').count()).toBeLessThan(80)
  expect(await page.evaluate(() => (window as unknown as { longest: number }).longest)).toBeLessThan(200)
})
