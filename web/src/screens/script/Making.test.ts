import { render, screen, within } from '@testing-library/svelte'
import { beforeEach, expect, it } from 'vitest'
import App from '../../App.svelte'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi } from '../../test/fakeApi'
import { config, job, jobs, live, status } from '../../test/samples'

beforeEach(resetAll)

const none = {
  'GET /api/project/status': status({ lines: 0 }),
  'GET /api/chunks': new Answer([], { 'X-Chunks-Version': 'v0' }),
}
const show = (replies: Record<string, unknown>) => {
  const api = fakeApi(everything({ ...none, ...replies }))
  location.hash = '#/script'
  route.read()
  render(App)
  return api
}

it('says what will happen before the script is made', async () => {
  show({})
  await screen.findByText('Nothing yet. Press Make the script, and the lines appear here with a speaker and a note on how to say them.')
  const stages = screen.getByRole('region', { name: 'Making the script' })
  for (const text of ['Learn who is who', 'About 2 minutes', 'Split into lines', 'About 30 minutes', 'Compare with the book', 'At the end', 'Check the speakers', 'Optional, about 30 minutes'])
    expect(stages.textContent).toContain(text)
  expect(within(stages).getByRole('button', { name: 'Make the script' })).toBeDefined()
  await within(stages).findByText('Starts the text model')
})

it('shows characters first, then lines', async () => {
  const names = ['Кеннет', 'Меехала', 'Лидия', 'Дервен', 'Вархенн', 'Берг', 'Андан', 'Цив']
  const api = show({
    'GET /api/jobs': jobs({ active: [job()] }),
    'GET /api/script/live': live({ stage: 'guide', guide: { done: 1, total: 2, characters: names } }),
  })
  await screen.findByText('First a list of who is who: 8 characters so far')
  for (const name of names) expect(screen.getByText(name)).toBeDefined()
  expect(screen.queryByRole('button', { name: 'Make the script' })).toBeNull()
  const row = { speaker: 'КЕННЕТ', text: 'Привет.', instruct: 'Warmly.' }
  api.replies['GET /api/script/live'] = live({
    stage: 'lines', guide: { done: 2, total: 2, characters: names }, parts: { done: 3, total: 5 },
    lines: { run: 'r', since: 0, total: 1, rows: [row] },
  })
  await screen.findByText('Привет.', {}, { timeout: 4000 })
  expect(screen.queryByText(/First a list of who is who/)).toBeNull()
  for (const text of ['Warmly.', '1 line so far', 'Finding who says what', '60% done']) expect(screen.getByText(text)).toBeDefined()
  expect(screen.getByRole('region', { name: 'Making the script' }).textContent).toContain('60% of the book')
}, 10000)

it('goes on after a stop', async () => {
  show({ 'GET /api/script/live': live({ parts: { done: 3, total: 5 } }) })
  await screen.findByRole('button', { name: 'Go on with the script' })
})

it('names no list of characters when none is made', async () => {
  show({
    'GET /api/jobs': jobs({ active: [job()] }),
    'GET /api/config': config({ generation: { character_guide_section_chars: 0 } }),
    'GET /api/script/live': live({ stage: 'guide' }),
  })
  const stages = await screen.findByRole('region', { name: 'Making the script' })
  await expect.poll(() => stages.textContent).toContain('Split into lines')
  await new Promise(resolve => setTimeout(resolve, 100))
  expect(stages.textContent).not.toContain('Learn who is who')
  expect(screen.queryByText(/First a list of who is who/)).toBeNull()
})
