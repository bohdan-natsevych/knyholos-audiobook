import { beforeEach, describe, expect, it } from 'vitest'
import { fakeApi, Refused } from '../../test/fakeApi'
import { config } from '../../test/samples'
import { questions, reset as resetQuestions } from './questions.svelte'
import { reset, settings } from './settings.svelte'

const impact = { rendered_lines: 36, stale_lines: 36, route_errors: {}, loses_route: ['КЕННЕТ', 'БЕРГ'] }
const routes = {
  'GET /api/config': config(),
  'GET /api/capabilities': { languages: ['English', 'Russian'], clone_engines: [], voice_types: [], tts_modes: [] },
}

beforeEach(() => {
  reset()
  resetQuestions()
})

describe('settings', () => {
  it('asks before recorded lines get out of date', async () => {
    const api = fakeApi({ ...routes, 'POST /api/config/impact': impact })
    const saved = settings.save({ language: 'English' }, { title: 'Change the language to English?', yes: 'Change' })
    await expect.poll(() => questions.current?.title).toBe('Change the language to English?')
    expect(questions.current!.yes).toBe('Change')
    expect(questions.current!.text).toBe('36 recorded lines are recorded again with it. Кеннет and Берг then have no voice.')
    questions.answer(null)
    expect(await saved).toBe(false)
    expect(api.calls.filter(c => c.path === '/api/config')).toEqual([])
  })

  it('saves without a question when nothing is lost', async () => {
    const api = fakeApi({
      ...routes,
      'POST /api/config/impact': { rendered_lines: 0, stale_lines: 0, route_errors: {}, loses_route: [] },
      'POST /api/config': { status: 'saved' },
    })
    expect(await settings.save({ language: 'English' }, { title: 't', yes: 'y' })).toBe(true)
    expect(questions.current).toBeNull()
    expect(api.calls.find(c => c.method === 'POST' && c.path === '/api/config')?.body).toEqual({ language: 'English' })
    expect(settings.config?.language).toBe('Russian') // what the app says now
    expect(settings.capabilities?.languages).toEqual(['English', 'Russian'])
  })

  it('takes the usable settings of a config.json that cannot be used', async () => {
    fakeApi({
      ...routes,
      'GET /api/config': new Refused(409, {
        detail: 'config.json is invalid: save Settings again.',
        problems: ['tts.check_retry_passes: Input should be 3 or less'],
        config: { ...config(), language: 'English' },
        current_file: 'book.txt',
        source_id: 's',
        uploaded_sha256: null,
      }),
    })
    await settings.refresh()
    expect([settings.problems, settings.config?.language, settings.config?.source_id]).toEqual([
      ['tts.check_retry_passes: Input should be 3 or less'], 'English', 's',
    ])
  })
})
