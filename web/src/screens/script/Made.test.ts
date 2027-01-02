import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../../App.svelte'
import type { Line } from '../../lib/api/types'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi } from '../../test/fakeApi'
import { job, jobs, line, status, stages } from '../../test/samples'
import { difference, textCheck } from '../../lib/logic/scriptChecks.test'

beforeEach(resetAll)

const list = (rows: Line[]) => new Answer(rows, { 'X-Chunks-Version': 'v1' })
const few = [line({ uid: 'a', text: 'Первая.' }), line({ uid: 'b', speaker: 'КЕННЕТ', text: 'Вторая.', instruct: 'Softly.' })]

async function show(replies: Record<string, unknown> = {}, rows: Line[] = few) {
  const api = fakeApi(everything({ 'GET /api/chunks': list(rows), 'GET /api/project/status': status({ lines: rows.length }), ...replies }))
  location.hash = '#/script'
  route.read()
  render(App)
  await screen.findByText(rows[0]!.text)
  return api
}
const posts = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method !== 'GET').map(c => [c.method + ' ' + c.path, c.body])
const row = (uid: string) => document.querySelector<HTMLElement>(`[data-uid="${uid}"]`)!

describe('the finished script', () => {
  it('says how a heading is spoken that is not spoken as written', async () => {
    await show({}, [line({ uid: 'a', text: 'III', heading: true, spoken: 'Глава третья' }), few[1]!])
    expect(row('a').textContent).toContain('Spoken: Глава третья')
    expect(row('b').textContent).not.toContain('Spoken')
  })

  it('keeps what was typed when the row leaves the view', async () => {
    const many = Array.from({ length: 400 }, (_, i) => line({ uid: `u${i}`, text: `Строка ${i}.` }))
    const api = await show({}, many)
    await fireEvent.click(screen.getByRole('button', { name: 'Edit line 1' }))
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Text' }))
    await fireEvent.input(within(row('u0')).getByRole('textbox', { name: 'How it is spoken' }), { target: { value: 'Loudly.' } })
    const box = screen.getByRole('region', { name: 'The lines' })
    box.scrollTop = 300 * 80
    await fireEvent.scroll(box)
    expect(row('u0')).toBeNull()
    box.scrollTop = 0
    await fireEvent.scroll(box)
    expect((within(row('u0')).getByRole('textbox', { name: 'How it is spoken' }) as HTMLInputElement).value).toBe('Loudly.')
    expect(row('u0').contains(document.activeElement)).toBe(false) // only at the press of the pencil
    expect(posts(api)).toEqual([])
  })

  it('sends only what changed', async () => {
    const api = await show({ 'POST /api/chunks/b': line({ uid: 'b', speaker: 'КЕННЕТ', text: 'Вторая.', instruct: 'Loudly.' }) })
    await fireEvent.click(screen.getByRole('button', { name: 'Edit line 2' }))
    await fireEvent.input(screen.getByRole('textbox', { name: 'How it is spoken' }), { target: { value: 'Loudly.' } })
    await fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await expect.poll(() => posts(api)).toEqual([['POST /api/chunks/b', { instruct: 'Loudly.' }]])
    await expect.poll(() => screen.queryByRole('button', { name: 'Save' })).toBeNull()
  })

  it('deletes with a way back', async () => {
    const api = await show({
      'DELETE /api/chunks/b': { deleted: few[1], after_uid: 'a', before_uid: null },
      'POST /api/chunks/restore': [],
    })
    await fireEvent.click(screen.getByRole('button', { name: 'Edit line 2' }))
    await fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await screen.findByText('Line 2 is deleted.')
    await fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    await expect.poll(() => posts(api).at(-1)).toEqual(['POST /api/chunks/restore', { chunk: few[1], after_uid: 'a', before_uid: null }])
  })

  const cast = [
    ...Array.from({ length: 7 }, (_, i) => line({ uid: `k${i}`, speaker: 'КЕННЕТ', text: `К ${i}.`, status: i < 3 ? 'done' : 'pending' })),
    ...Array.from({ length: 9 }, (_, i) => line({ uid: `b${i}`, speaker: 'БЕРГ', text: `Б ${i}.` })),
  ]
  const rename = async (name: string) => {
    await fireEvent.click(screen.getByRole('button', { name: /^Кеннет/ }))
    await fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    await fireEvent.input(screen.getByRole('combobox', { name: 'New name' }), { target: { value: name } })
  }

  it('gives lines to another speaker', async () => {
    const api = await show({ 'POST /api/speakers/relabel': { status: 'ok', changed: 7, voice_moved: false, voice_revision: 'r' } }, cast)
    await rename('берг')
    const give = screen.getByRole('button', { name: 'Give 7 lines to Берг' }) as HTMLButtonElement
    expect(give.disabled).toBe(false)
    expect(screen.getByText('Берг will have 16 lines. 3 recorded lines are recorded again.')).toBeDefined()
    await fireEvent.click(give)
    const uids = cast.slice(0, 7).map(l => l.uid)
    await expect.poll(() => posts(api)).toEqual([['POST /api/speakers/relabel', { old: 'КЕННЕТ', new: 'БЕРГ', uids }]])
    await screen.findByText('7 lines of Кеннет are given to Берг.')
  })

  it('writes a new name like the others', async () => {
    const api = await show({ 'POST /api/speakers/relabel': { status: 'ok', changed: 7, voice_moved: true, voice_revision: 'r' } }, cast)
    await rename('Анна')
    await fireEvent.click(screen.getAllByRole('button', { name: 'Rename' }).at(-1)!)
    await expect.poll(() => posts(api)[0]?.[1]).toMatchObject({ new: 'АННА' })
    await screen.findByText('Кеннет is called Анна now.')
  })

  it('says nothing of another window when it changed an open line itself', async () => {
    const text = 'Вторая строка.'
    const api = await show({
      'GET /api/text_check': textCheck([difference({ uids: ['b'], rows: [1] })]),
      'POST /api/text_check/put_back': () => {
        api.replies['GET /api/chunks'] = new Answer([few[0], { ...few[1], text }], { 'X-Chunks-Version': 'v2' })
        return { uids: ['b'], text_check: textCheck([]) }
      },
      'POST /api/speakers/relabel': () => {
        api.replies['GET /api/chunks'] = new Answer([few[0], { ...few[1], text, speaker: 'АННА' }], { 'X-Chunks-Version': 'v3' })
        return { status: 'ok', changed: 1, voice_moved: false, voice_revision: 'r' }
      },
    })
    const ELSEWHERE = /changed in another window/
    await fireEvent.click(screen.getByRole('button', { name: 'Edit line 2' }))
    await fireEvent.click(await screen.findByRole('button', { name: 'Put it back' }))
    await screen.findAllByText(text)
    expect(screen.queryByText(ELSEWHERE)).toBeNull()
    await fireEvent.click(screen.getByRole('button', { name: /^Кеннет/ }))
    await fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    await fireEvent.input(screen.getByRole('combobox', { name: 'New name' }), { target: { value: 'Анна' } })
    await fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    await screen.findByText('Кеннет is called Анна now.')
    expect(screen.queryByText(ELSEWHERE)).toBeNull()
  })

  it('starts a new name with the old one, ready to be typed over', async () => {
    await show({}, cast)
    await fireEvent.click(screen.getByRole('button', { name: /^Кеннет/ }))
    await fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    const field = screen.getByRole('combobox', { name: 'New name' }) as HTMLInputElement
    expect([field.value, field.selectionStart, field.selectionEnd]).toEqual(['Кеннет', 0, 6])
  })

  it('keeps an unchanged or empty name from being sent', async () => {
    await show({}, cast)
    await rename('кеннет')
    const button = screen.getAllByRole('button', { name: 'Rename' }).at(-1) as HTMLButtonElement
    expect(button.disabled).toBe(true)
    await fireEvent.input(screen.getByRole('combobox', { name: 'New name' }), { target: { value: ' ' } })
    expect(button.disabled).toBe(true)
  })

  it('goes to the line of a check', async () => {
    const scroll = vi.fn()
    HTMLElement.prototype.scrollTo = scroll
    await show({ 'GET /api/text_check': textCheck([difference({ uids: ['b'], rows: [1] })]) })
    await screen.findByText('The book has one more word here:')
    await fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await expect.poll(() => row('b').dataset.marked).toBe('yes')
    expect(scroll).toHaveBeenCalled()
    delete (HTMLElement.prototype as { scrollTo?: unknown }).scrollTo
  })

  it('answers a difference by the book, or keeps the line', async () => {
    const api = await show({
      'GET /api/text_check': textCheck([difference({ uids: ['a'], rows: [0] }), difference({ id: 'd2', uids: ['b'], rows: [1] })]),
      'POST /api/text_check/put_back': { uids: ['a'], text_check: textCheck([difference({ id: 'd2', uids: ['b'], rows: [1] })]) },
      'POST /api/text_check/approve': textCheck([difference({ id: 'd2', uids: ['b'], rows: [1], approved: true })]),
    })
    await screen.findAllByText('The book has one more word here:')
    await fireEvent.click(within(row('a')).getByRole('button', { name: 'Put it back' }))
    await expect.poll(() => within(row('a')).queryByRole('button', { name: 'Put it back' })).toBeNull()
    await fireEvent.click(within(row('b')).getByRole('button', { name: 'Leave it out' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/text_check/put_back', { id: 'd1' }],
      ['POST /api/text_check/approve', { ids: ['d2'], note: 'Checked on the page' }],
    ])
  })

  it('names another speaker for a line', async () => {
    const api = await show({ 'POST /api/chunks/b': line({ uid: 'b', speaker: 'АННА' }) })
    const select = within(row('b')).getByRole('combobox', { name: 'Speaker of line 2' }) as HTMLSelectElement
    await fireEvent.change(select, { target: { value: select.options[select.options.length - 1]!.value } })
    const dialog = await screen.findByRole('dialog', { name: 'Another name' })
    await fireEvent.input(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'Анна' } })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Change' }))
    await expect.poll(() => posts(api)).toEqual([['POST /api/chunks/b', { speaker: 'АННА' }]])
  })

  it('checks the speakers with the lines around each one', async () => {
    const api = await show({ 'POST /api/review_script_contextual': { status: 'started', job_id: 'r1' } })
    await fireEvent.click(screen.getByRole('button', { name: 'Check the speakers' }))
    const dialog = await screen.findByRole('dialog', { name: 'Check the speakers?' })
    expect(dialog.textContent).not.toContain('recorded again')
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Check' }))
    await expect.poll(() => posts(api)).toEqual([['POST /api/review_script_contextual', { window_size: 4 }]])
  })

  it('says that nothing is left to check only when the lines were checked', async () => {
    const NOTHING = 'Nothing left to check.'
    let answer!: (reply: unknown) => void
    const api = await show({ 'GET /api/text_check': new Promise(resolve => (answer = resolve)) })
    expect(screen.queryByText(NOTHING)).toBeNull()
    api.replies['GET /api/text_check'] = textCheck([])
    answer(textCheck([]))
    await screen.findByText(NOTHING)
    api.replies['GET /api/jobs'] = jobs({ active: [job({ kind: 'review', title: 'Checking the speakers' })] })
    await expect.poll(() => screen.queryByText(NOTHING), { timeout: 4000 }).toBeNull()
  }, 10000)

  it('asks before the script is made again', async () => {
    const api = await show({ 'POST /api/generate_script': { status: 'started', job_id: 's1' } })
    await fireEvent.click(screen.getByRole('button', { name: 'Make the script again' }))
    const dialog = await screen.findByRole('dialog', { name: 'Make the script again?' })
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Make it again' }))
    await expect.poll(() => posts(api)[0]?.[1]).toMatchObject({ only_failed: false, source_id: 'abc' })
  })

  it('keeps the lines where they are while lost speakers are asked for again', async () => {
    const retry = job({ id: 'r', scope: 'lost_speakers' })
    const api = await show(
      {
        'GET /api/project/status': status({ lines: 2, retry_lines: 1 }),
        'POST /api/generate_script': () => {
          api.replies['GET /api/jobs'] = jobs({ active: [retry] })
          return { status: 'started', job_id: 'r' }
        },
      },
      [few[0]!, { ...few[1]!, fallback: true }],
    )
    const box = screen.getByRole('region', { name: 'The lines' })
    await fireEvent.click(await screen.findByRole('button', { name: 'Ask it again' }))
    await screen.findByRole('button', { name: 'Stop' })
    expect(box.isConnected).toBe(true)
  })

  it('says when the script is in another language than the book', async () => {
    await show({ 'GET /api/project/status': status({ lines: 2, stages: stages({ script_language: 'English' }) }) })
    await screen.findByText('The script was made for English, and the language of the book is Russian now.')
  })

  it('shows the lines without controls while the speakers are checked', async () => {
    const running = { id: 'r1', kind: 'review', scope: 'project', title: 'Checking the speakers', state: 'running', error: null, outputs: {}, progress: null, models: null, started_at: 1, finished_at: null, quiet_seconds: 0 }
    await show({ 'GET /api/jobs': { active: [running], ended: {} } })
    await expect.poll(() => screen.queryByRole('button', { name: 'Edit line 1' })).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
  })
})
