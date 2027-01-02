// The whole way from a book to its file, and the versions of a project.
import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test, type TestApp } from './fixtures'

interface Line {
  uid: string
  text: string
  status: string
  clip_version: string | null
}
interface Exports {
  folder: string
  final: Record<string, { file_name: string; current: boolean; size: number }>
  preview: Record<string, { file_name: string; lines: number }>
}
interface Revision {
  name: string
  kind: 'auto' | 'manual'
}

const BOOKS = path.resolve(import.meta.dirname, '../../qualification/books')
const BOOK = 'book1_pikovaya_dama_ch1.txt'
const LINES = 73

const go = (page: Page, app: TestApp, screen: string) => page.goto(`${app.url}/#/${screen}`)
const press = (page: Page, name: string | RegExp) => page.getByRole('button', { name, exact: typeof name === 'string' }).click()
const chunks = (app: TestApp) => app.get<Line[]>('/api/chunks')
const load = (page: Page, file: string) => page.locator('input[type=file]').setInputFiles(path.join(BOOKS, file))
const answer = (page: Page, name: string) => page.getByRole('dialog').getByRole('button', { name, exact: true }).click()
const files = (page: Page) => page.getByRole('region', { name: 'Your files' })

test('from a book to a file', async ({ page, app }) => {
  await page.goto('about:blank') // a page that stays open would ask about a project that is gone
  await app.control('/project', { book: false })
  await app.control('/settings', { tts: { check_clips: true } })
  await go(page, app, 'book')
  await load(page, BOOK)
  await expect(page.getByRole('heading', { name: BOOK })).toBeVisible()
  await press(page, 'Continue to Script')

  await press(page, 'Make the script')
  await expect(page.getByText(`The script is ready: ${LINES} lines, 8 speakers.`)).toBeVisible({ timeout: 60_000 })
  await expect(page.getByText('Every word is there')).toBeVisible()
  await press(page, 'Next') // the one speaker that does not fit the marks of the book
  await press(page, 'Keep Томский')
  await expect(page.getByText(/^To check: /)).toBeHidden()
  await press(page, 'Continue to Voices')

  await press(page, 'Describe 8 voices')
  await expect(page.getByText('All 8 voices are described. Read the texts, then create the voices.')).toBeVisible({ timeout: 60_000 })
  await press(page, 'Create 8 voices')
  await expect(page.getByText('All 8 voices are ready to listen to.')).toBeVisible({ timeout: 60_000 })
  await press(page, 'Continue to Recording')

  const line = (await chunks(app)).find(l => l.text.includes('которая угадывает'))!
  await app.control('/wrong', { [line.text]: line.text.replace('которая угадывает ', '') })
  await press(page, 'Start recording')
  await expect(page.getByText('All lines are recorded, 1 of them needs your ear.')).toBeVisible({ timeout: 60_000 })

  // A final file waits for that line, a preview does not.
  await press(page, 'Continue to Audiobook')
  await expect(page.getByRole('button', { name: 'Make the audiobook', exact: true })).toBeDisabled()
  await page.getByRole('textbox', { name: 'Title' }).fill('Пиковая дама')
  await page.getByRole('textbox', { name: 'Author' }).fill('А. С. Пушкин')
  await press(page, 'Make a preview now')
  await expect(page.getByText('The preview is ready: Пиковая дама (preview).m4b.')).toBeVisible({ timeout: 60_000 })
  await expect(files(page)).toContainText(`${LINES - 1} of ${LINES} lines`)

  await press(page, 'Show them')
  await press(page, 'It is fine')
  await expect(page.getByRole('button', { name: 'To check (0)' })).toBeVisible()
  await press(page, 'Continue to Audiobook')
  await press(page, 'Make the audiobook')
  await expect(page.getByText('The audiobook is ready: Пиковая дама.m4b.')).toBeVisible({ timeout: 60_000 })
  const row = files(page).locator('[data-file]', { hasText: 'Пиковая дама.m4b' })
  await expect(row).toContainText('Final')
  await expect(row).toContainText('Up to date')

  const made = await app.get<Exports>('/api/exports')
  const copy = path.join(made.folder, 'Пиковая дама.m4b')
  expect(existsSync(copy)).toBe(true)
  expect(statSync(copy).size).toBe(made.final.m4b!.size)
  const [download] = await Promise.all([page.waitForEvent('download'), row.getByRole('link', { name: 'Download' }).click()])
  expect(download.suggestedFilename()).toBe('Пиковая дама.m4b')
  expect(readFileSync(await download.path()).equals(readFileSync(copy))).toBe(true)
})

test('another book', async ({ page, app }) => {
  await page.goto('about:blank')
  await app.control('/project', { stage: 'recorded' })
  await go(page, app, 'book')
  await expect(page.getByRole('heading', { name: BOOK })).toBeVisible()
  await load(page, 'book2 The Gift of the Magi é.epub')
  const question = page.getByRole('dialog')
  await expect(question).toContainText('book2 The Gift of the Magi é.epub')
  await question.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('heading', { name: BOOK })).toBeVisible()
  expect(await chunks(app)).toHaveLength(LINES)

  await load(page, 'book2 The Gift of the Magi é.epub')
  await answer(page, 'Load it')
  await expect(page.getByRole('heading', { name: 'book2 The Gift of the Magi é.txt' })).toBeVisible() // its text
  const steps = page.getByRole('navigation', { name: 'Steps' })
  await expect(steps).not.toContainText('8 speakers')
  await expect(steps).not.toContainText('8 voices')
  // The book before is in the backup.
  const backups = (await app.get<Revision[]>('/api/projects')).filter(r => r.kind === 'auto')
  expect(backups.length).toBeGreaterThan(0)
  await page.getByRole('region', { name: 'Saved versions' }).getByRole('button', { name: 'Open' }).first().click()
  await answer(page, 'Open it')
  await expect(page.getByRole('heading', { name: BOOK })).toBeVisible()
  await expect(steps).toContainText(`${LINES} lines`)
})

test('open a saved version', async ({ page, app }) => {
  await page.goto('about:blank')
  await app.control('/project', { stage: 'recorded' })
  const before = await chunks(app)
  await go(page, app, 'book')
  const saved = page.getByRole('region', { name: 'Saved versions' })
  await saved.getByRole('textbox', { name: 'Name of the version' }).fill('mine')
  await saved.getByRole('button', { name: 'Save' }).click()
  await expect(saved).toContainText('Saved by you')

  // A change after it.
  await go(page, app, 'recording')
  await press(page, 'Edit line 1')
  await page.getByRole('textbox', { name: 'How it is spoken' }).fill('Slowly.')
  await press(page, 'Save and record')
  await expect.poll(async () => (await chunks(app))[0]!.status).toBe('done')
  expect((await chunks(app))[0]!.clip_version).not.toBe(before[0]!.clip_version)

  await go(page, app, 'book')
  await saved.getByRole('listitem').filter({ hasText: 'mine' }).getByRole('button', { name: 'Open' }).click()
  await answer(page, 'Open it')
  await expect.poll(() => chunks(app)).toEqual(before)
  await go(page, app, 'recording')
  await expect(page.locator(`[data-uid="${before[0]!.uid}"]`)).toContainText(before[0]!.text)
  await expect(page.getByRole('region', { name: 'Recording progress' })).toContainText(`${LINES} of ${LINES} lines recorded`)
})

test.describe(() => {
  test.use({ allowed: [/status of 409 .*\/api\/text_check$/] }) // asked before the page knows of the interruption

  test('an interrupted open', async ({ page, app }) => {
    await page.goto('about:blank')
    await app.control('/project', { stage: 'script' })
    await go(page, app, 'book')
    const saved = page.getByRole('region', { name: 'Saved versions' })
    await saved.getByRole('textbox', { name: 'Name of the version' }).fill('whole')
    await saved.getByRole('button', { name: 'Save' }).click()
    await expect(saved).toContainText('Saved by you')
    await page.goto('about:blank')
    await app.control('/interrupt', { revision: 'whole', backup: null })

    await go(page, app, 'script')
    await expect(page.getByText('Opening “whole” was interrupted. Open a version to go on.')).toBeVisible()
    await press(page, 'Open it again')
    await expect(page.getByText('Opening “whole” was interrupted. Open a version to go on.')).toBeHidden()
    await expect(page.getByRole('button', { name: 'Edit line 1', exact: true })).toBeVisible()
    await expect(page.getByText('Every word is there')).toBeVisible()
  })
})
