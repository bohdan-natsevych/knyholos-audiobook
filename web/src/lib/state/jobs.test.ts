import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fakeApi, Refused } from '../../test/fakeApi'
import { job, jobs as reply } from '../../test/samples'
import { jobs, reset } from './jobs.svelte'
import { notices, reset as resetNotices } from './notices.svelte'
import { route } from './route.svelte'

beforeEach(() => {
  localStorage.clear()
  reset()
  resetNotices()
})

describe('jobs', () => {
  it('two presses start one job', async () => {
    const api = fakeApi({ 'POST /api/generate_script': { status: 'started', job_id: 'j' }, 'GET /api/jobs': reply() })
    const [a, b] = await Promise.all([jobs.start('/api/generate_script', {}), jobs.start('/api/generate_script', {})])
    expect([a?.job_id, b]).toEqual(['j', null])
    expect(api.calls.filter(c => c.method === 'POST')).toHaveLength(1)
  })

  it('shows the work that another window started', async () => {
    const running = job({ id: 'other', kind: 'render', title: 'Recording the lines' })
    const api = fakeApi({
      'POST /api/generate_script': new Refused(409, { detail: 'audio rendering is running: wait until it has finished.', job: running }),
      'GET /api/jobs': reply({ active: [running] }),
    })
    expect(await jobs.start('/api/generate_script', {})).toBeNull()
    expect(api.calls.map(c => c.path)).toEqual(['/api/generate_script', '/api/jobs'])
    expect(notices.list.map(n => [n.tone, n.text])).toEqual([['plain', 'audio rendering is running: wait until it has finished.']])
    expect(jobs.shown?.id).toBe('other')
  })

  it('tells a refusal in red, with the way to the log', async () => {
    fakeApi({ 'POST /api/generate_script': new Refused(400, { detail: 'No input file selected' }) })
    expect(await jobs.start('/api/generate_script', {})).toBeNull()
    expect(notices.list.map(n => [n.tone, n.text, n.buttons.map(b => b.text)])).toEqual([['bad', 'No input file selected', ['Show log']]])
  })

  it('offers the Settings and the same work again for a model that is not there', async () => {
    const api = fakeApi({
      'POST /api/review_script': new Refused(409, { detail: 'The text model is not downloaded.', model_error: true }),
      'GET /api/jobs': reply(),
    })
    const started = vi.fn()
    expect(await jobs.start('/api/review_script', { a: 1 }, { started })).toBeNull()
    expect(notices.list.map(n => [n.tone, n.text, n.buttons.map(b => b.text)])).toEqual([
      ['plain', 'The text model is not downloaded.', ['Show log', 'Open Settings', 'Try again']],
    ])
    notices.list[0]!.buttons[1]!.press()
    expect([route.screen, route.section]).toEqual(['settings', 'models'])
    api.replies['POST /api/review_script'] = { status: 'started', job_id: 'j' }
    notices.list[0]!.buttons[2]!.press()
    await expect.poll(() => started.mock.calls).toEqual([[{ status: 'started', job_id: 'j' }]])
    expect(api.calls.filter(c => c.method === 'POST').map(c => c.body)).toEqual([{ a: 1 }, { a: 1 }])
    expect(notices.list).toEqual([])
  })

  it('offers the Settings for a graphics card that is not there', async () => {
    fakeApi({ 'POST /api/generate_batch_fast': new Refused(409, { detail: 'This PC has no graphics card 1.', device_error: true }) })
    await jobs.start('/api/generate_batch_fast', {})
    expect(notices.list.map(n => [n.tone, n.text, n.buttons.map(b => b.text)])).toEqual([
      ['plain', 'This PC has no graphics card 1.', ['Open Settings']],
    ])
  })

  it('shows one refusal, that of the last start', async () => {
    fakeApi({ 'POST /api/generate_script': new Refused(400, { detail: 'No.' }) })
    await jobs.start('/api/generate_script', {})
    await jobs.start('/api/generate_script', {})
    expect(notices.list.map(n => n.text)).toEqual(['No.'])
  })

  it('can start work again whose model did not start', async () => {
    const api = fakeApi({ 'POST /api/review_script': { status: 'started', job_id: 'j1' }, 'GET /api/jobs': reply() })
    await jobs.start('/api/review_script', { a: 1 })
    api.replies['GET /api/jobs'] = reply({ ended: { review: job({ kind: 'review', state: 'failed', error: 'x' }) } })
    await jobs.refresh()
    jobs.again!()
    await expect.poll(() => api.calls.filter(c => c.method === 'POST').map(c => c.body)).toEqual([{ a: 1 }, { a: 1 }])
  })

  it('cannot start work again that another window started', async () => {
    fakeApi({ 'GET /api/jobs': reply({ ended: { review: job({ id: 'other', kind: 'review', state: 'failed', error: 'x' }) } }) })
    await jobs.refresh()
    expect([jobs.ended?.id, jobs.again]).toEqual(['other', null])
  })

  it('shows the first job of the order, and neither checks of clips nor training', async () => {
    fakeApi({ 'GET /api/jobs': reply({ active: [job({ id: '1', kind: 'clip_check' }), job({ id: '2', kind: 'line' }), job({ id: '3', kind: 'render' })] }) })
    await jobs.refresh()
    expect(jobs.shown?.id).toBe('3')
  })

  it('tells how the last work ended until it is closed', async () => {
    const failed = job({ id: 'f', state: 'failed', error: 'x', finished_at: 20 })
    const ended = {
      script: failed,
      line: job({ id: 'l', kind: 'line', state: 'succeeded', finished_at: 30 }),
      clip_check: job({ id: 'c', kind: 'clip_check', state: 'succeeded', finished_at: 40 }),
      merge: job({ id: 'm', kind: 'merge', state: 'succeeded', finished_at: 10 }),
    }
    fakeApi({ 'GET /api/jobs': reply({ ended }) })
    await jobs.refresh()
    expect(jobs.ended?.id).toBe('f')
    jobs.dismiss()
    expect(jobs.ended).toBeNull()
    reset() // the page is opened again
    await jobs.refresh()
    expect(jobs.ended).toBeNull()
  })

  it('shows no card for a sample that was made', async () => {
    const sample = job({ id: 's', kind: 'voices', state: 'succeeded', outputs: { audio_url: '/x.wav' }, finished_at: 20 })
    fakeApi({ 'GET /api/jobs': reply({ ended: { voices: sample } }) })
    await jobs.refresh()
    expect(jobs.ended).toBeNull()
  })

  it('has what the page says itself until it is closed or work starts', async () => {
    const api = fakeApi({ 'GET /api/jobs': reply({ ended: { merge: job({ id: 'm', kind: 'merge', state: 'succeeded', finished_at: 1 }) } }) })
    await jobs.refresh()
    jobs.tell('All 3 voices are heard.')
    expect([jobs.told, jobs.ended]).toEqual(['All 3 voices are heard.', null])
    jobs.dismiss()
    expect([jobs.told, jobs.ended]).toEqual([null, null]) // what ended before it stays closed
    jobs.tell('All 3 voices are heard.')
    api.replies['GET /api/jobs'] = reply({ active: [job()] })
    await jobs.refresh()
    expect(jobs.told).toBeNull()
  })

  it('shows no ended work while work runs', async () => {
    fakeApi({ 'GET /api/jobs': reply({ active: [job()], ended: { merge: job({ id: 'm', kind: 'merge', state: 'succeeded' }) } }) })
    await jobs.refresh()
    expect(jobs.ended).toBeNull()
  })

  it('calls who waits for the end of work, once', async () => {
    const api = fakeApi({ 'GET /api/jobs': reply({ active: [job()], ended: { merge: job({ id: 'm', kind: 'merge', state: 'succeeded' }) } }) })
    const told: string[] = []
    jobs.whenEnded(ended => told.push(ended.id))
    await jobs.refresh()
    api.replies['GET /api/jobs'] = reply({ ended: { script: job({ state: 'succeeded' }) } })
    await jobs.refresh()
    await jobs.refresh()
    expect(told).toEqual(['j1'])
  })

  it('notices work that began and ended between two looks', async () => {
    const api = fakeApi({ 'GET /api/jobs': reply({ ended: { merge: job({ id: 'm', kind: 'merge', state: 'succeeded' }) } }) })
    const told: string[] = []
    jobs.whenEnded(ended => told.push(ended.id))
    await jobs.refresh()
    expect(told).toEqual([]) // it ended before the page was opened
    api.replies['GET /api/jobs'] = reply({ ended: { merge: job({ id: 'n', kind: 'merge', state: 'succeeded' }) } })
    await jobs.refresh()
    await jobs.refresh()
    expect(told).toEqual(['n'])
  })

  it('asks a job to stop', async () => {
    const api = fakeApi({ 'POST /api/jobs/j1/cancel': { status: 'cancelling' }, 'GET /api/jobs': reply({ active: [job()] }) })
    await jobs.stop(job())
    expect(jobs.stopping.has('j1')).toBe(true)
    expect(api.calls.map(c => c.method)).toEqual(['POST', 'GET'])
  })
})
