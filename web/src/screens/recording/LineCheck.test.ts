import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../../App.svelte'
import type { Line, LineCheck } from '../../lib/api/types'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { job, jobs, line, stages, status, voice } from '../../test/samples'

beforeEach(resetAll)

const list = (rows: Line[]) => new Answer(rows, { 'X-Chunks-Version': 'v1' })
const made = (name: string) => voice({ name, has_voice: true, route: { engine: 'drama3' }, config: { type: 'custom', voice: 'Ryan' } })
const both = new Answer([made('NARRATOR'), made('КЕННЕТ')], { 'X-Voices-Revision': 'r1' })
const check = (state: LineCheck['state'], change: Partial<LineCheck> = {}): LineCheck => ({
  state, take: 't', reason: null, heard: 'x', accepted: null, ...change,
})
const done = (uid: string, found: LineCheck | null, change: Partial<Line> = {}) =>
  line({ uid, status: 'done', audio_path: `voicelines/${uid}.wav`, clip_version: 't', check: found, ...change })
const failed = () => done('a', check('failed', { reason: 'ends early' }), { text: 'Один два три.', check_blocks: true })
const review = (change: Record<string, unknown> = {}) => ({
  id: 0, speaker: 'NARRATOR', status: 'done', audio_path: 'voicelines/a.wav', clip_version: 't', state: 'failed',
  reason: 'ends early', accepted: false, can_accept: true, confirmable: null, confirmed: [],
  line: [['Один', 'same'], ['два', 'same'], ['три.', 'missing']],
  heard: [['Один', 'same'], ['два', 'same']],
  ...change,
})

async function show(rows: Line[], replies: Record<string, unknown> = {}) {
  const api = fakeApi(
    everything({
      'GET /api/chunks': list(rows),
      'GET /api/project/status': status({ lines: rows.length, stages: stages() }),
      'GET /api/voices': both,
      'GET /api/chunks/a/check_review': review(),
      ...replies,
    }),
  )
  location.hash = '#/recording'
  route.read()
  render(App)
  await screen.findByText(rows[0]!.text, { selector: 'p' })
  return api
}
const posts = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method !== 'GET').map(c => [c.method + ' ' + c.path, c.body])
const row = (uid: string) => within(document.querySelector<HTMLElement>(`[data-uid="${uid}"]`)!)
const press = async (name: string) => fireEvent.click(await screen.findByRole('button', { name }))

describe('what a row shows', () => {
  it('shows the words that differ', async () => {
    await show([failed()])
    expect(await row('a').findByText('The end was not heard.')).toBeDefined()
    await expect.poll(() => [...document.querySelectorAll('.differs')].map(e => e.textContent)).toEqual(['три.'])
    expect(row('a').getByText('In the line')).toBeDefined()
    expect(row('a').getByText('Heard')).toBeDefined()
    expect(row('a').getByRole('button', { name: 'Record again' })).toBeDefined()
    expect(row('a').getByRole('button', { name: 'It is fine' })).toBeDefined()
  })

  it('accepts exactly the take that was seen', async () => {
    const api = await show([failed()], { 'POST /api/chunks/accept': { accepted: ['a'], already: [] } })
    await press('It is fine')
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/chunks/accept', { takes: { a: { take: 't', state: 'failed' } }, note: 'Accepted on the page' }],
    ])
  })

  it('a refusal changes nothing on the screen', async () => {
    await show([failed()], {
      'POST /api/chunks/accept': new Refused(409, { detail: 'The line has another recording now.' }),
    })
    await press('It is fine')
    expect((await screen.findByRole('alert')).textContent).toContain('The line has another recording now.')
    expect(await row('a').findByText('The end was not heard.')).toBeDefined()
  })

  it('confirms a hearing for the whole book', async () => {
    const found = done('a', check('uncertain', { reason: 'identifier' }), { check_blocks: true })
    const api = await show([found], {
      'GET /api/chunks/a/check_review': review({ state: 'uncertain', confirmable: { identifier: 'A-7', heard: 'а семь' } }),
      'POST /api/chunks/a/confirm_hearing': { passed: ['a', 'b', 'c'] },
    })
    expect(await row('a').findByText('A-7 was heard as «а семь».', { exact: false })).toBeDefined()
    await press('Right in the whole book')
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/chunks/a/confirm_hearing', { take: 't', identifier: 'A-7', heard: 'а семь' }],
    ])
    expect(await screen.findByText('3 lines pass the check now.')).toBeDefined()
  })

  it('takes back a confirmed hearing', async () => {
    const api = await show([done('a', { ...check('passed'), confirmed: [['A-7', 'а семь']] })], {
      'DELETE /api/chunks/a/confirm_hearing': { uncertain: ['a'] },
    })
    expect(row('a').getByText('You confirmed how A-7 is read.')).toBeDefined()
    await press('Take it back')
    await expect.poll(() => posts(api)).toEqual([
      ['DELETE /api/chunks/a/confirm_hearing', { take: 't', identifier: 'A-7', heard: 'а семь' }],
    ])
  })

  it('takes back an acceptance', async () => {
    const accepted = { take: 't', at: '', note: 'The name is right.', state: 'failed' }
    const api = await show([done('a', check('failed', { accepted }))], { 'DELETE /api/chunks/a/accept': { state: 'failed' } })
    expect(row('a').getByText('You said it is fine.')).toBeDefined()
    expect(row('a').getByText('The name is right.')).toBeDefined()
    await press('Take it back')
    await expect.poll(() => posts(api)).toEqual([['DELETE /api/chunks/a/accept', { take: 't' }]])
  })

  it('says nothing of the page\'s own note', async () => {
    const accepted = { take: 't', at: '', note: 'Accepted on the page', state: 'failed' }
    await show([done('a', check('failed', { accepted }))])
    expect(row('a').queryByText('Accepted on the page')).toBeNull()
  })

  it.each([
    [null, 'Recorded while the checks were off.'],
    [check('unverified', { reason: 'the clip checks are off' }), 'Recorded while the checks were off.'],
    [check('unverified', { reason: 'its check did not end' }), 'Its check did not end.'],
  ])('offers to check a recording that nobody heard %#', async (found, text) => {
    const api = await show([done('a', found, { check_blocks: true })], {
      'POST /api/check_clips': { status: 'started', job_id: 'c1' },
      'POST /api/chunks/accept': { accepted: ['a'], already: [] },
    })
    expect(row('a').getByText(text)).toBeDefined()
    await press('Check it')
    await press('Accept')
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/check_clips', { uids: ['a'] }],
      ['POST /api/chunks/accept', { takes: { a: { take: 't', state: 'unverified' } }, note: 'Accepted on the page' }],
    ])
  })

  it('cancels the checks that have not ended', async () => {
    let rows = [done('a', check('checking'), { text: 'Раз.' }), done('b', check('checking'), { text: 'Два.' }), done('c', check('passed'), { text: 'Три.' })]
    const listening = job({ id: 'q1', kind: 'clip_check', title: 'Checking recordings' })
    const api = await show(rows, { 'GET /api/chunks': () => list(rows), 'POST /api/jobs/q1/cancel': { status: 'cancelling' } })
    expect(row('a').getByText('The recording is being listened to.')).toBeDefined()
    expect(row('c').queryByRole('button', { name: 'Cancel the check' })).toBeNull()
    api.replies['GET /api/jobs'] = jobs({ active: [listening] }) // the page did not know of it before the press
    await fireEvent.click(row('a').getByRole('button', { name: 'Cancel the check' }))
    await expect.poll(() => posts(api)).toEqual([['POST /api/jobs/q1/cancel', null]])
    await expect.poll(() => (row('b').getByRole('button', { name: 'Cancel the check' }) as HTMLButtonElement).disabled).toBe(true)
    const left = (r: Line) => (r.uid === 'c' ? r : { ...r, check: check('unverified', { reason: 'its check did not end' }), check_blocks: true })
    rows = rows.map(left)
    api.replies['GET /api/jobs'] = jobs({ ended: { clip_check: { ...listening, state: 'cancelled' } } })
    window.dispatchEvent(new Event('focus'))
    expect(await row('b').findByText('Its check did not end.')).toBeDefined()
    expect(row('b').getByRole('button', { name: 'Check it' })).toBeDefined()
    expect(screen.queryByRole('button', { name: 'Cancel the check' })).toBeNull()
  })

  it('a check that ended before the press leaves nothing to cancel', async () => {
    let rows = [done('a', check('checking'))]
    const api = await show(rows, { 'GET /api/chunks': () => list(rows) })
    rows = [done('a', check('passed'))]
    await press('Cancel the check')
    await expect.poll(() => screen.queryByRole('button', { name: 'Cancel the check' })).toBeNull()
    expect(posts(api)).toEqual([])
  })

  it('records a failed or an outdated line again', async () => {
    const api = await show(
      [line({ uid: 'a', status: 'error', error: 'No GPU.' }), line({ uid: 'b', text: 'Три.', status: 'pending', audio_path: 'voicelines/b.wav' })],
      { 'POST /api/chunks/a/generate': { status: 'started', job_id: 'j' }, 'POST /api/chunks/b/generate': { status: 'started', job_id: 'k' } },
    )
    expect(row('a').getByText('No GPU.')).toBeDefined()
    expect(row('b').getByText('The text, the speaker or the voice was changed. It is recorded again with the rest.')).toBeDefined()
    await press('Record again')
    await expect.poll(() => api.calls.at(-1)?.path).toBe('/api/jobs') // the first start has ended
    await new Promise(resolve => setTimeout(resolve, 0))
    await press('Record now')
    await expect.poll(() => posts(api).map(c => c[0])).toEqual(['POST /api/chunks/a/generate', 'POST /api/chunks/b/generate'])
  })

  it('asks for the words of a check only once', async () => {
    let rows = [failed()]
    const api = await show(rows, { 'GET /api/chunks': () => list(rows) })
    await row('a').findByText('The end was not heard.')
    const asked = () => api.calls.filter(c => c.path === '/api/chunks/a/check_review').length
    await press('Waiting (0)')
    await press('All lines')
    await row('a').findByText('The end was not heard.')
    expect(asked()).toBe(1)
    rows = [{ ...failed(), clip_version: 't2', check: check('failed', { take: 't2', reason: 'ends early' }) }]
    window.dispatchEvent(new Event('focus'))
    await expect.poll(asked).toBe(2)
  })
})

describe('the More menu', () => {
  const rows = () => [
    done('a', check('passed'), { speaker: 'КЕННЕТ', text: 'Раз.' }),
    done('b', check('passed'), { text: 'Два.' }),
    line({ uid: 'c', speaker: 'КЕННЕТ', text: 'Три.' }),
    done('d', null, { speaker: 'КЕННЕТ', text: 'Четыре.', check_blocks: true }),
  ]
  const batch = { status: 'started', job_id: 'r1' }
  const choose = async (title: string) => {
    await press('More')
    await fireEvent.click(await screen.findByRole('menuitem', { name: new RegExp(title) }))
  }
  const dialog = () => within(screen.getByRole('dialog'))

  it('records one speaker again', async () => {
    const api = await show(rows(), { 'POST /api/generate_batch_fast': batch })
    await choose('Record one speaker again')
    expect(await dialog().findByRole('button', { name: 'Record 2 lines again' })).toBeDefined()
    await fireEvent.change(dialog().getByLabelText('Speaker'), { target: { value: 'NARRATOR' } })
    await fireEvent.click(dialog().getByRole('button', { name: 'Record 1 line again' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/generate_batch_fast', { uids: ['b'], voice_revision: 'r1', chunks_version: 'v1' }],
    ])
  })

  it('records everything again', async () => {
    const api = await show(rows(), { 'POST /api/generate_batch_fast': batch })
    await choose('Record everything again')
    await fireEvent.click(dialog().getByRole('button', { name: 'Record again' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/generate_batch_fast', { uids: ['a', 'b', 'd'], voice_revision: 'r1', chunks_version: 'v1' }],
    ])
  })

  it('checks all recordings again', async () => {
    const api = await show(rows(), { 'POST /api/check_clips': batch })
    await choose('Check all recordings again')
    await expect.poll(() => posts(api)).toEqual([['POST /api/check_clips', { again: true }]])
  })

  it('a note is needed to accept many', async () => {
    const api = await show(rows(), { 'POST /api/chunks/accept': { accepted: ['d'], already: [] } })
    await choose('Accept recordings without a check')
    await fireEvent.click(dialog().getByRole('button', { name: 'Accept 1' }))
    expect(screen.getByRole('dialog')).toBeDefined()
    await fireEvent.input(dialog().getByLabelText('Note'), { target: { value: 'Heard them.' } })
    await fireEvent.click(dialog().getByRole('button', { name: 'Accept 1' }))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/chunks/accept', { takes: { d: { take: 't', state: 'unverified' } }, note: 'Heard them.' }],
    ])
  })

  it('says how a check of all ended', async () => {
    const running = job({ id: 'c1', kind: 'check_clips', title: 'Checking the recordings' })
    const api = await show(rows(), { 'GET /api/jobs': jobs({ active: [running] }) })
    await screen.findByRole('button', { name: 'Stop' })
    api.replies['GET /api/jobs'] = jobs({ ended: { check_clips: { ...running, state: 'cancelled' } } })
    expect(await screen.findByText('Stopped. What was checked is kept.', {}, { timeout: 3000 })).toBeDefined()
  })
})
