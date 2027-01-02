import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../../App.svelte'
import type { ExportEntry, Line, LineCheck } from '../../lib/api/types'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { line, status, voice } from '../../test/samples'

beforeEach(resetAll)

const passed: LineCheck = { state: 'passed', take: 't', reason: null, heard: null, accepted: null }
const done = (uid: string, change: Partial<Line> = {}) =>
  line({ uid, status: 'done', audio_path: `voicelines/${uid}.wav`, clip_version: 't', check: passed, ...change })
const made = (name: string) => voice({ name, has_voice: true, route: { engine: 'drama3' }, config: { type: 'custom', voice: 'Ryan' } })
const details = { title: 'Book', author: '', narrator: '', year: '', description: '', chapter_per_line: false }
const entry = (change: Partial<ExportEntry> = {}): ExportEntry => ({
  path: 'exports/mp3/0123456789abcdef0123456789abcdef-00000000.mp3', complete: true, created_at: '2027-01-01T01:14:00',
  duration_s: 8040, format: 'mp3', size: 127_926_272, lines: 3, total: 3, file_name: 'Book.mp3', saved_as: 'D:/a/Book.mp3',
  folder_problem: null, current: true, outdated: null, ...change,
})
const listing = (change: Record<string, unknown> = {}) => ({
  final: {}, preview: {}, folder: 'D:\\Audiobooks', can_open_folder: true, ...change,
})

async function show(replies: Record<string, unknown> = {}, rows: Line[] = [done('a'), done('b')]) {
  const api = fakeApi(
    everything({
      'GET /api/chunks': new Answer(rows, { 'X-Chunks-Version': 'v1' }),
      'GET /api/project/status': status({ lines: rows.length }),
      'GET /api/voices': new Answer([made('NARRATOR')], { 'X-Voices-Revision': 'r1' }),
      'GET /api/exports': listing(),
      'GET /api/project/details': details,
      'PUT /api/project/details': details,
      ...replies,
    }),
  )
  location.hash = '#/audiobook'
  route.read()
  render(App)
  await screen.findByRole('heading', { name: 'Audiobook' })
  await screen.findByDisplayValue('Book')
  return api
}
const posts = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method !== 'GET').map(c => [c.method + ' ' + c.path, c.body])
const button = (name: string | RegExp) => screen.getByRole('button', { name }) as HTMLButtonElement
const started = { status: 'started', job_id: 'm1' }

describe('before the final file', () => {
  it('opens the final once everything is done', async () => {
    const api = await show({ 'POST /api/merge_m4b': started })
    expect(await screen.findByText('All 2 lines are recorded')).toBeDefined()
    await expect.poll(() => button('Make the audiobook').disabled).toBe(false)
    await fireEvent.click(button('Make the audiobook'))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/merge_m4b', { allow_partial: false, title: 'Book', author: '', narrator: '', year: '', description: '', per_chunk_chapters: false }],
    ])
  })

  it('says what is missing and where', async () => {
    await show({}, [done('a'), line({ uid: 'b', text: 'Вторая.' })])
    expect(await screen.findByText('1 line is not recorded yet')).toBeDefined()
    expect(button('Make the audiobook').disabled).toBe(true)
    expect(screen.getByText('Opens when everything on the right is done.')).toBeDefined()
    await fireEvent.click(button('Go to Recording'))
    expect(route.screen).toBe('recording')
  })

  it('says nothing about the words before they were compared', async () => {
    await show({ 'GET /api/text_check': new Refused(409, { detail: 'text_check.json is damaged.' }) })
    expect(await screen.findByText('Every recording passed the check')).toBeDefined()
    expect(screen.queryByText('Every word of the book is in the script')).toBeNull()
    expect(button('Make the audiobook').disabled).toBe(true)
  })

  it('makes a preview of what is recorded', async () => {
    const api = await show({ 'POST /api/merge': started }, [done('a'), line({ uid: 'b', text: 'Вторая.' })])
    await fireEvent.click(screen.getByRole('radio', { name: /Audio \(MP3\)/ }))
    expect(screen.getByText('A preview holds the 1 line recorded so far. Needs no model.')).toBeDefined()
    await fireEvent.click(button('Make a preview now'))
    await expect.poll(() => posts(api)).toEqual([['POST /api/merge', { allow_partial: true }]])
  })

  it('has no preview without a recording', async () => {
    await show({}, [line({ uid: 'a' })])
    expect(button('Make a preview now').disabled).toBe(true)
    expect(screen.getByText('A preview needs at least one recorded line.')).toBeDefined()
  })

  it('the typed title is in the file', async () => {
    const api = await show({ 'POST /api/merge': started })
    await fireEvent.click(screen.getByRole('radio', { name: /Audio \(MP3\)/ }))
    await expect.poll(() => button('Make the MP3').disabled).toBe(false)
    await fireEvent.input(screen.getByLabelText('Title'), { target: { value: 'Other' } })
    await fireEvent.click(button('Make the MP3'))
    await expect.poll(() => posts(api)).toEqual([
      ['PUT /api/project/details', { title: 'Other' }],
      ['POST /api/merge', { allow_partial: false }],
    ])
  })

  it('a refused final shows the reason', async () => {
    await show({ 'POST /api/merge_m4b': new Refused(409, { detail: '1 of 2 lines have no up-to-date audio.' }) })
    await expect.poll(() => button('Make the audiobook').disabled).toBe(false)
    await fireEvent.click(button('Make the audiobook'))
    expect((await screen.findByRole('alert')).textContent).toContain('1 of 2 lines have no up-to-date audio.')
  })
})

describe('your files', () => {
  const row = (name: string) => within(screen.getByText(name).closest<HTMLElement>('[data-file]')!)

  it('lists them with what they are', async () => {
    await show({
      'GET /api/exports': listing({
        final: { mp3: entry() },
        preview: { mp3: entry({ path: 'exports/mp3/1123456789abcdef0123456789abcdef-00000000.mp3', file_name: 'Book (preview).mp3', created_at: '2026-12-31T20:52:00', lines: 1, total: 3, current: false, outdated: 'Out of date: 3 lines changed since', saved_as: 'D:/a/Book (preview).mp3' }) },
      }),
    })
    expect(row('Book.mp3').getByText(/2 h 14 min, 122 MB/)).toBeDefined()
    expect(row('Book.mp3').getByText('Final')).toBeDefined()
    expect(row('Book.mp3').getByText('Up to date')).toBeDefined()
    expect(row('Book (preview).mp3').getByText('Out of date: 3 lines changed since')).toBeDefined()
    expect(row('Book (preview).mp3').getByText('1 of 3 lines')).toBeDefined()
    expect(document.querySelectorAll('[data-file]')[0]!.textContent).toContain('Book.mp3')
    expect(button('Make the audiobook')).toBeDefined()
  })

  it('a file without a copy can be downloaded', async () => {
    await show({ 'GET /api/exports': listing({ final: { mp3: entry({ saved_as: null, folder_problem: 'The disk is full.' }) } }) })
    expect(row('Book.mp3').getByText('There is no copy in the folder: The disk is full.')).toBeDefined()
    expect(row('Book.mp3').getByRole('link', { name: 'Download' }).getAttribute('href')).toBe('/api/exports/final/mp3/download')
  })

  it('says that a copy is gone', async () => {
    await show({ 'GET /api/exports': listing({ final: { mp3: entry({ saved_as: null }) } }) })
    expect(row('Book.mp3').getByText('The copy in the folder is gone.')).toBeDefined()
  })

  it('plays it but not the tracks for Audacity', async () => {
    await show({ 'GET /api/exports': listing({ final: { audacity: entry({ file_name: 'Book (Audacity).zip', format: 'zip' }), mp3: entry() } }) })
    expect(row('Book.mp3').getByRole('button', { name: 'Play Book.mp3' })).toBeDefined()
    expect(row('Book (Audacity).zip').queryByRole('button', { name: /^Play/ })).toBeNull()
  })

  it('opens the folder on this PC', async () => {
    const api = await show({
      'GET /api/exports': listing({ final: { mp3: entry() } }),
      'POST /api/files/open_folder': { status: 'ok' },
    })
    await fireEvent.click(button('Open folder'))
    await expect.poll(() => posts(api)).toEqual([['POST /api/files/open_folder', null]])
  })

  it('no button opens the folder from another PC', async () => {
    await show({ 'GET /api/exports': listing({ final: { mp3: entry() }, can_open_folder: false }) })
    expect(screen.getByText('D:\\Audiobooks')).toBeDefined()
    expect(screen.queryByRole('button', { name: 'Open folder' })).toBeNull()
  })

  it('changes the folder', async () => {
    const api = await show({
      'GET /api/exports': listing({ final: { mp3: entry() } }),
      'POST /api/config/impact': { rendered_lines: 0, stale_lines: 0, route_errors: {}, loses_route: [] },
      'POST /api/config': { status: 'saved' },
    })
    await fireEvent.click(button('Change'))
    await fireEvent.input(screen.getByLabelText('Folder for audiobooks and previews'), { target: { value: 'E:\\Books' } })
    await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Change' }))
    await expect.poll(() => posts(api).at(-1)).toEqual(['POST /api/config', { files: { audiobook_folder: 'E:\\Books' } }])
  })
})

describe('the cover', () => {
  it('is chosen and removed', async () => {
    const api = await show({ 'POST /api/m4b_cover': { status: 'uploaded' }, 'DELETE /api/m4b_cover': { status: 'removed' } })
    const file = new File(['x'], 'cover.jpg', { type: 'image/jpeg' })
    await fireEvent.change(screen.getByLabelText('Choose a picture'), { target: { files: [file] } })
    await expect.poll(() => posts(api).map(c => c[0])).toEqual(['POST /api/m4b_cover'])
    await fireEvent.load(screen.getByRole('img', { name: 'Cover', hidden: true }))
    await fireEvent.click(button('Remove'))
    await expect.poll(() => posts(api).map(c => c[0])).toEqual(['POST /api/m4b_cover', 'DELETE /api/m4b_cover'])
  })
})
