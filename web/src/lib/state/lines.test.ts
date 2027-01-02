import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { line, stages, status } from '../../test/samples'
import { lines, reset } from './lines.svelte'
import { notices, reset as resetNotices } from './notices.svelte'
import { project, reset as resetProject } from './project.svelte'
import { schedule } from './schedule'

const a = line({ uid: 'a', text: 'A' })
const b = line({ uid: 'b', id: 1, speaker: 'КЕННЕТ', text: 'B' })
const c = line({ uid: 'c', id: 2, speaker: 'КЕННЕТ', text: 'C' })
const list = (rows: unknown[], version = 'v1') =>
  new Answer(rows, { 'X-Chunks-Version': version, ETag: `"${version}"` })
const told = () => notices.list.map(n => n.text)
const GONE = 'This line was changed in another window. The list shows the new lines now.'

beforeEach(() => {
  reset()
  resetNotices()
  resetProject()
})

describe('the lines', () => {
  it('takes over only what changed', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b, c]) })
    await lines.refresh()
    const [first, , third] = lines.all
    const n = line({ uid: 'n', id: 1, text: 'N' })
    api.replies['GET /api/chunks'] = new Answer(
      { since: 'v1', order: ['a', 'n', 'c'], rows: [n, { ...c, text: 'C2' }] },
      { 'X-Chunks-Version': 'v2', ETag: '"v2"' },
    )
    await lines.refresh()
    expect(lines.all.map(l => l.uid)).toEqual(['a', 'n', 'c'])
    expect(lines.all[0]).toBe(first) // the same object
    expect(lines.all[2]).not.toBe(third)
    expect(api.calls.at(-1)!.path).toBe('/api/chunks?since=v1')
    expect(api.calls.at(-1)!.headers['if-none-match']).toBe('"v1"')
    expect(lines.version).toBe('v2')
    api.replies['GET /api/chunks'] = new Answer(null, {}, 304)
    await lines.refresh()
    expect([lines.version, lines.all.length]).toEqual(['v2', 3])
  })

  it('ask what is left to record once the app has divided a script into lines', async () => {
    const now = vi.spyOn(schedule, 'now')
    const api = fakeApi({ 'GET /api/chunks': list([a, b]) })
    await lines.refresh()
    expect(now.mock.calls).toEqual([['project']])
    const changes = (order: string[] | null, rows: unknown[]) => new Answer({ since: 'v1', order, rows }, { 'X-Chunks-Version': 'v1' })
    api.replies['GET /api/chunks'] = changes(null, [{ ...b, status: 'done' }]) // a recorded line
    await lines.refresh()
    expect(now).toHaveBeenCalledTimes(1)
    api.replies['GET /api/chunks'] = changes(['c'], [c]) // another script
    await lines.refresh()
    expect(now).toHaveBeenCalledTimes(2)
    now.mockRestore()
  })

  it('undoes an edit that was undone before the next answer', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]), 'POST /api/chunks/a': { ...a, text: 'X' } })
    await lines.refresh()
    await lines.save('a', { text: 'X' })
    expect(lines.get('a')!.text).toBe('X')
    // The list of the app is the one of v1 again: the edit was taken back elsewhere.
    api.replies['GET /api/chunks'] = new Answer({ since: 'v1', order: null, rows: [] }, { 'X-Chunks-Version': 'v1', ETag: '"v3"' })
    await lines.refresh()
    expect(lines.get('a')!.text).toBe('A')
  })

  it('an answer from before an edit does not undo it', async () => {
    let answer!: (reply: Answer) => void
    const api = fakeApi({ 'GET /api/chunks': list([a, b]), 'POST /api/chunks/a': { ...a, text: 'New' } })
    await lines.refresh()
    api.replies['GET /api/chunks'] = new Promise<Answer>(r => (answer = r))
    const refreshed = lines.refresh()
    await expect.poll(() => api.calls.length).toBe(2)
    await lines.save('a', { text: 'New' })
    api.replies['GET /api/chunks'] = list([{ ...a, text: 'New' }, b], 'v2')
    answer(list([a, b], 'old'))
    await refreshed
    expect(lines.get('a')!.text).toBe('New')
    expect(api.calls.map(call => call.method)).toEqual(['GET', 'GET', 'POST', 'GET'])
  })

  it('keeps a draft when the line changes elsewhere', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]) })
    await lines.refresh()
    lines.drafts.set('a', { text: 'Typed', instruct: a.instruct, pause: '', base: lines.get('a')! })
    api.replies['GET /api/chunks'] = list([{ ...a, text: 'Other' }, b], 'v2')
    await lines.refresh()
    expect([lines.drafts.get('a')!.text, lines.drafts.get('a')!.base.text]).toEqual(['Typed', 'Other'])
    await lines.refresh()
    expect(told()).toEqual([GONE])
  })

  it('keeps what was typed and takes the other fields from the changed line', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]) })
    await lines.refresh()
    lines.open('a')
    lines.drafts.set('a', { ...lines.drafts.get('a')!, instruct: 'Typed.' })
    api.replies['GET /api/chunks'] = list([{ ...a, text: 'Elsewhere', instruct: 'Also.' }, b], 'v2')
    await lines.refresh()
    expect(lines.drafts.get('a')).toMatchObject({ text: 'Elsewhere', instruct: 'Typed.' })
  })

  it('says nothing of another window when this page changed the line', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]) })
    await lines.refresh()
    lines.open('b')
    lines.drafts.set('b', { ...lines.drafts.get('b')!, instruct: 'Typed.' })
    const changedHere = lines.changing(async () => {
      api.replies['GET /api/chunks'] = list([a, { ...b, speaker: 'БЕРГ' }], 'v2')
      await lines.refresh() // the poll, before the reply to the change
    })
    await changedHere
    expect(lines.drafts.get('b')).toMatchObject({ instruct: 'Typed.', base: { speaker: 'БЕРГ' } })
    expect(told()).toEqual([])
    api.replies['GET /api/chunks'] = list([a, { ...b, text: 'Other' }], 'v3')
    await lines.refresh()
    expect(told()).toEqual([GONE])
  })

  it('drops the drafts of a script that was made again without a word', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]) })
    await lines.refresh()
    lines.open('b')
    api.replies['GET /api/chunks'] = list([line({ uid: 'x' }), line({ uid: 'y' })], 'v2')
    await lines.refresh()
    expect([lines.drafts.size, told()]).toEqual([0, []])
  })

  it('drops the draft of a line that is gone', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]) })
    await lines.refresh()
    lines.drafts.set('b', { text: 'Typed', instruct: '', pause: '', base: lines.get('b')! })
    api.replies['GET /api/chunks'] = list([a], 'v2')
    await lines.refresh()
    expect([lines.drafts.size, told()]).toEqual([0, [GONE]])
  })

  it('tells why a line was not saved', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]), 'POST /api/chunks/a': new Refused(409, { detail: 'A script run works.' }) })
    await lines.refresh()
    expect(await lines.save('a', { text: 'X' })).toBe(false)
    expect([lines.get('a')!.text, told()]).toEqual(['A', ['A script run works.']])
    expect(api.calls).toHaveLength(2)
  })

  it('shows the new lines when the line is gone', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]), 'POST /api/chunks/a': new Refused(409, { detail: 'No such line.', line_gone: true }) })
    await lines.refresh()
    lines.drafts.set('a', { text: 'Typed', instruct: '', pause: '', base: lines.get('a')! })
    api.replies['GET /api/chunks'] = list([b], 'v2')
    expect(await lines.save('a', { text: 'Typed' })).toBe(false)
    expect([lines.all.map(l => l.uid), told()]).toEqual([['b'], [GONE]])
  })

  it('deletes a line and puts it back', async () => {
    const api = fakeApi({
      'GET /api/chunks': list([a, b]),
      'DELETE /api/chunks/b': { status: 'ok', deleted: b, after_uid: 'a', before_uid: null, total: 1 },
      'POST /api/chunks/restore': { status: 'ok', total: 2 },
    })
    await lines.refresh()
    api.replies['GET /api/chunks'] = list([a], 'v2')
    expect(await lines.remove('b')).toBe(true)
    expect([lines.all.length, told()]).toEqual([1, ['Line 2 is deleted.']])
    const notice = notices.list[0]!
    expect([notice.seconds, notice.buttons.map(button => button.text)]).toEqual([20, ['Undo']])
    api.replies['GET /api/chunks'] = list([a, b], 'v3')
    notice.buttons[0]!.press()
    await expect.poll(() => lines.all.length).toBe(2)
    expect(api.calls.find(call => call.path === '/api/chunks/restore')!.body).toEqual({ chunk: b, after_uid: 'a', before_uid: null })
    expect(notices.list).toEqual([])
  })

  it('says which line it has inserted', async () => {
    const api = fakeApi({ 'GET /api/chunks': list([a, b]), 'POST /api/chunks/a/insert': { status: 'ok', total: 3 } })
    await lines.refresh()
    api.replies['GET /api/chunks'] = list([a, line({ uid: 'n', id: 1, text: '' }), b], 'v2')
    expect(await lines.insertAfter('a')).toBe('n')
  })

  it('knows the speakers, and shows nothing of another book', async () => {
    fakeApi({ 'GET /api/chunks': list([a, b, c]) })
    await lines.refresh()
    expect(lines.speakers).toEqual([{ label: 'КЕННЕТ', lines: 2 }, { label: 'NARRATOR', lines: 1 }])
    expect(lines.labels).toEqual(['NARRATOR', 'КЕННЕТ'])
    expect([lines.numberOf('c'), lines.get('c')?.text]).toEqual([3, 'C'])
    project.status = status({ stages: stages({ other_book: true }) })
    expect([lines.all, lines.speakers, lines.get('c')]).toEqual([[], [], undefined])
  })
})
