import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../../App.svelte'
import type { Line, LineCheck } from '../../lib/api/types'
import { difference, textCheck } from '../../lib/logic/scriptChecks.test'
import { route } from '../../lib/state/route.svelte'
import { everything, resetAll } from '../../test/app'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { job, jobs, line, stages, status, voice } from '../../test/samples'
import { media } from '../../test/setup'

beforeEach(resetAll)

const list = (rows: Line[]) => new Answer(rows, { 'X-Chunks-Version': 'v1' })
const made = (name: string) => voice({ name, has_voice: true, route: { engine: 'drama3' }, config: { type: 'custom', voice: 'Ryan' } })
const both = new Answer([made('NARRATOR'), made('КЕННЕТ')], { 'X-Voices-Revision': 'r1' })
const passed: LineCheck = { state: 'passed', take: 't', reason: null, heard: null, accepted: null }
const done = (uid: string, change: Partial<Line> = {}) =>
  line({ uid, status: 'done', audio_path: `voicelines/${uid}.wav`, clip_version: 't', check: passed, ...change })
const few = [line({ uid: 'a', text: 'Первая.' }), line({ uid: 'b', speaker: 'КЕННЕТ', text: 'Вторая.', instruct: 'Softly.' })]

async function show(rows: Line[] = few, replies: Record<string, unknown> = {}) {
  const api = fakeApi(
    everything({
      'GET /api/chunks': list(rows),
      'GET /api/project/status': status({ lines: rows.length, stages: stages({ to_render: rows.filter(r => r.status !== 'done').map(r => r.uid) }) }),
      'GET /api/voices': both,
      ...replies,
    }),
  )
  location.hash = '#/recording'
  route.read()
  render(App)
  await screen.findByText(rows[0]!.text)
  return api
}
const posts = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method !== 'GET').map(c => [c.method + ' ' + c.path, c.body])
const row = (uid: string) => document.querySelector<HTMLElement>(`[data-uid="${uid}"]`)!
const button = (name: string | RegExp) => screen.getByRole('button', { name }) as HTMLButtonElement
const started = { status: 'started', job_id: 'r1' }

it('says how a heading is spoken that is not spoken as written', async () => {
  await show([line({ uid: 'a', text: 'III', heading: true, spoken: 'Глава третья' }), line({ uid: 'b', text: 'Вторая.' })])
  expect(row('a').textContent).toContain('Spoken: Глава третья')
  expect(row('b').textContent).not.toContain('Spoken')
})

describe('the progress', () => {
  it('says how far the recording is', async () => {
    await show([done('a'), line({ uid: 'b', text: 'Вторая.' }), done('c', { text: 'Третья.' })])
    expect(screen.getByText('2 of 3 lines recorded')).toBeDefined()
    expect(screen.getByText('2 passed the check')).toBeDefined()
    expect(screen.queryByText(/to check$/)).toBeNull()
    expect(screen.getByText(/for the rest$/)).toBeDefined()
    expect(button('Record the rest').disabled).toBe(false)
  })

  it('records the lines that failed their check again', async () => {
    const failed: LineCheck = { ...passed, state: 'failed', reason: 'ends early' }
    await show([done('a', { check: failed, check_blocks: true })], {
      'GET /api/chunks/a/check_review': new Refused(400, { detail: 'This line has no clip check result' }),
      'GET /api/project/status': status({ lines: 1, stages: stages({ to_render: ['a'] }) }),
    })
    expect(button('Record 1 line again').disabled).toBe(false)
    expect(screen.queryByText(/for the rest$/)).not.toBeNull()
  })

  it('has no button and no time when all is done', async () => {
    await show([done('a')], { 'GET /api/project/status': status({ lines: 1, stages: stages({ to_render: [] }) }) })
    expect(screen.queryByRole('button', { name: /^(Start recording|Record )/ })).toBeNull()
    expect(screen.queryByText(/for the rest$/)).toBeNull()
  })
})

describe('starting and pausing', () => {
  it('records what the server says is left', async () => {
    const api = await show(few, { 'POST /api/generate_batch_fast': started })
    await fireEvent.click(button('Start recording'))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/generate_batch_fast', { uids: ['a', 'b'], voice_revision: 'r1', chunks_version: 'v1' }],
    ])
  })

  it('records no line twice that was recorded since the list of the rest came', async () => {
    const api = await show(few, { 'POST /api/generate_batch_fast': started })
    api.replies['GET /api/project/status'] = status({ lines: 2, stages: stages({ to_render: ['b'] }) })
    await fireEvent.click(button('Start recording'))
    await expect.poll(() => posts(api).map(([, body]) => body.uids)).toEqual([['b']])
  })

  it('starts nothing when nothing is left any more', async () => {
    const api = await show(few)
    api.replies['GET /api/project/status'] = status({ lines: 2, stages: stages({ to_render: [] }) })
    await fireEvent.click(button('Start recording'))
    await expect.poll(() => screen.queryByRole('button', { name: 'Start recording' })).toBeNull()
    expect(posts(api)).toEqual([])
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('asks for new lists once when they changed', async () => {
    let asked = 0
    const api = await show(few, {
      'POST /api/generate_batch_fast': () =>
        ++asked === 1 ? new Refused(409, { detail: 'The lines changed.', lines_changed: true }) : started,
    })
    await fireEvent.click(button('Start recording'))
    await expect.poll(() => posts(api).length).toBe(2)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows a second refusal', async () => {
    const api = await show(few, {
      'POST /api/generate_batch_fast': new Refused(409, { detail: 'The voices changed.', voices_changed: true }),
    })
    await fireEvent.click(button('Start recording'))
    expect((await screen.findByRole('alert')).textContent).toContain('The voices changed.')
    expect(posts(api)).toHaveLength(2)
  })

  it('shows the line whose direction is too long', async () => {
    const api = await show(few, {
      'POST /api/generate_batch_fast': new Refused(409, { detail: 'Lines whose direction is too long (1): …', direction_errors: { b: 'too long' } }),
    })
    await fireEvent.click(button('Start recording'))
    await screen.findByText('The direction of line 2 is too long for the speech model. Shorten it.')
    await fireEvent.click(button(/^Recorded/))
    expect(row('b')).toBeNull()
    await fireEvent.click(button('Show the line'))
    await expect.poll(() => row('b') && within(row('b')).queryByLabelText('How it is spoken')).toBeTruthy()
    expect(posts(api)).toHaveLength(1)
  })

  it('starts the same lines again when their model is there', async () => {
    let asked = 0
    const failed = job({
      id: 'r1', kind: 'render', state: 'failed', error: 'The speech model did not start.', finished_at: 5,
      models: { needs: ['speech'], closes: [], opens: ['speech'], why: '', state: 'failed' },
    })
    const api = await show(few, { 'POST /api/generate_batch_fast': () => (asked++, started) })
    await fireEvent.click(button('Start recording'))
    await expect.poll(() => asked).toBe(1)
    api.replies['GET /api/jobs'] = jobs({ ended: { render: failed } })
    await fireEvent.click(await screen.findByRole('button', { name: 'Try again' }, { timeout: 5000 }))
    await expect.poll(() => asked).toBe(2)
    expect(posts(api)[1]).toEqual(posts(api)[0])
  })

  it('records only what is left when it starts again after a part of the run', async () => {
    const failed = job({
      id: 'r1', kind: 'render', state: 'failed', error: 'The second model did not start.', finished_at: 5,
      models: { needs: ['speech'], closes: [], opens: ['speech'], why: '', state: 'failed' },
    })
    const api = await show(few, { 'POST /api/generate_batch_fast': started })
    await fireEvent.click(button('Start recording'))
    await expect.poll(() => posts(api).length).toBe(1)
    api.replies['GET /api/project/status'] = status({ lines: 2, stages: stages({ to_render: ['b'] }) })
    api.replies['GET /api/jobs'] = jobs({ ended: { render: failed } })
    await fireEvent.click(await screen.findByRole('button', { name: 'Try again' }, { timeout: 5000 }))
    await expect.poll(() => posts(api).map(([, body]) => body.uids)).toEqual([['a', 'b'], ['b']])
  })

  it('waits until the pause has ended', async () => {
    const running = job({ id: 'r1', kind: 'render', title: 'Recording the lines' })
    const api = await show(few, { 'GET /api/jobs': jobs({ active: [running] }), 'POST /api/jobs/r1/cancel': {} })
    await fireEvent.click(await screen.findByRole('button', { name: 'Pause recording' }))
    expect(button('Pausing').disabled).toBe(true)
    expect(posts(api)).toEqual([['POST /api/jobs/r1/cancel', null]])
    api.replies['GET /api/jobs'] = jobs({ ended: { render: { ...running, state: 'cancelled' } } })
    await expect.poll(() => screen.queryByRole('button', { name: 'Pausing' }), { timeout: 3000 }).toBeNull()
    expect(screen.getByText('Paused. The recorded lines are kept.')).toBeDefined()
  })

  it('does not start while the book differs', async () => {
    await show(few, { 'GET /api/text_check': { ...textCheck([difference()]), unresolved: 1 } })
    await screen.findByText('1 difference from the book has to be settled first.')
    expect(button('Start recording').disabled).toBe(true)
    await fireEvent.click(button('Go to Script'))
    expect(route.screen).toBe('script')
  })

  it('offers the missing voices', async () => {
    const api = await show([done('a'), line({ uid: 'b', speaker: 'КЕННЕТ', text: 'Вторая.' })], {
      'GET /api/voices': new Answer(
        [made('NARRATOR'), voice({ name: 'КЕННЕТ', description: { description: 'A man.', ref_text: 'Text.' } })],
        { 'X-Voices-Revision': 'r1' },
      ),
      'POST /api/voices/create': { status: 'started', job_id: 'v1', speakers: ['КЕННЕТ'] },
    })
    await screen.findByText('1 speaker has no voice yet: Кеннет.')
    expect(button('Record the rest').disabled).toBe(true)
    await fireEvent.click(button('Create this voice'))
    await expect.poll(() => posts(api)).toEqual([['POST /api/voices/create', { speakers: ['КЕННЕТ'] }]])
  })

  it('names the lines that have no speaker and does not stop for them', async () => {
    await show(few, { 'GET /api/text_check': { ...textCheck([]), fallback_rows: ['a'], fallback_lines: 1 } })
    await screen.findByText('1 line has no speaker and is left out.')
    expect(button('Start recording').disabled).toBe(false)
  })
})

describe('one line', () => {
  it('saves and records one line', async () => {
    const api = await show(few, {
      'POST /api/chunks/a': { ...few[0]!, text: 'Другая.' },
      'POST /api/chunks/a/generate': started,
    })
    await fireEvent.click(button('Edit line 1'))
    await fireEvent.input(screen.getByRole('textbox', { name: 'Text' }), { target: { value: 'Другая.' } })
    await fireEvent.click(button('Save and record'))
    await expect.poll(() => posts(api)).toEqual([
      ['POST /api/chunks/a', { text: 'Другая.' }],
      ['POST /api/chunks/a/generate', { voice_revision: 'r1' }],
    ])
  })

  it('a line can be changed while it is recorded', async () => {
    const busy = line({ uid: 'a', text: 'Первая.', status: 'generating' })
    let saved = false
    const after = { ...busy, speaker: 'КЕННЕТ', status: 'pending' as const }
    const api = await show([busy, few[1]!], {
      'GET /api/chunks': () => list(saved ? [after, few[1]!] : [busy, few[1]!]),
      'POST /api/chunks/a': () => ((saved = true), after),
    })
    expect(within(row('a')).getByText('Recording')).toBeDefined()
    await fireEvent.change(within(row('a')).getByRole('combobox', { name: 'Speaker of line 1' }), { target: { value: 'КЕННЕТ' } })
    await expect.poll(() => within(row('a')).queryByText('Waiting')).not.toBeNull()
    expect(posts(api)).toEqual([['POST /api/chunks/a', { speaker: 'КЕННЕТ' }]])
  })

  it('shows the lines of one tab', async () => {
    await show([done('a', { text: 'Записана.' }), line({ uid: 'b', text: 'Ждёт.' })])
    await fireEvent.click(button('Waiting (1)'))
    expect(screen.queryByText('Записана.')).toBeNull()
    expect(screen.getByText('Ждёт.')).toBeDefined()
    await fireEvent.click(button('Recorded (1)'))
    expect(screen.getByText('Записана.')).toBeDefined()
    expect(screen.queryByText('Ждёт.')).toBeNull()
  })

  it('plays the recorded lines in order', async () => {
    await show([done('a'), line({ uid: 'b', text: 'Вторая.' }), done('c', { text: 'Третья.' })])
    await fireEvent.click(button('Play the recorded lines'))
    const src = () => media.sound!.src
    expect(src()).toMatch(/voicelines\/a\.wav$/)
    expect(button('Pause')).toBeDefined()
    media.sound!.dispatchEvent(new Event('ended'))
    await expect.poll(src).toMatch(/voicelines\/c\.wav$/)
    media.sound!.dispatchEvent(new Event('ended'))
    await expect.poll(() => screen.queryByRole('button', { name: 'Play the recorded lines' })).not.toBeNull()
  })
})
