import { fireEvent, screen, within } from '@testing-library/svelte'
import { tick } from 'svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import { voices } from '../../lib/state/voices.svelte'
import { resetAll } from '../../test/app'
import { Answer, Refused } from '../../test/fakeApi'
import { config, job, jobs, status, voice } from '../../test/samples'
import { media } from '../../test/setup'
import { article, bare, made, noVoice, posts, show, TEXT } from '../../test/voices'

beforeEach(resetAll)

const button = (name: string | RegExp) => screen.getByRole('button', { name })
const stages = () => screen.getByRole('region', { name: 'Making the voices' })
const single = status({ lines: 2, narration: { mode: 'single', narrator: 'NARRATOR' } })

describe('the voices of the book', () => {
  it('cannot create before every voice is described', async () => {
    await show([noVoice('АНГАВ', 3), noVoice('БЕРГ', 2), bare('ЦИВ', 1)])
    expect(screen.queryByRole('button', { name: /^Create/ })).toBeNull()
    expect(button('Describe the other voice')).not.toBeNull()
    expect(screen.getByText('Opens after Describe')).not.toBeNull()
    expect(screen.getByText('Opens after Create')).not.toBeNull()
    expect(stages().textContent).toContain('2 of 3 described')
    expect(screen.getByText('The text model first writes how each speaker should sound.')).not.toBeNull()
  })

  it('has a row for each speaker, the one with the most lines first', async () => {
    await show([noVoice('ЦИВ', 1), made('БЕРГ', 5), bare('АНГАВ', 2)])
    expect(screen.getAllByRole('article').map(a => a.getAttribute('aria-label'))).toEqual(['Берг', 'Ангав', 'Цив'])
    const berg = article('Берг')
    expect(berg.textContent).toContain('5 lines')
    expect(berg.textContent).toContain('Not heard yet')
    expect(berg.textContent).toContain('Low and calm.')
    expect((within(berg).getByRole('button', { name: 'Play Берг' }) as HTMLButtonElement).disabled).toBe(false)
    expect((within(article('Цив')).getByRole('button', { name: 'Play Цив' }) as HTMLButtonElement).disabled).toBe(true)
    const angav = article('Ангав')
    expect(angav.textContent).toContain('The text model will write how this speaker should sound.')
    expect(angav.textContent).toContain('It will also pick a passage of the book for the sample.')
    expect((within(angav).getByRole('button', { name: 'Edit Ангав' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('goes on with those that are missing', async () => {
    const api = await show([made('АНГАВ', 3), noVoice('БЕРГ', 2), noVoice('ЦИВ', 1)], {
      'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: ['БЕРГ', 'ЦИВ'] },
    })
    expect(stages().textContent).toContain('1 of 3 made')
    expect(screen.getByText('Read the descriptions and correct what is wrong.')).not.toBeNull()
    await fireEvent.click(button('Create the other 2 voices'))
    await expect.poll(() => posts(api)).toEqual([['POST /api/voices/create', { speakers: null }]])
  })

  it('has no button while the voices are made, and waits for other work', async () => {
    const api = await show([noVoice('АНГАВ', 1)], { 'GET /api/jobs': jobs({ active: [job({ kind: 'voices', title: 'Creating the voices' })] }) })
    await expect.poll(() => screen.queryByRole('button', { name: /^Create/ })).toBeNull()
    api.replies['GET /api/jobs'] = jobs({
      active: [job({ id: 'r', kind: 'render', title: 'Recording the lines' })],
      ended: { voices: job({ kind: 'voices', state: 'succeeded' }) },
    })
    const { jobs: store } = await import('../../lib/state/jobs.svelte')
    await store.refresh()
    await tick()
    expect((button('Create 1 voice') as HTMLButtonElement).disabled).toBe(true)
    expect(stages().textContent).toContain('Waits: recording the lines is running')
  })

  it('shows what is done, and says when all are heard', async () => {
    const { heard } = await import('../../lib/state/heard.svelte')
    await show([made('АНГАВ', 3), made('БЕРГ', 2)])
    expect(screen.getByText('Press play on a voice and follow the words.')).not.toBeNull()
    expect(stages().textContent).toContain('2 of 2 described')
    expect(stages().textContent).toContain('2 of 2 made')
    expect(stages().textContent).toContain('2 not heard yet')
    heard.add('designed_voices/АНГАВ.wav')
    heard.add('designed_voices/БЕРГ.wav')
    await tick()
    expect(stages().textContent).toContain('All heard')
    expect(button('Listen one by one')).not.toBeNull()
  })

  it('does not wait for a recording that the page cannot play', async () => {
    const own = { type: 'clone', ref_audio: 'D:\\me.wav', ref_text: TEXT }
    await show([made('АНГАВ', 3, { config: own })])
    expect(article('Ангав').textContent).toContain('Your recording')
    expect((button('Play Ангав') as HTMLButtonElement).disabled).toBe(true)
    expect(stages().textContent).toContain('All heard')
    expect(document.querySelector('footer')!.textContent).not.toContain('not heard yet')
    expect(screen.queryByRole('button', { name: 'Listen one by one' })).toBeNull()
  })

  it('marks the phrase that is read, only in the row that plays', async () => {
    await show([made('АНГАВ', 3), made('БЕРГ', 2)])
    await fireEvent.click(button('Play Берг'))
    media.sound!.currentTime = 9
    media.sound!.dispatchEvent(new Event('timeupdate'))
    await tick()
    const marked = (name: string) => [...article(name).querySelectorAll('.now')].map(e => e.textContent).join('')
    expect(marked('Берг')).toBe('Второе длинное предложение.')
    expect(marked('Ангав')).toBe('')
    expect(within(article('Берг')).getByRole('slider', { name: 'Position in the sample' })).not.toBeNull()
    expect(within(article('Ангав')).queryByRole('slider')).toBeNull()
  })

  it('has three lines of a long text until it is played or shown in full', async () => {
    await show([made('АНГАВ', 3)])
    const clamped = () => article('Ангав').querySelectorAll('.clamp').length
    expect(clamped()).toBe(2) // the description and the sample
    await fireEvent.click(button('Show full text'))
    expect(clamped()).toBe(0)
    await fireEvent.click(button('Shorten'))
    await fireEvent.click(button('Play Ангав'))
    expect(clamped()).toBe(0)
  })

  it('shows an alias with the voice that it uses', async () => {
    await show([made('АНГАВ', 3), voice({ name: 'АНДАН', lines: 1, has_voice: true, config: { alias_of: 'АНГАВ' } })])
    const alias = article('Андан')
    expect(alias.textContent).toContain('Same voice as Ангав')
    expect(alias.textContent).toContain('Low and calm.')
    expect(alias.querySelector('.sub-text')!.textContent).toContain('Low and calm.')
    await fireEvent.click(within(alias).getByRole('button', { name: 'Play Андан' }))
    expect(media.sound!.getAttribute('src')).toBe('/designed_voices/%D0%90%D0%9D%D0%93%D0%90%D0%92.wav')
  })

  it('shows which words were heard differently', async () => {
    const words = TEXT.split(' ').map((w, i): [string, string] => [w, i === 1 ? 'missing' : 'same'])
    const heardWords: [string, string][] = [['Одно', 'same'], ['длинно', 'extra']]
    const check = { takes: [{ audio: 'designed_voices/takes/1.wav', match: 0.764, seconds: 9, text: TEXT, heard_text: 'Одно длинно', said: words, heard: heardWords }] }
    const api = await show([made('АНГАВ', 3, { sample_check: check }), made('БЕРГ', 2)], {
      'POST /api/voices/%D0%90%D0%9D%D0%93%D0%90%D0%92/ref_check': { status: 'ok' },
    })
    const row = article('Ангав')
    expect(row.textContent).toContain('Sample to check')
    expect(row.textContent).toContain('The check heard this sample differently: 76% match.')
    expect([...row.querySelectorAll('.differs')].map(e => e.textContent)).toEqual(['длинное', 'длинно'])
    expect(within(row).getByRole('button', { name: 'Fix' })).not.toBeNull()
    await fireEvent.click(within(row).getByRole('button', { name: 'It is fine' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/voices/%D0%90%D0%9D%D0%93%D0%90%D0%92/ref_check', { take: 0, use: 'script', ref_audio: 'designed_voices/АНГАВ.wav' }],
    ])
  })

  it('has the items to check in the footer, and jumps to them', async () => {
    const check = { takes: [{ audio: 'a.wav', match: 0.5, seconds: 1, text: TEXT, heard_text: '', said: [], heard: [] }] }
    await show([made('АНГАВ', 3, { sample_check: check }), made('БЕРГ', 2, { similar: ['ЦИВ'] }), made('ЦИВ', 1, { similar: ['БЕРГ'] })])
    const footer = document.querySelector('footer')!
    expect(footer.textContent).toContain('To check: 2')
    await fireEvent.click(within(footer).getByRole('button', { name: 'Next' }))
    expect(footer.textContent).toContain('To check: 1 of 2')
    expect(article('Ангав').getAttribute('data-marked')).toBe('yes')
    await fireEvent.click(within(footer).getByRole('button', { name: 'Next' }))
    expect(article('Цив').getAttribute('data-marked')).toBe('yes')
  })

  it('asks who is the same person once', async () => {
    const api = await show(
      [made('АНГАВ', 3, { similar: ['АНДАН'] }), made('АНДАН', 2, { similar: ['АНГАВ'] })],
      { 'POST /api/save_voice_config': { status: 'saved', revision: 'r2', voices: {} } },
    )
    expect(screen.getAllByText(/May be the same person as/).map(e => e.textContent)).toEqual(['May be the same person as Ангав.'])
    const andan = article('Андан')
    api.replies['GET /api/voices'] = new Answer(
      [made('АНГАВ', 3, { similar: ['АНДАН'] }), made('АНДАН', 2, { similar: ['АНГАВ'] })], { 'X-Voices-Revision': 'r2' })
    expect(andan.textContent).toContain('May be the same person as Ангав.')
    await fireEvent.click(within(andan).getByRole('button', { name: 'Different person' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/save_voice_config', { revision: 'r1', voices: { АНДАН: { not_same_as: ['АНГАВ'] } } }],
    ])
    await fireEvent.click(within(andan).getByRole('button', { name: 'Same person' }))
    await expect.poll(() => posts(api).length).toBe(2)
    expect(posts(api)[1]).toEqual(['POST /api/save_voice_config', { revision: 'r2', voices: { АНДАН: { alias_of: 'АНГАВ' } } }])
  })

  it('asks who is the same person once there is a voice to share', async () => {
    const api = await show([noVoice('АНГАВ', 3, { similar: ['АНДАН'] }), noVoice('АНДАН', 2, { similar: ['АНГАВ'] })])
    expect(screen.queryByText(/May be the same person as/)).toBeNull()
    expect(document.querySelector('footer')!.textContent).not.toContain('To check')
    api.replies['GET /api/voices'] = new Answer(
      [made('АНГАВ', 3, { similar: ['АНДАН'] }), noVoice('АНДАН', 2, { similar: ['АНГАВ'] })], { 'X-Voices-Revision': 'r2' })
    await voices.refresh()
    await tick()
    expect(article('Андан').textContent).toContain('May be the same person as Ангав.')
    expect(document.querySelector('footer')!.textContent).toContain('To check: 1')
  })

  it('asks before recorded lines take another voice', async () => {
    const rows = [made('АНГАВ', 3), made('АНДАН', 2, { similar: ['АНГАВ'] })]
    const lines = rows.flatMap(v => Array.from({ length: v.lines }, (_, i) => ({ uid: `${v.name}${i}`, id: i, speaker: v.name, text: 'x', instruct: '', status: 'done' as const, audio_path: null, has_word: true, check_blocks: false })))
    const api = await show(rows, { 'POST /api/save_voice_config': { status: 'saved', revision: 'r2', voices: {} } }, lines)
    await fireEvent.click(button('Same person'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Use the voice of Ангав for Андан?')
    expect(dialog.textContent).toContain('2 recorded lines are recorded again with it.')
    expect(posts(api)).toEqual([])
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Use it' }))
    await expect.poll(() => posts(api).length).toBe(1)
  })
})

describe('the book of one narrator', () => {
  it('can be given a voice', async () => {
    const lines = [
      { uid: 'a', id: 0, speaker: 'NARRATOR', text: 'Первое предложение книги, которое довольно длинное и тянется.', instruct: '', status: 'pending' as const, audio_path: null, has_word: true, check_blocks: false },
      { uid: 'b', id: 1, speaker: 'NARRATOR', text: 'Второе.', instruct: '', status: 'pending' as const, audio_path: null, has_word: true, check_blocks: false },
    ]
    await show([bare('NARRATOR', 2)], { 'GET /api/project/status': single }, lines)
    expect(stages().textContent).toContain('Write how the narrator should sound')
    expect(screen.queryByRole('button', { name: /^Describe/ })).toBeNull()
    expect((button('Edit Narrator') as HTMLButtonElement).disabled).toBe(false)
    expect(screen.getByText('Write how the narrator should sound.')).not.toBeNull()
    expect(document.querySelector('.voices')!.textContent).not.toMatch(/text model|It will also pick/)
    await fireEvent.click(button('Write it'))
    const panel = screen.getByRole('complementary', { name: 'Edit voice' })
    expect((within(panel).getByRole('textbox', { name: 'Description' }) as HTMLTextAreaElement).value).toBe('')
    expect((within(panel).getByRole('textbox', { name: 'Sample it reads' }) as HTMLTextAreaElement).value).toBe(
      'Первое предложение книги, которое довольно длинное и тянется. Второе.')
  })

  it('is described by the text of the settings', async () => {
    const settings = config({ generation: { character_guide_section_chars: 0, narrator_voice_description: 'Warm.' } })
    await show([bare('NARRATOR', 2)], { 'GET /api/project/status': single, 'GET /api/config': settings })
    expect(await screen.findByRole('button', { name: 'Describe 1 voice' })).not.toBeNull()
    expect(stages().textContent).toContain('Needs no model')
    expect(document.querySelector('.voices')!.textContent).not.toMatch(/text model|It will also pick/)
  })
})

describe('make again', () => {
  const rows = [made('АНГАВ', 3), made('БЕРГ', 2), noVoice('ЦИВ', 1), bare('ДАНА', 1), voice({ name: 'ЕВА', lines: 1, has_voice: true, config: { alias_of: 'АНГАВ' } })]
  const versions = { 'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: [] } }
  const menu = async (item: RegExp) => {
    await fireEvent.click(button('Make again'))
    await fireEvent.click(screen.getByRole('menuitem', { name: item }))
  }

  it('opens and closes by the keyboard', async () => {
    await show([made('АНГАВ', 3)])
    const opener = button('Make again')
    await fireEvent.keyDown(opener, { key: 'ArrowDown' })
    const items = screen.getAllByRole('menuitem')
    expect(items.map(i => i.textContent!.replace(/\s+/g, ' ').trim())).toEqual([
      'Choose voices to make again New versions of the voices you tick',
      'Make the voice again New versions of every voice',
      'Describe all voices again The text model writes new descriptions',
    ])
    await expect.poll(() => document.activeElement).toBe(items[0])
    await fireEvent.keyDown(items[0]!, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(items[1])
    await fireEvent.keyDown(items[1]!, { key: 'ArrowUp' })
    await fireEvent.keyDown(items[0]!, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(items[2])
    await fireEvent.keyDown(items[2]!, { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(opener)
    await fireEvent.keyDown(opener, { key: 'ArrowUp' })
    await expect.poll(() => document.activeElement).toBe(screen.getAllByRole('menuitem')[2])
  })

  it('is not there before there is a voice', async () => {
    await show([noVoice('АНГАВ', 1)])
    expect(screen.queryByRole('button', { name: 'Make again' })).toBeNull()
  })

  it('makes new versions only of the chosen voices', async () => {
    const api = await show(rows, versions)
    await menu(/Choose voices to make again/)
    expect(screen.getByText('Tick the voices that should get a new version.')).not.toBeNull()
    expect(screen.getByText('0 voices chosen')).not.toBeNull()
    expect((button(/^Make 0 new versions/) as HTMLButtonElement).disabled).toBe(true)
    const tick = (name: string) => screen.queryByRole('checkbox', { name: `Make a new version of ${name}` })
    expect([tick('Дана'), tick('Ева')]).toEqual([null, null])
    await fireEvent.click(tick('Берг')!)
    await fireEvent.click(tick('Ангав')!)
    expect(screen.getByText('2 voices chosen')).not.toBeNull()
    await fireEvent.click(button('Make 2 new versions'))
    await expect.poll(() => posts(api)).toEqual([['POST /api/voices/create', { speakers: ['АНГАВ', 'БЕРГ'] }]])
    await expect.poll(() => screen.queryByText('2 voices chosen')).toBeNull()
  })

  it('edits a voice while others are chosen, and makes them from what was typed', async () => {
    const url = `/api/voices/${encodeURIComponent('БЕРГ')}/description`
    const api = await show(rows, { ...versions, [`PUT ${url}`]: (body: any) => ({ description: { ...body, voice_traits: '' } }) })
    await menu(/Choose voices to make again/)
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Make a new version of Берг' }))
    await fireEvent.click(button('Edit Берг'))
    const panel = screen.getByRole('complementary', { name: 'Edit voice' })
    expect(screen.getByText('1 voice chosen')).not.toBeNull()
    await fireEvent.input(within(panel).getByRole('textbox', { name: 'Description' }), { target: { value: 'High.' } })
    await fireEvent.click(button('Make 1 new version'))
    await expect.poll(() => posts(api).map(p => p[0])).toEqual([`PUT ${url}`, 'POST /api/voices/create'])
  })

  it('makes nothing from texts that could not be saved', async () => {
    const api = await show(rows, { ...versions, [`PUT /api/voices/${encodeURIComponent('БЕРГ')}/description`]: new Refused(409, { detail: 'Try again.' }) })
    await fireEvent.click(button('Edit Берг'))
    await fireEvent.input(screen.getByRole('textbox', { name: 'Description' }), { target: { value: 'High.' } })
    await menu(/Make all 3 voices again/)
    await fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Make 3 versions' }))
    expect(await screen.findByText('Try again.')).not.toBeNull()
    await tick()
    expect(posts(api).map(p => p[0]).filter(p => p.startsWith('POST'))).toEqual([])
  })

  it('chooses all or none, and Cancel sends nothing', async () => {
    const api = await show(rows)
    await menu(/Choose voices to make again/)
    await fireEvent.click(button('All'))
    expect(screen.getByText('3 voices chosen')).not.toBeNull()
    await fireEvent.click(button('None'))
    expect(screen.getByText('0 voices chosen')).not.toBeNull()
    await fireEvent.click(button('All'))
    await fireEvent.click(button('Cancel'))
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.getByRole('region', { name: 'Making the voices' })).not.toBeNull()
    expect(posts(api)).toEqual([])
  })

  it('asks before all voices are made again', async () => {
    const api = await show(rows, versions)
    await menu(/Make all 3 voices again/)
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Make all 3 voices again?')
    expect(dialog.textContent).toContain('Every voice gets a new version. You compare it with the current one and choose.')
    expect(dialog.textContent).toContain('Starts the voice model')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Make 3 versions' }))
    await expect.poll(() => posts(api)).toEqual([['POST /api/voices/create', { speakers: ['АНГАВ', 'БЕРГ', 'ЦИВ'] }]])
  })

  it('asks before all voices are described again', async () => {
    const api = await show(rows, { 'POST /api/voices/describe': { status: 'started', job_id: 'd1' } })
    await menu(/Describe all voices again/)
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('New descriptions replace the 3 you have, also those you edited.')
    expect(posts(api)).toEqual([])
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Describe again' }))
    await expect.poll(() => posts(api)).toEqual([['POST /api/voices/describe', { again: true }]])
  })

  it('does not offer to describe a narrator whose voice only you write', async () => {
    await show([made('NARRATOR', 2)], { 'GET /api/project/status': single })
    await fireEvent.click(button('Make again'))
    expect(screen.queryByRole('menuitem', { name: /Describe all voices again/ })).toBeNull()
  })
})
