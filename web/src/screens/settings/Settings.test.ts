import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../../App.svelte'
import type { Config } from '../../lib/api/types'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { fakeApi, Refused } from '../../test/fakeApi'
import { config, models } from '../../test/samples'

beforeEach(resetAll)

const nothingLost = { rendered_lines: 0, stale_lines: 0, route_errors: {}, loses_route: [] }
const shipped = { system_prompt: 'Split the book.', user_prompt: 'The book: {chunk}' }
const saved = (change: Partial<Config> = {}) =>
  config({
    tts: { clone_engine: 'drama3', max_chunk_chars: 500, drama3_url: 'http://127.0.0.1:8035', check_retry_passes: 3, batch_seed: null, device: 'auto' },
    generation: { character_guide_section_chars: 110000, temperature: 0.6, banned_tokens: [] },
    prompts: shipped,
    files: { audiobook_folder: '' },
    ...change,
  })
const offers = {
  languages: ['English', 'Russian'], clone_engines: ['drama3', 'qwen'], voice_types: [], tts_modes: [], preset_voices: [],
  limits: { 'tts.max_chunk_chars': { min: 50, max: 2000 } },
}
const merged = (base: any, part: any): any =>
  Object.fromEntries(Object.entries({ ...base, ...part }).map(([name, value]) =>
    [name, value && typeof value === 'object' && !Array.isArray(value) && part[name] ? merged(base[name] ?? {}, part[name]) : value]))

// The Settings screen on an app that keeps what is saved.
async function show(section: string, change: Record<string, unknown> = {}) {
  const api = fakeApi(
    everything({
      'GET /api/config': saved(),
      'GET /api/capabilities': offers,
      'GET /api/default_prompts': { ...shipped, generation: {} },
      'POST /api/config/impact': nothingLost,
      'POST /api/config': (body: object) => {
        api.replies['GET /api/config'] = merged(saved(), body)
        return { status: 'saved' }
      },
      ...change,
    }),
  )
  location.hash = `#/settings/${section}`
  route.read()
  render(App)
  await screen.findByRole('heading', { name: 'Settings' })
  await waitFor(() => expect(document.querySelector('.groups label')).not.toBeNull())
  return api
}
const group = (name: string) => within(screen.getByRole('region', { name }))
const sent = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method === 'POST' && c.path === '/api/config').map(c => c.body)
async function type(field: HTMLElement, value: string) {
  await fireEvent.input(field, { target: { value } })
  await fireEvent.blur(field)
}

describe('Settings', () => {
  it('shows one section, which the address names', async () => {
    await show('')
    expect(group('Text model').getByLabelText('Address')).toBeDefined()
    await fireEvent.click(screen.getByRole('link', { name: 'Checks and pauses' }))
    expect(await screen.findByLabelText('At a scene break')).toBeDefined()
    expect(screen.queryByRole('region', { name: 'Text model' })).toBeNull()
  })

  it('saves a number when the field is left', async () => {
    const api = await show('recording')
    const field = screen.getByLabelText<HTMLInputElement>('Longest line')
    expect([field.value, field.min, field.max]).toEqual(['500', '50', '2000'])
    await fireEvent.input(field, { target: { value: '400' } })
    expect(sent(api)).toEqual([])
    await fireEvent.blur(field)
    await expect.poll(() => sent(api)).toEqual([{ tts: { max_chunk_chars: 400 } }])
    expect(await screen.findByText('Saved')).toBeDefined()
    expect(field.value).toBe('400')
    await fireEvent.blur(field)
    expect(sent(api)).toHaveLength(1)
  })

  it('saves with Enter, and no number as none', async () => {
    const api = await show('recording', { 'GET /api/config': saved({ tts: { batch_seed: 7 } }) })
    const field = screen.getByLabelText<HTMLInputElement>('Seed')
    await fireEvent.input(field, { target: { value: '' } })
    await fireEvent.keyDown(field, { key: 'Enter' })
    await expect.poll(() => sent(api)).toEqual([{ tts: { batch_seed: null } }])
    expect(field.placeholder).toBe('Random')
  })

  it('saves a choice at once, and words as a list', async () => {
    const api = await show('script')
    await fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'English' } })
    await expect.poll(() => sent(api)).toEqual([{ language: 'English' }])
    await type(screen.getByLabelText('Banned words'), '<think>, <b>')
    await expect.poll(() => sent(api).at(-1)).toEqual({ generation: { banned_tokens: ['<think>', '<b>'] } })
  })

  it('keeps a refused value with its reason', async () => {
    const problem = 'tts.max_chunk_chars: Input should be less than or equal to 2000 (value: 9000)'
    const api = await show('recording', {
      'POST /api/config/impact': new Refused(422, { detail: `The settings are invalid: ${problem}.`, problems: [problem] }),
    })
    const field = screen.getByLabelText<HTMLInputElement>('Longest line')
    await type(field, '9000')
    expect(await screen.findByText('Input should be less than or equal to 2000')).toBeDefined()
    expect([field.value, field.getAttribute('aria-invalid')]).toEqual(['9000', 'true'])
    expect(screen.queryByRole('alert')).toBeNull()
    expect(sent(api)).toEqual([])
    // the others can still be changed
    api.replies['POST /api/config/impact'] = nothingLost
    await type(screen.getByLabelText('Seed'), '5')
    await expect.poll(() => sent(api)).toEqual([{ tts: { batch_seed: 5 } }])
    expect(field.value).toBe('9000')
    await type(field, '900')
    await expect.poll(() => sent(api).at(-1)).toEqual({ tts: { max_chunk_chars: 900 } })
    await waitFor(() => expect(screen.queryByText(/Input should be/)).toBeNull())
  })

  it('asks before recorded lines are lost, and puts the old value back', async () => {
    const api = await show('models', { 'POST /api/config/impact': { ...nothingLost, rendered_lines: 36, stale_lines: 36 } })
    const field = group('Speech model').getByLabelText<HTMLSelectElement>('Engine')
    await fireEvent.change(field, { target: { value: 'qwen' } })
    const question = await screen.findByRole('dialog', { name: 'Change the speech engine to Qwen3-TTS?' })
    expect(question.textContent).toContain('36 recorded lines are recorded again with it.')
    await fireEvent.click(within(question).getByRole('button', { name: 'Cancel' }))
    await expect.poll(() => field.value).toBe('drama3')
    expect(sent(api)).toEqual([])
    await fireEvent.change(field, { target: { value: 'qwen' } })
    await fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Change' }))
    await expect.poll(() => sent(api)).toEqual([{ tts: { clone_engine: 'qwen' } }])
    await expect.poll(() => field.value).toBe('qwen')
  })

  it('corrects an invalid file one setting at a time', async () => {
    const api = await show('checks', {
      'GET /api/config': new Refused(409, {
        detail: 'config.json is invalid', config: saved(), current_file: null, source_id: null, uploaded_sha256: null,
        problems: ['tts.check_retry_passes: Input should be less than or equal to 3 (value: 99)', 'generation.temperature: Input should be less than or equal to 2 (value: 5)'],
      }),
    })
    expect(screen.getByText('Input should be less than or equal to 3 (value: 99)')).toBeDefined()
    route.go('settings', 'models')
    await fireEvent.click(await screen.findByRole('button', { name: 'Open Settings' }))
    expect(route.section).toBe('checks')
    await type(await screen.findByLabelText('Times to record a failed line again'), '3') // what the app goes on with
    await expect.poll(() => sent(api)).toEqual([{ tts: { check_retry_passes: 3 } }])
    await waitFor(() => expect(screen.queryByText(/Input should be/)).toBeNull())
  })

  it('does not show that Knyholos opens models where it cannot', async () => {
    await show('models', { 'GET /api/models': models({ can_open: false }), 'GET /api/config': saved({ models: { text: 'self', voice: 'self', speech: 'self' } }) })
    const texts = (name: string) => [...group(name).getByLabelText<HTMLSelectElement>('Where it runs').options].map(option => option.text)
    expect(texts('Text model')).toEqual(['This PC, I open it myself', 'Online service'])
    expect(texts('Speech model')).toEqual(['This PC, I open it myself'])
    expect(group('Speech model').getByLabelText<HTMLInputElement>('Address').readOnly).toBe(false)
  })

  it('shows the address of a model that Knyholos opens, but does not let it be changed', async () => {
    await show('models')
    await waitFor(() => expect(group('Text model').getByLabelText<HTMLSelectElement>('Where it runs').value).toBe('knyholos'))
    const address = group('Speech model').getByLabelText<HTMLInputElement>('Address')
    expect([address.value, address.readOnly]).toEqual(['http://127.0.0.1:8035', true])
  })

  it('brings back a default prompt', async () => {
    const api = await show('prompts', { 'GET /api/config': saved({ prompts: { ...shipped, system_prompt: 'My own.' } }) })
    const script = group('Script')
    expect(await script.findAllByRole('button', { name: 'Back to the default' })).toHaveLength(1)
    await fireEvent.click(script.getByRole('button', { name: 'Back to the default' }))
    await expect.poll(() => sent(api)).toEqual([{ prompts: { system_prompt: '' } }])
  })

  it('never shows the key by itself', async () => {
    await show('models')
    const key = screen.getByLabelText<HTMLInputElement>('Key')
    expect(key.type).toBe('password')
    await fireEvent.click(screen.getByRole('button', { name: 'Show' }))
    expect(key.isConnected && key.type).toBe('text')
  })

  it('puts the finished files into another folder', async () => {
    const api = await show('files', { 'GET /api/exports': { final: {}, preview: {}, folder: 'D:\\Knyholos\\audiobooks', can_open_folder: true }, 'POST /api/files/open_folder': {} })
    const field = screen.getByLabelText<HTMLInputElement>('Folder for audiobooks and previews')
    await expect.poll(() => field.value).toBe('D:\\Knyholos\\audiobooks')
    await type(field, 'D:\\Audiobooks')
    await expect.poll(() => sent(api)).toEqual([{ files: { audiobook_folder: 'D:\\Audiobooks' } }])
    await fireEvent.click(screen.getByRole('button', { name: 'Open folder' }))
    await expect.poll(() => api.calls.some(c => c.path === '/api/files/open_folder')).toBe(true)
  })

  it('saves what was typed when another section is opened', async () => {
    const api = await show('recording')
    await fireEvent.input(screen.getByLabelText('Longest line'), { target: { value: '450' } })
    route.go('settings', 'files')
    await expect.poll(() => sent(api)).toEqual([{ tts: { max_chunk_chars: 450 } }])
  })
})
