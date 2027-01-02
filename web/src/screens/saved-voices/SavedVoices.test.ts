import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../../App.svelte'
import type { Line, VoiceRow } from '../../lib/api/types'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { config, job, jobs, status } from '../../test/samples'
import { media } from '../../test/setup'
import { made, posts, linesOf, listed } from '../../test/voices'

beforeEach(resetAll)

const designed = [
  { id: 'd1', name: 'Lady Narrator', filename: 'lady.wav', description: 'Warm.', sample_text: 'Hello there.', language: 'English' },
  { id: 'd2', name: 'КЕННЕТ', filename: 'k.wav', description: 'Low.', sample_text: 'Да.', language: 'Russian', persona: 'КЕННЕТ', source_id: 'abc' },
  { id: 'd3', name: 'БЕРГ', filename: 'b.wav', description: '', sample_text: 'Нет.', persona: 'БЕРГ', source_id: 'other' },
]
const recordings = [{ id: 'r1', name: 'my_voice.wav', filename: 'me.wav', seconds: 18.4 }]
const speaker = (name: string, ref: string) => made(name, 2, { config: { type: 'clone', ref_audio: ref, ref_text: 'x' } })
const voiceRows = [speaker('КЕННЕТ', 'designed_voices/lady.wav'), speaker('АНГАВ', 'designed_voices/other.wav')]
const done = (lines: Line[]) => lines.map(l => ({ ...l, status: 'done' as const }))

async function show(change: Record<string, unknown> = {}, rows: VoiceRow[] = voiceRows, lines = linesOf(rows)) {
  const api = fakeApi(
    everything({
      'GET /api/voice_design/list': designed,
      'GET /api/clone_voices/list': recordings,
      'GET /api/voices': listed(rows),
      'GET /api/chunks': new Answer(lines, { 'X-Chunks-Version': 'v1' }),
      'GET /api/project/status': status({ lines: lines.length }),
      ...change,
    }),
  )
  location.hash = '#/saved-voices'
  route.read()
  render(App)
  await screen.findByText('Lady Narrator')
  return api
}
const row = (name: string) => screen.getByRole('listitem', { name })
const form = () => screen.getByRole('region', { name: 'Design a voice' })
const type = (name: string, value: string) => fireEvent.input(within(form()).getByRole('textbox', { name }), { target: { value } })
const field = (name: string) => within(form()).getByRole('textbox', { name }) as HTMLInputElement
const press = (name: string | RegExp) => fireEvent.click(within(form()).getByRole('button', { name }))
const off = (name: string) => (within(form()).getByRole('button', { name }) as HTMLButtonElement).disabled

const sample = (outputs: object) => ({
  'POST /api/voice_design/sample': { status: 'started', job_id: 's1' },
  'GET /api/jobs/s1': job({ id: 's1', kind: 'voices', title: 'Creating the voices', state: 'succeeded', outputs: outputs as Record<string, unknown> }),
})
const preview = { status: 'ok', audio_url: '/designed_voices/previews/p1.wav', language: 'Russian', duration: 9 }

describe('the saved voices', () => {
  it('says where a voice comes from', async () => {
    const api = await show()
    expect(screen.getByText('Voices you can use in any book.')).not.toBeNull()
    expect(row('Lady Narrator').textContent).toContain('Designed by you')
    expect(row('Lady Narrator').textContent).toContain('Warm.')
    await expect.poll(() => row('Кеннет').textContent).toContain('From this book') // persona names are speaker labels
    expect(row('Берг').textContent).toContain('From another book')
    expect(row('my_voice.wav').textContent).toContain('Your recording, 0:18')
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Play Lady Narrator' }))
    expect(media.sound!.getAttribute('src')).toBe('/designed_voices/lady.wav')
    expect(posts(api)).toEqual([])
  })

  it('asks before a voice is deleted', async () => {
    const api = await show({ 'DELETE /api/voice_design/d1': { status: 'deleted' } })
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Delete Lady Narrator' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Delete Lady Narrator?')
    expect(dialog.textContent).toContain('Voices of this book that use it keep their sound. This cannot be undone.')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await expect.poll(() => posts(api)).toEqual([['DELETE /api/voice_design/d1', null]])
  })

  it('adds a recording and asks for its name and words', async () => {
    const api = await show({
      'POST /api/clone_voices/upload': { status: 'uploaded', voice_id: 'r2', filename: 'aunt_1.wav' },
      'PUT /api/clone_voices/r2': { status: 'updated', voice_id: 'r2' },
    })
    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    api.replies['GET /api/clone_voices/list'] = [...recordings, { id: 'r2', name: 'aunt', filename: 'aunt_1.wav', seconds: 5 }]
    await fireEvent.change(input, { target: { files: [new File(['x'], 'aunt.wav')] } })
    const edit = await screen.findByRole('region', { name: 'Your recording' })
    const name = within(edit).getByRole('textbox', { name: 'Name' }) as HTMLInputElement
    expect(name.value).toBe('aunt')
    await fireEvent.input(name, { target: { value: 'Aunt May' } })
    await fireEvent.input(within(edit).getByRole('textbox', { name: 'What it says, word for word' }), { target: { value: 'Good day.' } })
    await fireEvent.click(within(edit).getByRole('button', { name: 'Save changes' }))
    await expect.poll(() => posts(api).map(p => p[0])).toEqual(['POST /api/clone_voices/upload', 'PUT /api/clone_voices/r2'])
    expect(posts(api)[1]![1]).toEqual({ name: 'Aunt May', sample_text: 'Good day.' })
    await expect.poll(() => screen.queryByRole('region', { name: 'Your recording' })).toBeNull()
    expect(form()).not.toBeNull()
  })

  it('edits a recording', async () => {
    const api = await show({ 'PUT /api/clone_voices/r1': { status: 'updated', voice_id: 'r1' } })
    await fireEvent.click(within(row('my_voice.wav')).getByRole('button', { name: 'Edit my_voice.wav' }))
    const edit = screen.getByRole('region', { name: 'Your recording' })
    await fireEvent.input(within(edit).getByRole('textbox', { name: 'What it says, word for word' }), { target: { value: 'Mine.' } })
    await fireEvent.click(within(edit).getByRole('button', { name: 'Save changes' }))
    await expect.poll(() => posts(api)).toEqual([['PUT /api/clone_voices/r1', { name: 'my_voice.wav', sample_text: 'Mine.' }]])
  })
})

describe('design a voice', () => {
  it('has the sample sentence of the book\'s language, and saves nothing without a name and a sample', async () => {
    await show()
    expect(field('Sample it reads').value).toBe('Долгая дорога вела через холмы к старому городу, где на площади уже зажигали фонари.')
    expect(off('Make a sample')).toBe(true)
    await type('Description', 'Deep.')
    expect(off('Make a sample')).toBe(false)
    expect(form().textContent).toContain('Starts the voice model')
    expect(off('Save as new')).toBe(true)
    await type('Name', 'Uncle')
    expect(off('Save as new')).toBe(true) // no sample
    expect(within(form()).queryByRole('button', { name: 'Save changes' })).toBeNull()
  })

  it('has the English sentence for an English book', async () => {
    await show({ 'GET /api/config': config({ language: 'English' }) })
    await expect.poll(() => field('Sample it reads').value).toBe(
      'The long road led over the hills to the old town, where the lamps were being lit on the square.')
  })

  it('plays the new sample and shows why it cannot be saved', async () => {
    const api = await show(sample({ ...preview, warning: 'This preview cannot be saved as a voice: it is too long.' }))
    await type('Description', 'Deep.')
    await press('Make a sample')
    await expect.poll(() => form().textContent).toContain('New sample')
    expect(form().textContent).toContain('This preview cannot be saved as a voice: it is too long.')
    expect(posts(api)).toEqual([['POST /api/voice_design/sample', { description: 'Deep.', sample_text: field('Sample it reads').value }]])
    await press('Play the new sample')
    expect(media.sound!.getAttribute('src')).toBe('/designed_voices/previews/p1.wav')
  })

  it('says once why a sample was not made', async () => {
    const failed = job({ id: 's1', kind: 'voices', state: 'failed', error: 'The voice model did not start.', finished_at: 5 })
    await show({
      'POST /api/voice_design/sample': { status: 'started', job_id: 's1' },
      'GET /api/jobs/s1': failed,
      'GET /api/jobs': jobs({ ended: { voices: failed } }),
    })
    await type('Description', 'Deep.')
    await press('Make a sample')
    await expect.poll(() => screen.queryAllByText('The voice model did not start.')).toHaveLength(1)
    expect(off('Make a sample')).toBe(false)
  })

  it('a designed voice becomes the voice of a speaker', async () => {
    const api = await show({
      ...sample(preview),
      'POST /api/voice_design/save': { status: 'saved', voice_id: 'd9' },
      'POST /api/save_voice_config': { status: 'saved', revision: 'r2', voices: {} },
    })
    await type('Name', 'Uncle')
    await type('Description', 'Deep.')
    await press('Make a sample')
    await expect.poll(() => form().textContent).toContain('New sample')
    const select = within(form()).getByRole('combobox', { name: 'Use for a speaker of this book' }) as HTMLSelectElement
    expect([...select.options].map(o => o.text)).toEqual(['No one', 'Кеннет', 'Ангав'])
    await fireEvent.change(select, { target: { value: 'АНГАВ' } })
    api.replies['GET /api/voice_design/list'] = [...designed, { id: 'd9', name: 'Uncle', filename: 'uncle_9.wav', description: 'Deep.', sample_text: 'x' }]
    await press('Save as new')
    await expect.poll(() => posts(api).map(p => p[0])).toEqual(
      ['POST /api/voice_design/sample', 'POST /api/voice_design/save', 'POST /api/save_voice_config'])
    const text = 'Долгая дорога вела через холмы к старому городу, где на площади уже зажигали фонари.'
    expect(posts(api)[1]![1]).toEqual({ name: 'Uncle', description: 'Deep.', sample_text: text, preview_file: 'p1.wav', language: 'Russian' })
    expect(posts(api)[2]![1]).toEqual({
      revision: 'r1', voices: { АНГАВ: { type: 'clone', ref_audio: 'designed_voices/uncle_9.wav', ref_text: text, description: 'Deep.' } },
    })
    await expect.poll(() => field('Name').value).toBe('')
  })

  it('copies the entry that is edited when no sample was made', async () => {
    const api = await show({ 'POST /api/voice_design/save': { status: 'saved', voice_id: 'd1' } })
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Edit Lady Narrator' }))
    expect([field('Name').value, field('Description').value, field('Sample it reads').value]).toEqual(['Lady Narrator', 'Warm.', 'Hello there.'])
    await type('Name', 'Lady Two')
    await press('Save as new')
    await expect.poll(() => posts(api)).toEqual([['POST /api/voice_design/save', { name: 'Lady Two', description: 'Warm.', sample_text: 'Hello there.', copy_of: 'd1' }]])
  })

  it('asks before the voice of this book changes', async () => {
    const rows = voiceRows
    const api = await show(
      { ...sample(preview), 'PUT /api/voice_design/d1': { status: 'updated', voice_id: 'd1', moved: ['КЕННЕТ'], backup: 'b', voice_revision: 'r2' } },
      rows, done(linesOf(rows)))
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Edit Lady Narrator' }))
    await press('Make a sample')
    await expect.poll(() => form().textContent).toContain('New sample')
    await press('Save changes')
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Change the voice of Кеннет?')
    expect(dialog.textContent).toContain('2 recorded lines are recorded again with it. A backup is saved first.')
    expect(posts(api)).toHaveLength(1)
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Change' }))
    await expect.poll(() => posts(api).at(-1)).toEqual(
      ['PUT /api/voice_design/d1', { name: 'Lady Narrator', description: 'Warm.', text: 'Hello there.', preview_file: 'p1.wav', language: 'Russian' }])
  })

  it('saves an edit without a new sample without asking', async () => {
    const api = await show({ 'PUT /api/voice_design/d1': { status: 'updated', voice_id: 'd1', moved: [], backup: null, voice_revision: 'r1' } })
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Edit Lady Narrator' }))
    await type('Description', 'Warmer.')
    await press('Save changes')
    await expect.poll(() => posts(api)).toEqual(
      [['PUT /api/voice_design/d1', { name: 'Lady Narrator', description: 'Warmer.', text: 'Hello there.', preview_file: null }]])
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('says why a voice was not saved', async () => {
    await show({ 'POST /api/voice_design/save': new Refused(409, { detail: 'persona generation is running' }) })
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Edit Lady Narrator' }))
    await press('Save as new')
    await screen.findByText('persona generation is running')
    expect(field('Name').value).toBe('Lady Narrator')
  })

  it('goes back to a new voice', async () => {
    await show()
    await fireEvent.click(within(row('Lady Narrator')).getByRole('button', { name: 'Edit Lady Narrator' }))
    await press('Close')
    expect(field('Name').value).toBe('')
    expect(within(form()).queryByRole('button', { name: 'Save changes' })).toBeNull()
  })
})
