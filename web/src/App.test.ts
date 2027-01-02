import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import App from './App.svelte'
import { route } from './lib/state/route.svelte'
import { everything, resetAll } from './test/app'
import { fakeApi, Refused } from './test/fakeApi'
import { job, jobs, status } from './test/samples'

beforeEach(resetAll)

const link = (name: string) => screen.getByRole('link', { name: new RegExp('^' + name) })
const open = (replies: Record<string, unknown> = {}, hash = '') => {
  const api = fakeApi(everything(replies))
  location.hash = hash
  route.read()
  render(App)
  return api
}
const nav = () => screen.getByRole('navigation', { name: 'Steps' })

describe('the frame', () => {
  it('opening screens asks and never changes anything', async () => {
    const api = open()
    await within(nav()).findByText('2 speakers')
    for (const name of ['Script', 'Voices', 'Recording', 'Audiobook', 'Saved voices', 'Settings', 'Book']) {
      await fireEvent.click(link(name))
      const current = name === 'Saved voices' || name === 'Settings' ? 'page' : 'step'
      await expect.poll(() => link(name).getAttribute('aria-current')).toBe(current)
    }
    expect(api.calls.filter(c => c.method !== 'GET')).toEqual([])
    expect(api.calls.length).toBeGreaterThan(8)
  })

  it('shows the state of each step, the models and the memory', async () => {
    open()
    await within(nav()).findByText('2 speakers')
    await within(nav()).findByText('example1.txt')
    expect(link('Book').textContent).toContain('example1.txt')
    expect(link('Audiobook').textContent).toContain('Not made yet')
    const models = within(nav()).getByRole('region', { name: 'Models on this PC' })
    expect(models.textContent).toContain('Text model')
    expect(models.textContent).toContain('GPU memory 0.7 of 12 GB')
    expect(models.textContent).toContain('RAM 19 of 64 GB')
    expect(models.textContent).toContain('Disk 412 GB free')
  })

  it('shows what closes, what opens and why', async () => {
    const why = 'Both do not fit on this graphics card.'
    const running = job({ models: { needs: ['text'], closes: ['speech'], opens: ['text'], why, state: 'closing' } })
    open({ 'GET /api/jobs': jobs({ active: [running] }), 'POST /api/jobs/j1/cancel': { status: 'cancelling' } })
    const card = await screen.findByRole('region', { name: 'Running work' })
    await within(card).findByText('Close the speech model')
    for (const text of ['Making the script', 'Closing', 'Start the text model', 'Split the book into lines', why])
      expect(card.textContent).toContain(text)
    expect(card.textContent).toContain('Why:')
    await fireEvent.click(within(card).getByRole('button', { name: 'Go to Script' }))
    await expect.poll(() => within(card).queryByRole('button', { name: 'Go to Script' })).toBeNull()
    await fireEvent.click(within(card).getByRole('button', { name: 'Stop' }))
    expect((await within(card).findByRole('button', { name: 'Stopping' })).hasAttribute('disabled')).toBe(true)
  })

  it('stays with the log open', async () => {
    open({ 'GET /api/activity': { last: 1, entries: [{ n: 1, time: '12:41:00', who: 'Models', text: 'Text model closed.' }] } })
    await fireEvent.click(screen.getByRole('button', { name: 'Show log' }))
    const log = screen.getByRole('region', { name: 'Log' })
    await within(log).findByText('Text model closed.')
    await fireEvent.click(link('Script'))
    await expect.poll(() => link('Script').getAttribute('aria-current')).toBe('step')
    expect(screen.getByRole('region', { name: 'Log' })).toBeDefined()
    await fireEvent.click(within(log).getByRole('button', { name: 'Work' }))
    expect(log.textContent).toContain('Nothing has run yet.')
    await fireEvent.click(screen.getByRole('button', { name: 'Hide log' }))
    expect(screen.queryByRole('region', { name: 'Log' })).toBeNull()
  })

  it('says when the app is gone', async () => {
    const gone = () => {
      throw new TypeError('no connection')
    }
    const replies = everything()
    const api = fakeApi(Object.fromEntries(Object.keys(replies).map(key => [key, gone])))
    render(App)
    const text = 'Knyholos does not answer. Start it again, and this page goes on.'
    await screen.findByText(text)
    expect(document.querySelector('[inert]')).not.toBeNull()
    Object.assign(api.replies, replies)
    await expect.poll(() => screen.queryByText(text), { timeout: 5000 }).toBeNull()
    expect(document.querySelector('[inert]')).toBeNull()
  })

  it('tells how the last work ended, with the log for a failure', async () => {
    const failed = job({ id: 'f', state: 'failed', error: 'The run wrote no script.', finished_at: 5 })
    open({ 'GET /api/jobs': jobs({ ended: { script: failed } }) })
    await screen.findByText('The run wrote no script.')
    await fireEvent.click(within(screen.getByRole('status')).getByRole('button', { name: 'Show log' }))
    expect(screen.getByRole('region', { name: 'Log' })).toBeDefined()
    await fireEvent.click(screen.getByRole('button', { name: 'Hide this message' }))
    expect(screen.queryByText('The run wrote no script.')).toBeNull()
  })

  it('offers the Settings and the work again when a model did not start', async () => {
    const reason = 'The speech model did not start: its program was not found.'
    const failed = job({
      id: 'r', kind: 'render', state: 'failed', error: reason, outputs: { failed: 2 }, finished_at: 5,
      models: { needs: ['speech'], closes: [], opens: ['speech'], why: '', state: 'failed' },
    })
    open({ 'GET /api/jobs': jobs({ ended: { render: failed } }) })
    await screen.findByText(reason)
    const names = () => within(screen.getByRole('status')).getAllByRole('button').map(b => b.textContent || b.ariaLabel)
    expect(names()).toEqual(['Show log', 'Open Settings', 'Hide this message']) // another window started it
    await fireEvent.click(screen.getByRole('button', { name: 'Open Settings' }))
    expect(location.hash).toBe('#/settings/models')
  })

  it('offers what an interrupted open needs, and hides the rest of the project', async () => {
    const interrupted = { revision: 'Before the voices', backup: 'auto-1', upload: null, started_at: '2027-01-01T12:41:00' }
    const api = open({
      'GET /api/project/status': status({ interrupted_open: interrupted, error: 'The voices file is damaged.' }),
      'POST /api/projects/auto-1/open': { status: 'ok', name: 'auto-1', skipped_outputs: ['a.mp3'], left_files: [], config_damaged: false, changed_clips: 12 },
    })
    await screen.findByText('Opening “Before the voices” was interrupted. Open a version to go on.')
    expect(screen.queryByText('The voices file is damaged.')).toBeNull()
    expect(screen.getByRole('button', { name: 'Open it again' })).toBeDefined()
    await fireEvent.click(screen.getByRole('button', { name: 'Open the backup of 12:41' }))
    await screen.findByText('1 file was damaged and is not in the opened version: a.mp3.')
    await screen.findByText('12 recordings were changed outside Knyholos. They are recorded again with the rest.')
    await fireEvent.click(screen.getByRole('button', { name: 'Show them' }))
    expect(location.hash).toBe('#/recording/waiting')
    expect(api.calls.filter(c => c.method === 'POST').map(c => c.path)).toEqual(['/api/projects/auto-1/open'])
  })

  it('names the settings and files that cannot be used, and puts waiting answers in', async () => {
    const api = open({
      'GET /api/config': new Refused(409, { detail: 'x', problems: ['tts.check_retry_passes: Input should be less than or equal to 3 (value: 99)', 'generation.temperature: Input should be less than or equal to 2 (value: 5)'], config: {}, current_file: 'a', source_id: 'abc', uploaded_sha256: null }),
      'GET /api/project/status': status({ error: 'The voices file is damaged.', waiting_answers: 'kept' }),
      'POST /api/generate_script': { status: 'started', job_id: 'j' },
    })
    await screen.findByText('2 settings cannot be used: “Times to record a failed line again” is 99, “Temperature” is 5.')
    expect(screen.getByRole('button', { name: 'Open Settings' })).toBeDefined()
    expect(screen.getByRole('button', { name: 'Show saved versions' })).toBeDefined()
    await screen.findByText('The answers for the missing speakers are not in the lines yet.')
    await fireEvent.click(screen.getByRole('button', { name: 'Put them in' }))
    await expect.poll(() => api.calls.filter(c => c.method === 'POST').map(c => [c.path, c.body])).toEqual([
      ['/api/generate_script', { source_id: 'abc', only_failed: true }],
    ])
  })

  it('tells about a run from the last start', async () => {
    const running = job({ progress: { step: 'lines', done: 3, total: 5 } })
    open({
      'GET /api/jobs': jobs({ active: [running] }),
      'GET /api/project/status': status({ earlier_run: 'script generation is running: wait until it has finished.' }),
    })
    await screen.findByText('Making the script still runs from the last start of Knyholos: 60% of the book.')
  })

  it('says what Voices and Recording wait for', async () => {
    open({ 'GET /api/project/status': status({ lines: 0 }) }, '#/voices')
    await screen.findByRole('heading', { name: 'Voices need the script' })
    await fireEvent.click(screen.getByRole('button', { name: 'Go to Script' }))
    await expect.poll(() => link('Script').getAttribute('aria-current')).toBe('step')
  })

  it('says how many speakers have a voice', async () => {
    open({}, '#/recording')
    await screen.findByRole('heading', { name: 'Recording needs the voices' })
    await screen.findByText('0 of 2 speakers have a voice.')
    expect(screen.getByRole('button', { name: 'Go to Voices' })).toBeDefined()
  })
})
