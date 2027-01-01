import { beforeEach, describe, expect, it } from 'vitest'
import { resetAll } from '../../test/app'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { book, job, jobs as jobsReply, line, status, voice } from '../../test/samples'
import type { VoiceRow } from '../api/types'
import { jobs } from './jobs.svelte'
import { lines } from './lines.svelte'
import { notices } from './notices.svelte'
import { player } from './player.svelte'
import { project } from './project.svelte'
import { voices } from './voices.svelte'

beforeEach(resetAll)

const MOVED = 'The voices were changed in another window. The list shows them now.'
const clip = 'designed_voices/k.wav'
const kenneth = (change: Partial<VoiceRow> = {}): VoiceRow =>
  voice({ name: 'КЕННЕТ', has_voice: true, seconds: 10, config: { type: 'clone', ref_audio: clip, ref_designer: {} }, ...change })
const listed = (rows: VoiceRow[], revision = 'r1') => new Answer(rows, { 'X-Voices-Revision': revision })
const version = { id: 'v2', ref_audio: 'designed_voices/k2.wav', ref_text: 'New.', description: 'Low.', made_at: '', seconds: 9 }
const check = { takes: [{ audio: 'designed_voices/takes/1.wav', match: 0.7, seconds: 9, text: 'A.', heard_text: 'B.', said: [], heard: [] }] }

const basic = (rows: VoiceRow[] = [kenneth()]) => ({
  'GET /api/project/status': status({ lines: 2 }),
  'GET /api/book': book(),
  'GET /api/chunks': new Answer([line({ uid: 'a', speaker: 'КЕННЕТ' })], { 'X-Chunks-Version': 'v1' }),
  'GET /api/voices': listed(rows),
  'GET /api/jobs': jobsReply(),
})
const changes = (api: ReturnType<typeof fakeApi>) => api.calls.filter(c => c.method !== 'GET').map(c => [c.method, c.path, c.body])

async function load(replies: Record<string, unknown>) {
  const api = fakeApi(replies)
  await Promise.all([project.refresh(), lines.refresh(), voices.refresh()])
  return api
}

describe('the voices of the book', () => {
  it('has the rows that the screens show', async () => {
    await load(basic())
    expect(voices.list.map(r => [r.label, r.state, r.lines])).toEqual([['КЕННЕТ', 'unheard', 1]])
  })

  it('saves with the revision that it has, and has the new one', async () => {
    const api = await load({ ...basic(), 'POST /api/save_voice_config': { status: 'saved', revision: 'r2', voices: {} } })
    api.replies['GET /api/voices'] = listed([kenneth()], 'r2')
    expect(await voices.save({ КЕННЕТ: { alias_of: 'БЕРГ' } })).toBe(true)
    expect(changes(api)).toEqual([['POST', '/api/save_voice_config', { revision: 'r1', voices: { КЕННЕТ: { alias_of: 'БЕРГ' } } }]])
    expect(voices.revision).toBe('r2')
  })

  it('reads the voices again when another window changed them', async () => {
    const api = await load({
      ...basic(),
      'POST /api/save_voice_config': new Refused(409, { detail: 'The voices changed since they were read.', voices_changed: true }),
    })
    api.replies['GET /api/voices'] = listed([kenneth({ lines: 7 })], 'r2')
    expect(await voices.save({ КЕННЕТ: { seed: 1 } })).toBe(false)
    expect([voices.rows[0]!.lines, voices.revision]).toEqual([7, 'r2'])
    expect(notices.list.map(n => [n.tone, n.text])).toEqual([['plain', MOVED]])
  })

  it('gives a refusal to who asks for it, else says it', async () => {
    const api = await load({ ...basic(), 'POST /api/save_voice_config': new Refused(422, { detail: 'The clip is too long.' }) })
    const told: string[] = []
    expect(await voices.save({ КЕННЕТ: {} }, detail => told.push(detail))).toBe(false)
    expect([told, notices.list]).toEqual([['The clip is too long.'], []])
    expect(await voices.save({ КЕННЕТ: {} })).toBe(false)
    expect(notices.list.map(n => [n.tone, n.text])).toEqual([['bad', 'The clip is too long.']])
    expect(api.calls.filter(c => c.path === '/api/voices').length).toBe(1) // nothing changed
  })

  it('writes the texts of a description', async () => {
    const entry = { description: 'Low.', ref_text: 'Said.', edited: true }
    const api = await load({ ...basic([kenneth({ name: 'КЕННЕТ #1' })]), 'PUT /api/voices/%D0%9A%D0%95%D0%9D%D0%9D%D0%95%D0%A2%20%231/description': { description: entry } })
    api.replies['GET /api/voices'] = listed([kenneth({ name: 'КЕННЕТ #1', description: entry })])
    expect(await voices.write('КЕННЕТ #1', 'Low.', 'Said.')).toBe(true)
    expect(changes(api)).toEqual([['PUT', '/api/voices/%D0%9A%D0%95%D0%9D%D0%9D%D0%95%D0%A2%20%231/description', { description: 'Low.', ref_text: 'Said.' }]])
    expect(voices.rows[0]!.description).toEqual(entry)
  })

  it('keeps what it has of a description that was not saved', async () => {
    await load({ ...basic(), 'PUT /api/voices/%D0%9A%D0%95%D0%9D%D0%9D%D0%95%D0%A2/description': new Refused(409, { detail: 'Another process is saving the descriptions.' }) })
    expect(await voices.write('КЕННЕТ', 'Low.', 'Said.')).toBe(false)
    expect(notices.list.map(n => n.text)).toEqual(['Another process is saving the descriptions.'])
  })

  it('starts the describing and the creating', async () => {
    const api = await load({
      ...basic(),
      'POST /api/voices/describe': { status: 'started', job_id: 'd1' },
      'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: ['КЕННЕТ'] },
    })
    await voices.describe(true)
    await voices.create(null)
    await voices.create(['КЕННЕТ'])
    expect(changes(api)).toEqual([
      ['POST', '/api/voices/describe', { again: true }],
      ['POST', '/api/voices/create', { speakers: null }],
      ['POST', '/api/voices/create', { speakers: ['КЕННЕТ'] }],
    ])
  })

  it('knows which voices its own job makes, until they are there', async () => {
    const noVoice = kenneth({ has_voice: false, config: {}, seconds: null })
    const api = await load({
      ...basic([noVoice, kenneth({ name: 'БЕРГ' })]),
      'POST /api/voices/create': { status: 'started', job_id: 'c1', speakers: ['КЕННЕТ', 'БЕРГ'] },
    })
    api.replies['GET /api/jobs'] = jobsReply({ active: [job({ id: 'c1', kind: 'voices' })] })
    await voices.create(null)
    expect([voices.making('КЕННЕТ'), voices.making('БЕРГ'), voices.making('НИКТО')]).toEqual(['voice', 'version', null])
    api.replies['GET /api/voices'] = listed([kenneth(), kenneth({ name: 'БЕРГ' })])
    await voices.refresh()
    expect([voices.making('КЕННЕТ'), voices.making('БЕРГ')]).toEqual([null, 'version'])
    api.replies['GET /api/jobs'] = jobsReply({ ended: { voices: job({ id: 'c1', kind: 'voices', state: 'succeeded' }) } })
    await jobs.refresh()
    expect(voices.making('БЕРГ')).toBeNull()
  })

  it('uses and drops a version, keeps a voice and settles a sample', async () => {
    const row = kenneth({ version, sample_check: check })
    const name = '%D0%9A%D0%95%D0%9D%D0%9D%D0%95%D0%A2'
    const api = await load({
      ...basic([row]),
      [`POST /api/voices/${name}/version`]: { backup: 'b', voice_revision: 'r2' },
      [`DELETE /api/voices/${name}/version`]: { voice_revision: 'r3' },
      [`POST /api/voices/${name}/keep`]: { status: 'saved', voice_id: 'x' },
      [`POST /api/voices/${name}/ref_check`]: { status: 'ok' },
    })
    expect(await voices.useVersion('КЕННЕТ')).toBe(true)
    expect(await voices.dropVersion('КЕННЕТ')).toBe(true)
    expect(await voices.keep('КЕННЕТ', 'Aunt May')).toBe(true)
    expect(await voices.settle('КЕННЕТ', 1, 'heard')).toBe(true)
    expect(changes(api)).toEqual([
      ['POST', `/api/voices/${name}/version`, { id: 'v2' }],
      ['DELETE', `/api/voices/${name}/version?id=v2`, null],
      ['POST', `/api/voices/${name}/keep`, { name: 'Aunt May' }],
      ['POST', `/api/voices/${name}/ref_check`, { take: 1, use: 'heard', ref_audio: clip }],
    ])
  })

  it('stops the sound of a clip that is gone', async () => {
    const api = await load(basic([kenneth({ version })]))
    player.toggle({ key: 'version:КЕННЕТ', src: '/designed_voices/k2.wav' })
    await voices.refresh()
    expect(player.key).toBe('version:КЕННЕТ') // still there
    api.replies['GET /api/voices'] = listed([kenneth()])
    await voices.refresh()
    expect([player.key, player.playing]).toEqual([null, false])

    player.toggle({ key: 'voice:КЕННЕТ', src: '/designed_voices/k.wav' })
    api.replies['GET /api/voices'] = listed([kenneth({ config: { type: 'clone', ref_audio: 'designed_voices/new.wav' } })])
    await voices.refresh()
    expect(player.key).toBeNull()

    player.toggle({ key: 'saved:designed:x', src: '/designed_voices/x.wav' })
    await voices.refresh()
    expect(player.key).toBe('saved:designed:x') // not a voice of the book
  })

  it('takes no list that was asked for before a later one', async () => {
    const api = await load(basic())
    let answer: (reply: unknown) => void = () => {}
    api.replies['GET /api/voices'] = () => new Promise(resolve => (answer = resolve))
    const slow = voices.refresh()
    await Promise.resolve()
    const held = answer
    api.replies['GET /api/voices'] = listed([kenneth({ lines: 9 })], 'r9')
    await voices.refresh()
    held(listed([kenneth({ lines: 2 })], 'r2'))
    await slow
    expect([voices.rows[0]!.lines, voices.revision]).toEqual([9, 'r9'])
  })
})
