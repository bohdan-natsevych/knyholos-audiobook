import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../../App.svelte'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { book, config, job, jobs, live, status } from '../../test/samples'

beforeEach(resetAll)
afterEach(() => vi.useRealTimers())

const SHA_OF_X = '2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881'

async function open(replies: Record<string, unknown> = {}) {
  const api = fakeApi(everything({ 'GET /api/projects': [], ...replies }))
  render(App)
  await screen.findByRole('heading', { name: 'example1.txt' })
  return api
}
const choose = (name: string, text = 'x') =>
  fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [new File([text], name)] } })
const posts = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method !== 'GET')

describe('the Book screen', () => {
  it('asks before another book replaces work', async () => {
    const api = await open()
    expect(screen.getByText('104,175 characters')).toBeDefined()
    await choose('example2.epub')
    const dialog = await screen.findByRole('dialog', { name: 'Load another book?' })
    expect(dialog.textContent).toContain('example2.epub replaces example1.txt with its script, voices, recordings and audiobook files.')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(posts(api)).toEqual([])
  })

  it('loads the book, and tells why it could not', async () => {
    const api = await open({ 'POST /api/upload': new Refused(400, { detail: 'The book is not a UTF-8 text.' }) })
    await choose('example2.txt')
    await fireEvent.click(await screen.findByRole('button', { name: 'Load it' }))
    await screen.findByText('The book is not a UTF-8 text.')
    const [upload] = posts(api)
    expect([upload!.path, (upload!.body as FormData).get('file')]).toEqual(['/api/upload', expect.objectContaining({ name: 'example2.txt' })])
  })

  it('shows nothing of the script run of the book before', async () => {
    const half = live({
      guide: { done: 2, total: 2, characters: ['КЕННЕТ'] }, parts: { done: 3, total: 5 },
      lines: { run: 'r', since: 0, total: 1, rows: [{ speaker: 'КЕННЕТ', text: 'Старая строка.', instruct: '' }] },
    })
    const api = await open({
      'GET /api/project/status': status({ lines: 0 }),
      'GET /api/chunks': new Answer([], { 'X-Chunks-Version': 'v0' }),
      'GET /api/script/live': half,
      'POST /api/upload': () => {
        api.replies['GET /api/book'] = book({ name: 'example2.txt', source_id: 'def' })
        api.replies['GET /api/script/live'] = live()
        return { filename: 'example2.txt' }
      },
    })
    await screen.findByText('Stopped')
    await choose('example2.txt')
    await fireEvent.click(await screen.findByRole('button', { name: 'Load it' }))
    await screen.findByRole('heading', { name: 'example2.txt' })
    await expect.poll(() => screen.queryByText('Stopped')).toBeNull()
    route.go('script')
    await screen.findByRole('button', { name: 'Make the script' })
    expect(screen.queryByText('Старая строка.')).toBeNull()
  })

  it('does not tell how the work on the book before ended', async () => {
    const ended = { script: job({ state: 'succeeded', finished_at: 2 }) }
    const mine = { name: 'Mine', kind: 'manual', reason: '', saved_at: '2026-12-31T13:02:00' }
    const opened = { status: 'opened', config_damaged: false, skipped_outputs: [], left_files: [], changed_clips: 0 }
    const api = await open({
      'GET /api/jobs': jobs({ ended }), 'GET /api/projects': [mine],
      'POST /api/upload': { filename: 'example2.txt' }, 'POST /api/projects/Mine/open': opened,
    })
    await screen.findByText(/^The script is ready/)
    await choose('example2.txt')
    await fireEvent.click(await screen.findByRole('button', { name: 'Load it' }))
    await expect.poll(() => screen.queryByText(/^The script is ready/)).toBeNull()

    api.replies['GET /api/jobs'] = jobs({ ended: { script: { ...ended.script, id: 'j2' } } })
    await screen.findByText(/^The script is ready/, {}, { timeout: 4000 })
    await fireEvent.click(screen.getByRole('button', { name: 'Open' }))
    await fireEvent.click(await screen.findByRole('button', { name: 'Open it' }))
    await expect.poll(() => screen.queryByText(/^The script is ready/)).toBeNull()
  }, 10000)

  it('does not load the same book twice', async () => {
    const api = await open({ 'GET /api/config': config({ uploaded_sha256: SHA_OF_X }) })
    await choose('copy.txt')
    await screen.findByText('example1.txt is loaded already.')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(posts(api)).toEqual([])
  })

  it('waits while work runs', async () => {
    await open({ 'GET /api/jobs': jobs({ active: [job()] }) })
    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    await expect.poll(() => input.disabled).toBe(true)
    expect(input.closest('[title]')!.getAttribute('title')).toBe('Waits: making the script is running')
  })

  it('sends one narrator with its name', async () => {
    const api = await open({
      'GET /api/project/status': status({ lines: 0 }),
      'GET /api/chunks': new Answer([], { 'X-Chunks-Version': 'v0' }),
      'POST /api/generate_script': { status: 'started', job_id: 'j' },
    })
    expect(screen.getByText('Script takes about 30 minutes')).toBeDefined()
    await fireEvent.click(screen.getByRole('radio', { name: /One narrator/ }))
    await fireEvent.input(screen.getByRole('textbox', { name: 'Name of the narrator' }), { target: { value: 'Anna' } })
    route.go('script')
    await screen.findByText('Needs no model')
    await fireEvent.click(screen.getByRole('button', { name: 'Make the script' }))
    await expect.poll(() => posts(api).map(c => [c.path, c.body])).toEqual([
      ['/api/generate_script', { source_id: 'abc', only_failed: false, single_speaker: true, speaker_name: 'Anna', instruct: 'Neutral narration.' }],
    ])
  })

  it('a backup is named by its reason', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-31T20:00:00'))
    const backup = { name: 'auto-1', kind: 'auto', reason: 'before a voice was changed', saved_at: '2026-12-31T12:41:00' }
    const mine = { name: 'Two voices', kind: 'manual', reason: '', saved_at: '2026-12-31T13:02:00' }
    const api = await open({
      'GET /api/projects': [backup, mine, { name: 'broken', damaged: 'x' }],
      'DELETE /api/projects/Two%20voices': { status: 'ok', name: 'Two voices' },
    })
    await screen.findByText('Before a voice was changed')
    expect(screen.getByText('Backup, 31 December, 12:41')).toBeDefined()
    expect(screen.getByText('Saved by you, 31 December, 13:02')).toBeDefined()
    expect(screen.getByText('Damaged')).toBeDefined()
    expect(screen.getAllByRole('button', { name: 'Open' })).toHaveLength(2)
    await fireEvent.click(screen.getAllByRole('button', { name: 'Delete this version' })[1]!)
    const dialog = await screen.findByRole('dialog', { name: 'Delete “Two voices”?' })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await expect.poll(() => posts(api).map(c => c.method + ' ' + c.path)).toEqual(['DELETE /api/projects/Two%20voices'])
  })

  it('asks before a version with the same name is replaced', async () => {
    const mine = { name: 'Mine', kind: 'manual', reason: '', saved_at: '2026-12-31T13:02:00' }
    const api = await open({
      'GET /api/projects': [mine],
      'POST /api/projects/save': (body: { overwrite: boolean }) =>
        body.overwrite ? { status: 'ok', name: 'Mine', left_out: [] } : new Refused(409, { detail: 'x', name_taken: true }),
    })
    await fireEvent.input(screen.getByRole('textbox', { name: 'Name of the version' }), { target: { value: ' Mine ' } })
    await fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    const dialog = await screen.findByRole('dialog', { name: 'Replace “Mine”?' })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Replace' }))
    await expect.poll(() => posts(api).map(c => c.body)).toEqual([
      { name: 'Mine', overwrite: false }, { name: 'Mine', overwrite: true },
    ])
  })

  it('offers a new script for another choice', async () => {
    await open()
    expect(screen.queryByText('Make the script again to change this.')).toBeNull()
    await fireEvent.click(screen.getByRole('radio', { name: /One narrator/ }))
    await screen.findByText('Make the script again to change this.')
    expect(screen.getByRole('button', { name: 'Go to Script' })).toBeDefined()
  })

  it('changes a book of one narrator to many voices', async () => {
    const api = await open({
      'GET /api/project/status': status({ narration: { mode: 'single', narrator: 'Anna' } }),
      'POST /api/project/narration': { narration: {}, backup: 'auto-1', voice_revision: 'r' },
    })
    await fireEvent.click(await screen.findByRole('button', { name: 'Change' }))
    const dialog = await screen.findByRole('dialog', { name: 'Change to a voice for every character?' })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Change' }))
    await expect.poll(() => posts(api).map(c => c.body)).toEqual([{ mode: 'multi' }])
  })

  it('shows the old language again when the change is cancelled', async () => {
    const impact = { rendered_lines: 3, stale_lines: 3, route_errors: {}, loses_route: [] }
    const api = await open({ 'POST /api/config/impact': impact })
    const select = screen.getByRole('combobox', { name: 'Language of the book' }) as HTMLSelectElement
    await fireEvent.change(select, { target: { value: 'English' } })
    const dialog = await screen.findByRole('dialog', { name: 'Change the language to English?' })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await expect.poll(() => select.value).toBe('Russian')
    expect(posts(api).map(c => c.path)).toEqual(['/api/config/impact'])
  })
})
