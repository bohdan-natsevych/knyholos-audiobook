// The Voices and Saved voices screens against the app.
import type { Locator, Page } from '@playwright/test'
import { expect, test, type TestApp } from './fixtures'

interface Voice {
  name: string
  has_voice: boolean
  config: { ref_audio?: string; ref_text?: string }
  version: { id: string; ref_audio: string } | null
  sample_check: unknown
}

// The speakers of the book: eight, of whom Германн speaks three lines.
const ALL = 8
const LONG = 'Тихий вечер опускался на город. В саду долго горели фонари, и никто не спешил домой. Потом пошёл дождь.'

const voices = (app: TestApp) => app.get<Voice[]>('/api/voices')
const voice = async (app: TestApp, label: string) => (await voices(app)).find(v => v.name === label)!
const go = (page: Page, app: TestApp, screen: string) => page.goto(`${app.url}/next/#/${screen}`)
const row = (page: Page, name: string) => page.getByRole('article', { name, exact: true })
const stages = (page: Page) => page.getByRole('region', { name: 'Making the voices' })
const panel = (page: Page) => page.getByRole('complementary', { name: 'Edit voice' })
const edit = (page: Page, name: string) => page.getByRole('button', { name: `Edit ${name}`, exact: true }).click()
const press = (within: Page | Locator, name: string | RegExp) => within.getByRole('button', { name, exact: typeof name === 'string' }).click()

// A project with its script on the Voices screen.
async function onVoices(page: Page, app: TestApp) {
  await page.goto('about:blank') // a page that stays open would ask about a project that is gone
  await app.control('/project', { stage: 'script' })
  await go(page, app, 'voices')
  await expect(page.getByRole('article')).toHaveCount(ALL)
}

async function describe(page: Page) {
  await press(page, `Describe ${ALL} voices`)
  await expect(stages(page)).toContainText(`${ALL} of ${ALL} described`)
}

// Write the texts of a speaker in the panel, which saves them.
async function write(page: Page, app: TestApp, name: string, label: string, description: string, sample: string) {
  await edit(page, name)
  await panel(page).getByRole('textbox', { name: 'Description' }).fill(description)
  await panel(page).getByRole('textbox', { name: 'Sample it reads' }).fill(sample)
  await press(panel(page), 'Close')
  await expect(panel(page)).toBeHidden()
  await expect.poll(async () => (await app.get<{ name: string; description: { ref_text: string } }[]>('/api/voices'))
    .find(v => v.name === label)!.description.ref_text).toBe(sample)
}

async function create(page: Page) {
  await press(page, `Create ${ALL} voices`)
  await expect(page.getByText(`All ${ALL} voices are ready to listen to.`)).toBeVisible()
}

test('describe, then create', async ({ page, app }) => {
  await onVoices(page, app)
  await expect(stages(page)).toContainText('Opens after Describe')
  await expect(page.getByRole('button', { name: /^Create/ })).toHaveCount(0)

  await app.control('/delay', { llm: 1.5 })
  await press(page, `Describe ${ALL} voices`)
  // one after the other
  await expect(stages(page)).toContainText(new RegExp(`[1-7] of ${ALL} described`), { timeout: 60_000 })
  await expect(page.getByText(`All ${ALL} voices are described. Read the texts, then create the voices.`)).toBeVisible({ timeout: 60_000 })
  await app.control('/delay', { llm: 0 })

  await edit(page, 'Германн')
  await panel(page).getByRole('textbox', { name: 'Description' }).fill('Very low and slow.')
  await press(panel(page), 'Close')
  await expect(panel(page)).toBeHidden()
  await expect(row(page, 'Германн')).toContainText('Very low and slow.')

  await app.control('/delay', { design: 0.3 })
  await create(page)
  await expect(row(page, 'Германн')).toContainText('Not heard yet')
  expect((await app.asked()).map(a => a.description)).toContain('Very low and slow.')
})

test('stop and go on', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await app.control('/delay', { design: 1 })
  await press(page, `Create ${ALL} voices`)
  await expect(stages(page)).toContainText(new RegExp(`[1-6] of ${ALL} made`), { timeout: 60_000 })
  await press(page, 'Stop')
  await expect(page.getByText('Stopped. The voices made so far are kept.')).toBeVisible()

  const made = (await voices(app)).filter(v => v.has_voice)
  expect(made.length).toBeGreaterThan(0)
  expect(made.length).toBeLessThan(ALL)
  await app.control('/delay', { design: 0 })
  await press(page, `Create the other ${ALL - made.length} voices`)
  await expect(page.getByText(`All ${ALL} voices are ready to listen to.`)).toBeVisible()
  const jobs = await app.get<{ ended: { voices: { outputs: { made: string[]; versions: string[] } } } }>('/api/jobs')
  expect(jobs.ended.voices.outputs.made.length).toBe(ALL - made.length)
  expect(jobs.ended.voices.outputs.versions).toEqual([])
  const after = await voices(app)
  for (const old of made) expect(after.find(v => v.name === old.name)!.config.ref_audio).toBe(old.config.ref_audio)
})

test('play and follow', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await write(page, app, 'Германн', 'ГЕРМАНН', 'Low.', LONG)
  await write(page, app, 'Томский', 'ТОМСКИЙ', 'High.', LONG)
  await app.control('/seconds', { design: 8 })
  await create(page)

  const first = row(page, 'Германн')
  const marked = first.locator('.now')
  await press(first, 'Play Германн')
  await expect(marked).toContainText('Тихий вечер')
  await expect(marked).toContainText('Потом пошёл дождь', { timeout: 15_000 })
  await press(first, 'Pause Германн')
  const position = first.getByRole('slider', { name: 'Position in the sample' })
  await page.waitForTimeout(300) // the last report of the place can come after the pause
  const at = await position.inputValue()
  await page.waitForTimeout(700)
  expect(await position.inputValue()).toBe(at)
  await expect(marked).toContainText('Потом пошёл дождь')

  await press(first, 'Play Германн')
  await press(row(page, 'Томский'), 'Play Томский')
  await expect(first.getByRole('button', { name: 'Play Германн' })).toBeVisible()
  await expect(marked).toHaveCount(0)
  await expect(position).toHaveCount(0)
})

test('a new version', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await create(page)
  const before = (await voice(app, 'ГЕРМАНН')).config.ref_audio

  await edit(page, 'Германн')
  await press(panel(page), 'Make a new version')
  await expect(page.getByText('A new version of Германн is ready to compare.')).toBeVisible()
  await expect(row(page, 'Германн')).toContainText('New version to compare')
  const version = (await voice(app, 'ГЕРМАНН')).version!
  await press(panel(page), 'Play the new version of Германн')
  await expect(panel(page).getByRole('button', { name: 'Pause the new version of Германн' })).toBeVisible()
  await press(panel(page), 'Play the current voice of Германн')

  await press(panel(page), 'Use this one')
  await expect(page.getByText('Германн has the new voice.')).toBeVisible()
  await expect(panel(page)).not.toContainText('New version')
  await expect(row(page, 'Германн')).not.toContainText('New version to compare')
  const after = await voice(app, 'ГЕРМАНН')
  expect([after.version, after.config.ref_audio]).toEqual([null, version.ref_audio])
  expect(after.config.ref_audio).not.toBe(before)
})

test('a sample that was heard differently', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await write(page, app, 'Германн', 'ГЕРМАНН', 'Low.', LONG)
  await app.control('/wrong', { [LONG]: 'Тихий вечер опускался на город.' })
  await edit(page, 'Германн')
  await press(panel(page), 'Create only this voice')
  await expect(page.getByText('Германн has a voice.')).toBeVisible()
  await press(panel(page), 'Close')

  const германн = row(page, 'Германн')
  await expect(германн).toContainText('Sample to check')
  await expect(германн).toContainText(/The check heard this sample differently: \d+% match\./)
  await expect(page.locator('footer')).toContainText('To check: 1')
  expect((await page.locator('footer').boundingBox())!.height).toBeLessThan(80) // one line in the smallest window
  await press(германн, 'Fix')
  await expect(panel(page)).toContainText('Listen and choose the try to use.')
  await panel(page).getByRole('radio', { name: 'What was heard' }).check()
  await press(panel(page), 'Use this')

  await expect(германн).not.toContainText('Sample to check')
  await expect(page.locator('footer')).not.toContainText('To check')
  const after = await voice(app, 'ГЕРМАНН')
  expect([after.sample_check, after.config.ref_text]).toEqual([null, 'Тихий вечер опускался на город.'])
})

test('a renamed speaker keeps the voice', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await edit(page, 'Германн')
  await press(panel(page), 'Create only this voice')
  await expect(page.getByText('Германн has a voice.')).toBeVisible()
  const clip = (await voice(app, 'ГЕРМАНН')).config.ref_audio

  await go(page, app, 'script')
  await page.getByRole('button', { name: /^Германн/ }).click()
  await press(page, 'Rename')
  await page.getByRole('combobox', { name: 'New name' }).fill('Герман Немец')
  await page.getByRole('combobox', { name: 'New name' }).press('Enter')
  await expect(page.getByText('Германн is called Герман Немец now.')).toBeVisible()

  await go(page, app, 'voices')
  await expect(row(page, 'Герман Немец')).toContainText('Not heard yet')
  await expect(row(page, 'Германн')).toHaveCount(0)
  expect((await voice(app, 'ГЕРМАН НЕМЕЦ')).config.ref_audio).toBe(clip)
})

test('a voice for another book', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await create(page)

  await edit(page, 'Германн')
  await press(panel(page), 'Keep this voice for other books')
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox', { name: 'Name' }).fill('Old Officer')
  await press(dialog, 'Keep it')
  await expect(page.getByText('Old Officer is in Saved voices now.')).toBeVisible()

  await go(page, app, 'saved-voices')
  const kept = page.getByRole('listitem', { name: 'Old Officer' })
  await expect(kept).toContainText('Designed by you')
  await press(kept, 'Play Old Officer')
  await expect(kept.getByRole('button', { name: 'Pause Old Officer' })).toBeVisible()
  const entry = (await app.get<{ name: string; filename: string }[]>('/api/voice_design/list')).find(v => v.name === 'Old Officer')!

  await go(page, app, 'voices')
  await edit(page, 'Сурин')
  await press(panel(page), 'Saved voice')
  await panel(page).getByRole('radio', { name: 'Use Old Officer' }).check()
  await press(panel(page), 'Use this voice')
  await expect.poll(async () => (await voice(app, 'СУРИН')).config.ref_audio).toBe(`designed_voices/${entry.filename}`)
})

test('fits into the smallest window', async ({ page, app }) => {
  await onVoices(page, app)
  await describe(page)
  await write(page, app, 'Германн', 'ГЕРМАНН', 'Low.', LONG)
  const германн = row(page, 'Германн')
  const sample = германн.locator('.book-type')
  const width = async () => (await sample.boundingBox())!.width
  expect(await width()).toBeGreaterThanOrEqual(240)
  await edit(page, 'Германн')
  await expect(panel(page)).toBeVisible()
  expect(await width()).toBeGreaterThanOrEqual(240) // under the name, beside the panel
})
