import { beforeEach, describe, expect, it } from 'vitest'
import { Answer, fakeApi } from '../../test/fakeApi'
import { book, job, jobs as jobsReply, line, live as liveReply, stages, status, voice } from '../../test/samples'
import { stepStates } from '../logic/steps'
import { facts } from './facts.svelte'
import { files, reset as resetFiles } from './files.svelte'
import { heard, reset as resetHeard } from './heard.svelte'
import { jobs, reset as resetJobs } from './jobs.svelte'
import { lines, reset as resetLines } from './lines.svelte'
import { live, reset as resetLive } from './live.svelte'
import { project, reset as resetProject } from './project.svelte'
import { reset as resetVoices, voices } from './voices.svelte'

const rows = [
  line({ uid: 'a', status: 'done' }),
  line({ uid: 'b', speaker: 'КЕННЕТ' }),
  line({ uid: 'c', speaker: 'БЕРГ', status: 'error' }),
  line({ uid: 'd', text: '—', has_word: false }),
]
const route = { engine: 'drama3' }
const cast = [
  voice({ name: 'NARRATOR', description: { description: 'x', ref_text: 'y' }, route }),
  voice({ name: 'БЕРГ', route, problems: ['The clip is missing.'] }),
  voice({ name: 'КЕННЕТ', config: { alias_of: 'NARRATOR' } }),
]
const replies = {
  'GET /api/project/status': status({ lines: 4 }),
  'GET /api/book': book(),
  'GET /api/chunks': new Answer(rows, { 'X-Chunks-Version': 'v1' }),
  'GET /api/voices': new Answer(cast, { 'X-Voices-Revision': 'r1' }),
  'GET /api/exports': { final: {}, preview: { mp3: {} }, folder: null, can_open_folder: false },
  'GET /api/script/live': liveReply({ parts: { done: 31, total: 51 } }),
  'GET /api/jobs': jobsReply(),
}
const load = () => Promise.all([jobs, project, lines, voices, files, live].map(store => store.refresh()))

beforeEach(() => {
  resetJobs()
  resetProject()
  resetLines()
  resetLive()
  resetVoices()
  resetFiles()
  localStorage.clear()
  resetHeard()
})

describe('the facts', () => {
  it('counts what the stores have', async () => {
    fakeApi(replies)
    await load()
    expect(facts()).toMatchObject({
      book: 'example1.txt', scripted: true, single: false, lines: 4, speakers: 3, percent: 60, started: true, job: null,
      aliases: 1, described: 1, voiced: 2, recorded: 1, toRecord: 2, preview: true, final: false, toCheck: null, unheard: 0,
    })
    expect(voices.revision).toBe('r1')
    expect([voices.works('КЕННЕТ'), voices.works('БЕРГ'), voices.works('nobody')]).toEqual([true, false, false])
  })

  it('counts the voices that were not heard', async () => {
    const clip = (name: string) => voice({ name, route, has_voice: true, config: { type: 'clone', ref_audio: `designed_voices/${name}.wav` } })
    const voicesReply = [clip('NARRATOR'), clip('БЕРГ'), voice({ name: 'КЕННЕТ', has_voice: true, config: { alias_of: 'NARRATOR' } })]
    fakeApi({ ...replies, 'GET /api/voices': new Answer(voicesReply, { 'X-Voices-Revision': 'r1' }) })
    await load()
    expect(facts().unheard).toBe(2)
    heard.add('designed_voices/NARRATOR.wav')
    expect(facts().unheard).toBe(1)
  })

  it('has no script while one is made', async () => {
    fakeApi({ ...replies, 'GET /api/jobs': jobsReply({ active: [job()] }) })
    await load()
    expect([facts().scripted, facts().job?.kind]).toEqual([false, 'script'])
  })

  it('keeps the script while only its lost speakers are asked for', async () => {
    fakeApi({ ...replies, 'GET /api/jobs': jobsReply({ active: [job({ scope: 'lost_speakers' })] }) })
    await load()
    expect(facts().scripted).toBe(true)
  })

  it('another book hides the lines of the old one', async () => {
    fakeApi({
      ...replies,
      'GET /api/project/status': status({ lines: 1199, stages: stages({ other_book: true }) }),
      'GET /api/book': book({ name: 'example2.txt' }),
      'GET /api/exports': { final: {}, preview: {}, folder: null, can_open_folder: false },
      'GET /api/script/live': liveReply(),
    })
    await load()
    expect([facts().scripted, facts().lines, lines.all, voices.rows]).toEqual([false, 0, [], []])
    expect(stepStates(facts()).map(s => s.line)).toEqual(['example2.txt', 'Not started', 'Not started', 'Not started', 'Not made yet'])
  })
})
