// The Settings screen against the app: one setting of each kind, and the questions before recorded lines are lost.
import path from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test, type TestApp } from './fixtures'

interface Config {
  language: string
  llm: { api_key: string; model_name: string }
  tts: { clone_instruct_mode: string; clone_engine: string; check_clips: boolean }
  generation: { persona_voice_takes: number; temperature: number; merge_narrators: boolean; narrator_voice_description: string }
  prompts: { system_prompt: string }
  files: { audiobook_folder: string }
}

const config = (app: TestApp) => app.get<Config>('/api/config')
const section = (page: Page, app: TestApp, name: string) => page.goto(`${app.url}/#/settings/${name}`)
const row = (page: Page, label: string) => page.locator('.row', { has: page.getByText(label, { exact: true }) })
const field = (page: Page, label: string) => page.getByLabel(label, { exact: true })
const question = (page: Page) => page.getByRole('dialog')

async function onSettings(page: Page, app: TestApp, stage: 'script' | 'recorded', name: string) {
  await page.goto('about:blank') // a page that stays open would ask about a project that is gone
  await app.control('/project', { stage })
  await section(page, app, name)
  await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible()
}

test.describe(() => {
  test.use({ allowed: [/status of 422 .*\/api\/config\/impact$/] }) // the values that are refused

  test('one setting of each kind', async ({ page, app }) => {
    await onSettings(page, app, 'script', 'models')
    const before = await config(app)

    const key = page.getByLabel('Key', { exact: true })
    await expect(key).toHaveAttribute('type', 'password')
    await key.fill('not-a-real-key')
    await key.press('Enter')
    await expect(row(page, 'Key')).toContainText('Saved')
    await expect.poll(async () => (await config(app)).llm.api_key).toBe('not-a-real-key')

    await section(page, app, 'script')
    const temperature = field(page, 'Temperature')
    await temperature.fill('0.4')
    await temperature.blur()
    await expect(row(page, 'Temperature')).toContainText('Saved')
    const join = field(page, 'Join narrator lines')
    await join.setChecked(!before.generation.merge_narrators)
    await expect.poll(async () => (await config(app)).generation).toMatchObject({
      temperature: 0.4,
      merge_narrators: !before.generation.merge_narrators,
    })

    // A value that cannot be used stays in the field with the reason, and the saved one is kept.
    await section(page, app, 'voices')
    const tries = field(page, 'Tries for each voice')
    await tries.fill('99')
    await tries.blur()
    await expect(tries).toHaveAttribute('aria-invalid', 'true')
    await expect(row(page, 'Tries for each voice').locator('.reason')).not.toBeEmpty()
    await expect(tries).toHaveValue('99')
    expect((await config(app)).generation.persona_voice_takes).toBe(before.generation.persona_voice_takes)
    await tries.fill('5')
    await tries.press('Enter')
    await expect(row(page, 'Tries for each voice').locator('.reason')).toBeEmpty()
    await expect.poll(async () => (await config(app)).generation.persona_voice_takes).toBe(5)
    await field(page, 'Voice of the narrator').fill('Female, 50, warm.')
    await page.getByRole('link', { name: 'Prompts' }).click() // leaving the field saves it
    await expect.poll(async () => (await config(app)).generation.narrator_voice_description).toBe('Female, 50, warm.')

    const prompt = page.getByRole('textbox').first()
    await expect(prompt).not.toHaveValue('')
    const original = await prompt.inputValue()
    await prompt.fill('My own instructions.')
    await prompt.blur()
    const back = page.getByRole('button', { name: 'Back to the default' })
    await expect(back).toBeVisible()
    await expect.poll(async () => (await config(app)).prompts.system_prompt).toBe('My own instructions.')
    await back.click()
    await expect(prompt).toHaveValue(original)
    await expect.poll(async () => (await config(app)).prompts.system_prompt.trim()).toBe(original.trim())
    await expect(back).toBeHidden()

    await section(page, app, 'files')
    const folder = field(page, 'Folder for audiobooks and previews')
    const { folder: standard } = await app.get<{ folder: string }>('/api/exports')
    await expect(folder).toHaveValue(standard)
    await folder.fill('books')
    await folder.press('Enter')
    await expect(folder).toHaveAttribute('aria-invalid', 'true')
    const other = path.join(path.dirname(standard), 'my books')
    await folder.fill(other)
    await folder.press('Enter')
    await expect.poll(async () => (await app.get<{ folder: string }>('/api/exports')).folder).toBe(other)
    await expect(folder).not.toHaveAttribute('aria-invalid', 'true')
  })
})

test('a setting that records lines again asks first', async ({ page, app }) => {
  await onSettings(page, app, 'recorded', 'recording')
  const mode = field(page, 'How lines are spoken')
  await expect(mode).toHaveValue('line_only')
  await mode.selectOption('reference_only')
  await expect(question(page)).toContainText('Change how lines are spoken to Like the sample, without directions?')
  await expect(question(page)).toContainText('recorded')
  await question(page).getByRole('button', { name: 'Cancel' }).click()
  await expect(mode).toHaveValue('line_only')
  expect((await config(app)).tts.clone_instruct_mode).toBe('line_only')

  await mode.selectOption('reference_only')
  await question(page).getByRole('button').last().click()
  await expect.poll(async () => (await config(app)).tts.clone_instruct_mode).toBe('reference_only')
  await page.goto(`${app.url}/#/recording`)
  await expect(page.getByRole('region', { name: 'Recording progress' })).not.toContainText('73 of 73')

  // The checks change no recording: no question.
  await section(page, app, 'checks')
  await field(page, 'Listen to every recording').setChecked(true)
  await expect.poll(async () => (await config(app)).tts.check_clips).toBe(true)
  await expect(question(page)).toBeHidden()
})

test('another language asks about the voices', async ({ page, app }) => {
  await onSettings(page, app, 'recorded', 'script')
  await field(page, 'Language').selectOption('English')
  await expect(question(page)).toContainText('Change the language to English?')
  await question(page).getByRole('button', { name: 'Cancel' }).click()
  await expect(field(page, 'Language')).toHaveValue('Russian')
  expect((await config(app)).language).toBe('Russian')
})
