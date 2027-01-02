import { fireEvent, screen, within } from '@testing-library/svelte'
import { tick } from 'svelte'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { voices } from '../../../lib/state/voices.svelte'
import { voicesView } from '../../../lib/state/voicesView.svelte'
import { resetAll } from '../../../test/app'
import { Answer, Refused } from '../../../test/fakeApi'
import { job, jobs, model, models, status, voice } from '../../../test/samples'
import { media } from '../../../test/setup'
import { article, bare, listed, made, noVoice, posts, show, TEXT } from '../../../test/voices'

beforeEach(resetAll)

const path = (label: string, what: string) => `/api/voices/${encodeURIComponent(label)}/${what}`
const panel = () => screen.getByRole('complementary', { name: 'Edit voice' })
const inPanel = () => within(panel())
const field = (name: string) => inPanel().getByRole('textbox', { name }) as HTMLTextAreaElement
const type = (name: string, value: string) => fireEvent.input(field(name), { target: { value } })
const press = (name: string | RegExp) => fireEvent.click(inPanel().getByRole('button', { name }))
const source = (name: string) => fireEvent.click(inPanel().getByRole('button', { name, pressed: false }))
const edit = (name: string) => fireEvent.click(screen.getByRole('button', { name: `Edit ${name}` }))
const disabled = (name: string | RegExp) => (inPanel().getByRole('button', { name }) as HTMLButtonElement).disabled

const done = (rows: ReturnType<typeof made>[], speakers = rows.map(r => r.name)) =>
  rows.flatMap(v =>
    Array.from({ length: v.lines }, (_, i) => ({
      uid: `${v.name}${i}`, id: i, speaker: v.name, text: 'x', instruct: '', status: 'done' as const, audio_path: null,
      has_word: true, check_blocks: false,
    })),
  ).filter(l => speakers.includes(l.speaker))

const K = 'КЕННЕТ'
const writes = { [`PUT ${path(K, 'description')}`]: (body: any) => ({ description: { ...body, voice_traits: '' } }) }
const saved = { 'POST /api/save_voice_config': { status: 'saved', revision: 'r2', voices: {} } }

describe('the panel', () => {
  it('has the speaker, the five sources and the texts, and closes', async () => {
    await show([made(K, 3)])
    await edit('Кеннет')
    expect(panel().textContent).toContain('3 lines')
    expect(panel().textContent).toContain('Where the voice comes from')
    for (const name of ['From the description', 'My recording', 'Saved voice', 'Ready-made voice', 'Same as another speaker'])
      expect(inPanel().getByRole('button', { name }).getAttribute('aria-pressed')).toBe(String(name === 'From the description'))
    expect([field('Description').value, field('Sample it reads').value]).toEqual(['Low and calm.', TEXT])
    expect(panel().textContent).toContain('Calm speech works best: the recording copies its tone.')
    expect(screen.queryByText('How the voice should sound')).toBeNull() // the column is hidden meanwhile
    await press('Close')
    await expect.poll(() => screen.queryByRole('complementary')).toBeNull()
    expect(screen.getByText('How the voice should sound')).not.toBeNull()
  })

  it('takes the focus and gives it back to the speaker', async () => {
    await show([made(K, 3), made('БЕРГ', 2)])
    await edit('Кеннет')
    expect(document.activeElement).toBe(panel())
    await edit('Берг')
    await expect.poll(() => panel().textContent).toContain('2 lines')
    expect(document.activeElement).toBe(panel())
    await press('Close')
    await expect.poll(() => document.activeElement).toBe(screen.getByRole('button', { name: 'Edit Берг' }))
  })

  it('creates the voice from what was typed last', async () => {
    const api = await show([noVoice(K, 1)], { ...writes, 'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: [K] } })
    await edit('Кеннет')
    expect(panel().textContent).toContain('No audio yet')
    expect(panel().textContent).toContain('Starts the voice model')
    await type('Description', 'High and quick.')
    await press('Create only this voice')
    await expect.poll(() => posts(api).map(p => p[0])).toEqual([`PUT ${path(K, 'description')}`, 'POST /api/voices/create'])
    expect(posts(api)[0]![1]).toEqual({ description: 'High and quick.', ref_text: TEXT })
    expect(posts(api)[1]![1]).toEqual({ speakers: [K] })
  })

  it('writes what is typed after 800 ms', async () => {
    const api = await show([noVoice(K, 1)], writes)
    await edit('Кеннет')
    vi.useFakeTimers()
    try {
      await type('Description', 'High.')
      await vi.advanceTimersByTimeAsync(700)
      await type('Description', 'Higher.')
      await vi.advanceTimersByTimeAsync(700)
      expect(posts(api)).toEqual([])
      await vi.advanceTimersByTimeAsync(100)
    } finally {
      vi.useRealTimers()
    }
    await expect.poll(() => posts(api)).toEqual([[`PUT ${path(K, 'description')}`, { description: 'Higher.', ref_text: TEXT }]])
  })

  it('writes no empty text, and creates nothing from it', async () => {
    const api = await show([noVoice(K, 1)], writes)
    await edit('Кеннет')
    await type('Description', '  ')
    expect(panel().textContent).toContain('Write something here.')
    expect(disabled('Create only this voice')).toBe(true)
    await press('Done')
    await expect.poll(() => screen.queryByRole('complementary')).toBeNull()
    expect(posts(api)).toEqual([])
  })

  it('keeps what was typed when another row is opened', async () => {
    const other = noVoice('БЕРГ', 1, { description: { description: 'Old.', ref_text: 'Berg reads.' } })
    const api = await show([noVoice(K, 2), other], writes)
    await edit('Кеннет')
    await type('Description', 'High.')
    await edit('Берг')
    await expect.poll(() => field('Description').value).toBe('Old.')
    expect(field('Sample it reads').value).toBe('Berg reads.')
    expect(posts(api)).toEqual([[`PUT ${path(K, 'description')}`, { description: 'High.', ref_text: TEXT }]])
  })

  it('stays open with what was typed when it cannot be saved', async () => {
    const api = await show([noVoice(K, 1)], {
      [`PUT ${path(K, 'description')}`]: new Refused(409, { detail: 'Another process is saving the descriptions.' }),
    })
    await edit('Кеннет')
    await type('Description', 'High.')
    await press('Close')
    await expect.poll(() => posts(api).length).toBe(1)
    await tick()
    expect(field('Description').value).toBe('High.')
    await screen.findByText('Another process is saving the descriptions.')
  })

  it('writes what was typed when the screen is left', async () => {
    const api = await show([noVoice(K, 1)], writes)
    await edit('Кеннет')
    await type('Description', 'High.')
    location.hash = '#/book'
    window.dispatchEvent(new HashChangeEvent('hashchange'))
    await expect.poll(() => posts(api)).toEqual([[`PUT ${path(K, 'description')}`, { description: 'High.', ref_text: TEXT }]])
  })

  it('takes the texts of a describe run while nothing was typed', async () => {
    const api = await show([bare('NARRATOR', 1)], { 'GET /api/project/status': status({ lines: 1, narration: { mode: 'single', narrator: 'NARRATOR' } }) })
    await edit('Narrator')
    expect(field('Description').value).toBe('')
    api.replies['GET /api/voices'] = listed([noVoice('NARRATOR', 1, { description: { description: 'By the model.', ref_text: 'It reads.' } })])
    await voices.refresh()
    await tick()
    expect([field('Description').value, field('Sample it reads').value]).toEqual(['By the model.', 'It reads.'])
    expect(posts(api)).toEqual([])
  })

  it('restores the texts of the model', async () => {
    const by = { description: 'By the model.', ref_text: TEXT }
    const row = noVoice(K, 1, { description: { description: 'Mine.', ref_text: TEXT, edited: true, by_model: by } })
    const api = await show([row], writes)
    await edit('Кеннет')
    await press("Restore the model's text")
    expect(field('Description').value).toBe('By the model.')
    await expect.poll(() => posts(api)).toEqual([[`PUT ${path(K, 'description')}`, by]])
    await expect.poll(() => inPanel().queryByRole('button', { name: "Restore the model's text" })).toBeNull()
  })
})

describe('a voice that is there', () => {
  const version = { id: 'v2', ref_audio: `designed_voices/k2.wav`, ref_text: TEXT, description: 'Low.', made_at: '', seconds: 9 }

  it('compares a new version with the current voice', async () => {
    const rows = [made(K, 2, { version })]
    const api = await show(rows, { [`POST ${path(K, 'version')}`]: { backup: 'b', voice_revision: 'r2' } }, done(rows))
    await edit('Кеннет')
    expect(panel().textContent).toContain('Current voice')
    expect(panel().textContent).toContain('New version')
    expect(panel().textContent).toContain('If you use it, 2 recorded lines of Кеннет are recorded again at the next start of Recording.')
    await fireEvent.click(inPanel().getByRole('button', { name: 'Play the new version of Кеннет' }))
    expect(media.sound!.getAttribute('src')).toBe('/designed_voices/k2.wav')
    await fireEvent.click(inPanel().getByRole('button', { name: 'Play the current voice of Кеннет' }))
    expect(media.sound!.getAttribute('src')).toBe(`/designed_voices/${encodeURIComponent(K)}.wav`)
    expect(inPanel().getByRole('slider')).not.toBeNull()
    await press('Use this one')
    await expect.poll(() => posts(api)).toEqual([[`POST ${path(K, 'version')}`, { id: 'v2' }]])
    await screen.findByText('Кеннет has the new voice. 2 recorded lines wait to be recorded again.')
  })

  it('keeps the current one', async () => {
    const api = await show([made(K, 1, { version })], { [`DELETE ${path(K, 'version')}`]: { voice_revision: 'r2' } })
    await edit('Кеннет')
    await press('Keep this one')
    await expect.poll(() => posts(api)).toEqual([[`DELETE ${path(K, 'version')}?id=v2`, null]])
  })

  it.each([
    [1, 'If you use it, 1 recorded line of Берг is recorded again at the next start of Recording.'],
    [0, ''],
  ])('says how many recorded lines a new voice costs: %i', async (recorded, sentence) => {
    const rows = [made('БЕРГ', 1, { version })]
    await show(rows, {}, recorded ? done(rows) : undefined)
    await edit('Берг')
    expect(panel().textContent!.includes('If you use it')).toBe(!!recorded)
    if (sentence) expect(panel().textContent).toContain(sentence)
  })

  it('makes a new version of exactly this voice', async () => {
    const api = await show([made(K, 2), made('БЕРГ', 1)], { 'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: [K] } })
    await edit('Кеннет')
    api.replies['GET /api/jobs'] = jobs({ active: [job({ id: 'c1', kind: 'voices', title: 'Creating the voices' })] })
    await press('Make a new version')
    await expect.poll(() => posts(api)).toEqual([['POST /api/voices/create', { speakers: [K] }]])
    await expect.poll(() => panel().textContent).toContain('Making a new version. See the progress at the top.')
    expect(inPanel().queryByRole('button', { name: 'Make a new version' })).toBeNull()
  })

  it('says that the first voice is being made', async () => {
    const api = await show([noVoice(K, 1)], { 'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: [K] } })
    await edit('Кеннет')
    api.replies['GET /api/jobs'] = jobs({ active: [job({ id: 'c1', kind: 'voices' })] })
    await press('Create only this voice')
    await expect.poll(() => panel().textContent).toContain('Creating this voice. See the progress at the top.')
  })

  it('names a ready-made voice that has no sound', async () => {
    const ready = voice({ name: K, lines: 1, has_voice: true, route: { engine: 'qwen_custom' }, config: { type: 'custom', voice: 'Uncle_fu' } })
    await show([ready])
    await edit('Кеннет')
    await source('From the description')
    expect(panel().textContent).toContain('Ready-made voice, Uncle Fu')
    expect(panel().textContent).not.toContain('0:00')
    expect(disabled('Play the current voice of Кеннет')).toBe(true)
  })

  it('keeps the voice for other books', async () => {
    const api = await show([made(K, 2)], {
      [`POST ${path(K, 'keep')}`]: { status: 'saved', voice_id: 'x' },
      'GET /api/voice_design/list': [],
      'GET /api/clone_voices/list': [],
    })
    await edit('Кеннет')
    await press('Keep this voice for other books')
    const dialog = await screen.findByRole('dialog')
    const name = within(dialog).getByRole('textbox', { name: 'Name' }) as HTMLInputElement
    expect(name.value).toBe('Кеннет')
    await fireEvent.input(name, { target: { value: 'Aunt May' } })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Keep it' }))
    await expect.poll(() => posts(api)).toEqual([[`POST ${path(K, 'keep')}`, { name: 'Aunt May' }]])
    await screen.findByText('Aunt May is in Saved voices now.')
  })
})

describe('a sample that was heard differently', () => {
  const take = (n: number, match: number) => ({
    audio: `designed_voices/takes/${n}.wav`, match, seconds: 9, text: TEXT, heard_text: `heard ${n}`,
    said: [['Одно', 'same'], ['длинное', 'missing']], heard: [[`Услышано${n}`, 'extra']],
  })
  const row = made(K, 2, { sample_check: { takes: [take(1, 0.76), take(2, 0.71)] } as never })

  it('fixes a sample', async () => {
    const api = await show([row], { [`POST ${path(K, 'ref_check')}`]: { status: 'ok' } })
    await fireEvent.click(within(article('Кеннет')).getByRole('button', { name: 'Fix' }))
    expect(panel().textContent).toContain('Listen and choose the try to use.')
    expect(panel().textContent).not.toContain('Where the voice comes from')
    expect(panel().textContent).toContain('Try 1')
    expect(panel().textContent).toContain('76% match')
    expect(panel().textContent).toContain('71% match')
    await fireEvent.click(inPanel().getByRole('button', { name: 'Play try 2 of Кеннет' }))
    expect(media.sound!.getAttribute('src')).toBe('/designed_voices/takes/2.wav')
    await fireEvent.click(inPanel().getByRole('radio', { name: 'Use try 2' }))
    expect(panel().textContent).toContain('Услышано2')
    expect([...panel().querySelectorAll('.differs')].map(e => e.textContent)).toEqual(['длинное', 'Услышано2'])
    await fireEvent.click(inPanel().getByRole('radio', { name: 'What was heard' }))
    await press('Use this')
    await expect.poll(() => posts(api)).toEqual([
      [`POST ${path(K, 'ref_check')}`, { take: 1, use: 'heard', ref_audio: `designed_voices/${K}.wav` }],
    ])
    await expect.poll(() => panel().textContent).toContain('Where the voice comes from')
  })
})

describe('another source', () => {
  it('uses a recording with its words', async () => {
    const api = await show([made(K, 2)], {
      ...saved,
      'GET /api/clone_voices/list': [],
      'GET /api/voice_design/list': [],
      'POST /api/clone_voices/upload': { status: 'uploaded', voice_id: 'r1', filename: 'me_1.wav' },
      'PUT /api/clone_voices/r1': { status: 'updated', voice_id: 'r1' },
    })
    await edit('Кеннет')
    await source('My recording')
    expect(panel().textContent).toContain('One person, calm speech, 30 seconds at most. WAV, MP3, FLAC or OGG.')
    expect(posts(api)).toEqual([]) // choosing a source changes nothing
    const input = panel().querySelector('input[type="file"]') as HTMLInputElement
    await fireEvent.change(input, { target: { files: [new File(['x'], 'me.wav')] } })
    await expect.poll(() => inPanel().queryByRole('button', { name: 'Play the recording' })).not.toBeNull()
    expect(disabled('Use this voice')).toBe(true)
    await type('What it says, word for word', 'These words.')
    expect(disabled('Use this voice')).toBe(false)
    await press('Use this voice')
    await expect.poll(() => posts(api).map(p => p[0])).toEqual(
      ['POST /api/clone_voices/upload', 'POST /api/save_voice_config', 'PUT /api/clone_voices/r1'])
    expect(posts(api)[1]![1]).toEqual({
      revision: 'r1', voices: { [K]: { type: 'clone', ref_audio: 'clone_voices/me_1.wav', ref_text: 'These words.' } },
    })
    expect(posts(api)[2]![1]).toEqual({ name: 'me', sample_text: 'These words.' })
  })

  it('asks before a recording is deleted', async () => {
    const own = made(K, 2, { config: { type: 'clone', ref_audio: 'clone_voices/me.wav', ref_text: 'These words.' } })
    const api = await show([own], {
      'GET /api/clone_voices/list': [{ id: 'r1', name: 'Me', filename: 'me.wav', sample_text: 'These words.', seconds: 9 }],
      'DELETE /api/clone_voices/r1': { status: 'deleted' },
    })
    await edit('Кеннет')
    await expect.poll(() => inPanel().queryByRole('button', { name: 'Delete the recording' })).not.toBeNull()
    await press('Delete the recording')
    let dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Delete Me?')
    expect(dialog.textContent).toContain('Voices of this book that use it keep their sound. This cannot be undone.')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(posts(api)).toEqual([])
    expect(inPanel().queryByRole('button', { name: 'Play the recording' })).not.toBeNull()
    await press('Delete the recording')
    dialog = await screen.findByRole('dialog')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await expect.poll(() => posts(api).map(p => p[0])).toEqual(['DELETE /api/clone_voices/r1'])
    await expect.poll(() => inPanel().queryByRole('button', { name: 'Play the recording' })).toBeNull()
  })

  it('takes the path of a file on this PC', async () => {
    const api = await show([made(K, 2)], { ...saved, 'GET /api/clone_voices/list': [], 'GET /api/voice_design/list': [] })
    await edit('Кеннет')
    await source('My recording')
    await fireEvent.input(inPanel().getByRole('textbox', { name: 'Path of a file on this PC' }), { target: { value: 'D:\\me.wav' } })
    await type('What it says, word for word', 'These words.')
    await press('Use this voice')
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/save_voice_config', { revision: 'r1', voices: { [K]: { type: 'clone', ref_audio: 'D:\\me.wav', ref_text: 'These words.' } } }],
    ])
  })

  it('asks before recorded lines take another voice', async () => {
    const rows = [made(K, 2)]
    const api = await show(rows, { ...saved, 'GET /api/capabilities': { languages: [], clone_engines: [], voice_types: [], tts_modes: [], preset_voices: ['Aiden', 'Ono_anna'] } }, done(rows))
    await edit('Кеннет')
    await source('Ready-made voice')
    const select = inPanel().getByRole('combobox', { name: 'Voice' }) as HTMLSelectElement
    expect([...select.options].map(o => o.text)).toEqual(['Aiden', 'Ono Anna'])
    await fireEvent.change(select, { target: { value: 'Ono_anna' } })
    const style = inPanel().getByRole('textbox', { name: 'Style' }) as HTMLInputElement
    expect(style.placeholder).toBe('e.g. refined aristocratic tone, heavy Scottish accent')
    await fireEvent.input(style, { target: { value: 'Slow.' } })
    await press('Use this voice')
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Change the voice of Кеннет?')
    expect(dialog.textContent).toContain('2 recorded lines are recorded again with it.')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Change' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/save_voice_config', { revision: 'r1', voices: { [K]: { type: 'custom', voice: 'Ono_anna', character_style: 'Slow.' } } }],
    ])
  })

  it('says that a ready-made voice is recorded inside Knyholos', async () => {
    const inside = model({ id: 'inside', name: 'Models inside Knyholos', state: 'closed', gb: null })
    await show([made(K, 2)], { 'GET /api/models': models({ models: [...models().models, inside] }) })
    await edit('Кеннет')
    await source('Ready-made voice')
    await expect.poll(() => panel().textContent).toContain('Recorded with the models inside Knyholos.')
  })

  it('uses a saved voice, and asks for the words of a recording without them', async () => {
    const api = await show([made(K, 2)], {
      ...saved,
      'GET /api/voice_design/list': [{ id: 'd1', name: 'Lady Narrator', filename: 'lady.wav', description: 'Warm.', sample_text: 'Hello.' }],
      'GET /api/clone_voices/list': [{ id: 'r1', name: 'my_voice.wav', filename: 'me.wav', seconds: 18 }],
      'PUT /api/clone_voices/r1': { status: 'updated', voice_id: 'r1' },
    })
    await edit('Кеннет')
    await source('Saved voice')
    await expect.poll(() => panel().textContent).toContain('Lady Narrator')
    expect(panel().textContent).toContain('Designed by you')
    expect(panel().textContent).toContain('Your recording')
    expect(disabled('Use this voice')).toBe(true)
    await fireEvent.click(inPanel().getByRole('radio', { name: 'Use my_voice.wav' }))
    expect(disabled('Use this voice')).toBe(true)
    await type('What it says, word for word', 'My words.')
    await press('Use this voice')
    await expect.poll(() => posts(api).map(p => p[0])).toEqual(['POST /api/save_voice_config', 'PUT /api/clone_voices/r1'])
    expect((posts(api)[0]![1] as any).voices[K]).toEqual(
      { type: 'clone', ref_audio: 'clone_voices/me.wav', ref_text: 'My words.', description: '' })
    await fireEvent.click(inPanel().getByRole('radio', { name: 'Use Lady Narrator' }))
    expect(inPanel().queryByRole('textbox', { name: 'What it says, word for word' })).toBeNull()
    await press('Use this voice')
    await expect.poll(() => posts(api).length).toBe(3)
    expect((posts(api)[2]![1] as any).voices[K]).toEqual(
      { type: 'clone', ref_audio: 'designed_voices/lady.wav', ref_text: 'Hello.', description: 'Warm.' })
    await press('Design a new voice')
    expect(location.hash).toBe('#/saved-voices')
  })

  it('offers no circle of aliases', async () => {
    const alias = voice({ name: 'АНДАН', lines: 1, has_voice: true, config: { alias_of: 'БЕРГ' } })
    await show([made('БЕРГ', 3), alias, made('ЦИВ', 2)])
    await edit('Берг')
    await source('Same as another speaker')
    const select = inPanel().getByRole('combobox', { name: 'Use the voice of' }) as HTMLSelectElement
    expect([...select.options].map(o => o.text)).toEqual(['Цив'])
    expect(panel().textContent).toContain('For one person who has two names in the script.')
  })

  it('ends the alias when another source is chosen', async () => {
    const alias = voice({ name: 'АНДАН', lines: 1, has_voice: true, config: { alias_of: 'БЕРГ' }, description: { description: 'Low.', ref_text: TEXT } })
    const api = await show([made('БЕРГ', 3), alias, made('ЦИВ', 2)], {
      ...saved, 'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: ['АНДАН'] },
    })
    // The list has the revision of the save, as the app's.
    api.replies['GET /api/voices'] = () =>
      new Answer([made('БЕРГ', 3), alias, made('ЦИВ', 2)], { 'X-Voices-Revision': posts(api).length ? 'r2' : 'r1' })
    await edit('Андан')
    expect(inPanel().getByRole('button', { name: 'Same as another speaker' }).getAttribute('aria-pressed')).toBe('true')
    const select = inPanel().getByRole('combobox', { name: 'Use the voice of' }) as HTMLSelectElement
    expect(select.value).toBe('БЕРГ')
    await fireEvent.change(select, { target: { value: 'ЦИВ' } })
    await press('Use this voice')
    await expect.poll(() => posts(api)).toEqual([['POST /api/save_voice_config', { revision: 'r1', voices: { АНДАН: { alias_of: 'ЦИВ' } } }]])
    await source('From the description')
    await press('Create only this voice')
    await expect.poll(() => posts(api).slice(1)).toEqual([
      ['POST /api/save_voice_config', { revision: 'r2', voices: { АНДАН: { alias_of: null } } }],
      ['POST /api/voices/create', { speakers: ['АНДАН'] }],
    ])
  })

  it('keeps the panel open when the voice is refused', async () => {
    const api = await show([made('БЕРГ', 3), made('ЦИВ', 2)], {
      'POST /api/save_voice_config': new Refused(422, { detail: 'БЕРГ: its alias leads to ЦИВ, but ЦИВ has no voice' }),
    })
    await edit('Берг')
    await source('Same as another speaker')
    await press('Use this voice')
    await expect.poll(() => panel().textContent).toContain('ЦИВ has no voice')
    expect(posts(api)).toHaveLength(1)
    await source('From the description')
    expect(panel().textContent).not.toContain('ЦИВ has no voice') // it was about the other source
  })
})

describe('what is typed', () => {
  it('stays when the voice changes meanwhile', async () => {
    const api = await show([noVoice(K, 1)], writes)
    await edit('Кеннет')
    await type('Description', 'Mine ')
    api.replies['GET /api/voices'] = listed([noVoice(K, 1, { description: { description: 'Other.', ref_text: TEXT } })])
    await voices.refresh()
    await tick()
    expect(field('Description').value).toBe('Mine ')
    expect(voicesView.edit).toBe(K)
  })

  it('keeps a space that the server took off', async () => {
    const api = await show([noVoice(K, 1)], {
      [`PUT ${path(K, 'description')}`]: (body: any) => ({ description: { ...body, description: body.description.trim() } }),
    })
    await edit('Кеннет')
    api.replies['GET /api/voices'] = listed([noVoice(K, 1, { description: { description: 'Low and', ref_text: TEXT } })])
    vi.useFakeTimers()
    try {
      await type('Description', 'Low and ')
      await vi.advanceTimersByTimeAsync(800)
    } finally {
      vi.useRealTimers()
    }
    await expect.poll(() => posts(api).length).toBe(1)
    await expect.poll(() => api.calls.filter(c => c.path === '/api/voices').length).toBeGreaterThan(1)
    await tick()
    expect(field('Description').value).toBe('Low and ')
  })
})
