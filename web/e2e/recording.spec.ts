// The Recording screen against the app.
import type { Page } from '@playwright/test'
import { expect, test, toEnd, type TestApp } from './fixtures'

interface Line {
  uid: string
  speaker: string
  text: string
  spoken?: string // where it is not the text
  status: string
  clip_version: string | null
  check_blocks: boolean
}
interface Voice {
  name: string
  config: { ref_audio: string }
}

const LINES = 73 // of the book, all with words

const chunks = (app: TestApp) => app.get<Line[]>('/api/chunks')
const go = (page: Page, app: TestApp, screen: string) => page.goto(`${app.url}/#/${screen}`)
const row = (page: Page, line: Line) => page.locator(`[data-uid="${line.uid}"]`)
const progress = (page: Page) => page.getByRole('region', { name: 'Recording progress' })
const press = (page: Page, name: string) => page.getByRole('button', { name, exact: true }).click()
const spoken = (line: Line) => line.spoken ?? line.text
// A long line is asked for in several parts.
const partOf = (line: Line, text: string) => spoken(line).includes(text)

async function onRecording(page: Page, app: TestApp, stage: 'voices' | 'recorded', checks = false) {
  await page.goto('about:blank') // a page that stays open would ask about a project that is gone
  await app.control('/project', { stage })
  if (checks) await app.control('/settings', { tts: { check_clips: true } })
  await go(page, app, 'recording')
  await expect(progress(page)).toContainText(`${stage === 'recorded' ? LINES : 0} of ${LINES} lines recorded`)
}

// The file of each speaker's voice.
async function voices(app: TestApp) {
  const list = await app.get<Voice[]>('/api/voices')
  return (speaker: string) => list.find(v => v.name === speaker)!.config.ref_audio.split('/').at(-1)!
}

test('pause and go on', async ({ page, app }) => {
  await onRecording(page, app, 'voices')
  await app.control('/delay', { drama3: 0.25 })
  await press(page, 'Start recording')
  await expect(progress(page)).toContainText(/\b(1\d|2\d) of 73 lines recorded/)
  await press(page, 'Pause recording')
  await expect(page.getByText('Paused. The recorded lines are kept.')).toBeVisible()

  const before = await chunks(app)
  const kept = before.filter(line => line.status === 'done')
  expect(kept.length).toBeGreaterThan(9)
  expect(kept.length).toBeLessThan(LINES)
  expect(before.filter(line => line.status === 'generating')).toEqual([])
  await expect(progress(page)).toContainText(`${kept.length} of ${LINES} lines recorded`)

  await app.control('/delay', { drama3: 0 })
  await press(page, 'Record the rest')
  await expect(page.getByText('All lines are recorded.')).toBeVisible({ timeout: 60_000 })
  await expect(progress(page)).toContainText(`${LINES} of ${LINES} lines recorded`)
  await expect(page.getByText('Every line is recorded.').last()).toBeVisible()

  // No line is missing, what was kept is not made again, and nothing was asked for twice.
  const after = await chunks(app)
  expect(after.filter(line => line.status !== 'done')).toEqual([])
  for (const line of kept) expect(after.find(l => l.uid === line.uid)!.clip_version).toBe(line.clip_version)
  const asked = (await app.asked('drama3')).map(a => a.text)
  for (const line of after) {
    const same = after.filter(other => spoken(other) === spoken(line)).length
    const whole = asked.filter(text => text === spoken(line)).length
    if (whole) expect(whole, line.text).toBe(same)
    else expect(asked.filter(text => partOf(line, text)).length, line.text).toBeGreaterThan(1)
  }
})

test('change the speaker while it records', async ({ page, app }) => {
  await onRecording(page, app, 'voices')
  const voiceOf = await voices(app)
  await app.control('/hold', { server: 'drama3' })
  await press(page, 'Start recording')
  await expect.poll(async () => (await app.asked('drama3')).length).toBe(1)

  const lines = await chunks(app)
  const first = (await app.asked('drama3'))[0]!
  const now = lines.find(line => partOf(line, first.text))! // the line that is being recorded
  const later = lines.findLast(line => line.speaker === now.speaker)! // one that waits, not in the first group of lines
  await expect(row(page, now).getByText('Recording', { exact: true })).toBeVisible()
  for (const line of [now, later]) {
    const number = lines.indexOf(line) + 1
    if (line === later) await toEnd(page, `Line ${LINES}`)
    await page.getByRole('combobox', { name: `Speaker of line ${number}`, exact: true }).selectOption('ТОМСКИЙ')
    await expect.poll(async () => (await chunks(app)).find(l => l.uid === line.uid)!.speaker).toBe('ТОМСКИЙ')
  }
  await app.control('/release')
  await expect(progress(page)).toContainText(`${LINES - 2} of ${LINES} lines recorded`, { timeout: 60_000 })

  await press(page, 'Record the rest')
  await expect(progress(page)).toContainText(`${LINES} of ${LINES} lines recorded`)
  const asked = await app.asked('drama3')
  const voicesFor = (line: Line) => asked.filter(a => partOf(line, a.text)).map(a => a.voice!.split(/[\\/]/).at(-1))
  expect(voicesFor(now)).toEqual([voiceOf(now.speaker), voiceOf('ТОМСКИЙ')]) // its first recording is not kept
  expect(voicesFor(later)).toEqual([voiceOf('ТОМСКИЙ')])
})

test('a recording that was heard differently', async ({ page, app }) => {
  await onRecording(page, app, 'voices', true)
  const lines = await chunks(app)
  const line = lines.find(l => l.text.includes('угадывает три карты сряду'))!
  const number = lines.indexOf(line) + 1
  await app.control('/wrong', { [line.text]: line.text.replace('которая угадывает ', '') })
  await press(page, 'Start recording')
  await expect(page.getByText('All lines are recorded, 1 of them needs your ear.')).toBeVisible({ timeout: 90_000 })
  await expect(progress(page)).toContainText(`${LINES - 1} passed the check`)
  await expect(progress(page)).toContainText('1 to check')

  // The footer leads to it, and its words say what was not heard.
  await press(page, 'Next')
  await expect(row(page, line)).toBeInViewport()
  await expect(row(page, line).getByText('Words were left out.')).toBeVisible()
  const missing = row(page, line).locator('.words .differs')
  expect((await missing.allTextContents()).join(' ')).toContain('угадывает')
  const words = row(page, line).locator('.words')
  await expect(words).toContainText('In the line')
  await expect(words).toContainText('Heard')

  await row(page, line).getByRole('button', { name: 'It is fine' }).click()
  await expect(row(page, line).getByText('You said it is fine.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'To check (0)' })).toBeVisible()
  await expect(page.getByText('To check: 1')).toBeHidden()
  await row(page, line).getByRole('button', { name: 'Take it back' }).click()
  await expect(page.getByRole('button', { name: 'To check (1)' })).toBeVisible()

  // Another recording, which is heard as it is written.
  const taken = (await chunks(app)).find(l => l.uid === line.uid)!.clip_version
  await app.control('/wrong', { [line.text]: line.text })
  await row(page, line).getByRole('button', { name: 'Record again' }).click()
  await expect(row(page, line).getByText('Passed', { exact: true })).toBeVisible()
  expect((await chunks(app)).find(l => l.uid === line.uid)!.clip_version).not.toBe(taken)

  await page.getByRole('button', { name: /^Play line/ }).nth(0).waitFor()
  await expect(page.getByRole('button', { name: `Edit line ${number}`, exact: true })).toBeEnabled()
})
