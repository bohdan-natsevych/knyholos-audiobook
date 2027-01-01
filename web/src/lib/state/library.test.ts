import { beforeEach, expect, it } from 'vitest'
import { resetAll } from '../../test/app'
import { fakeApi, Refused } from '../../test/fakeApi'
import { book, status } from '../../test/samples'
import { library } from './library.svelte'
import { notices } from './notices.svelte'
import { player } from './player.svelte'
import { project } from './project.svelte'

beforeEach(resetAll)

const designed = [
  { id: 'd1', name: 'Lady Narrator', filename: 'lady.wav', description: 'Warm.', sample_text: 'Hello.', language: 'English' },
  { id: 'd2', name: 'КЕННЕТ', filename: 'k.wav', description: 'Low.', sample_text: 'Да.', language: 'Russian', persona: 'КЕННЕТ', source_id: 'abc' },
  { id: 'd3', name: 'БЕРГ', filename: 'b.wav', description: '', sample_text: '', language: null, persona: 'БЕРГ', source_id: 'other' },
]
const recordings = [{ id: 'r1', name: 'my_voice.wav', filename: 'my_voice_1.wav', language: 'Russian', seconds: 18.2 }]
const replies = {
  'GET /api/voice_design/list': designed,
  'GET /api/clone_voices/list': recordings,
  'GET /api/project/status': status(),
  'GET /api/book': book(),
}

it('has the saved voices of both libraries, and says where each is from', async () => {
  fakeApi(replies)
  await library.refresh()
  expect(library.entries.map(e => e.from)).toEqual(['you', 'other', 'other', 'you']) // no book yet
  await project.refresh()
  expect(library.entries).toEqual([
    { id: 'd1', kind: 'designed', name: 'Lady Narrator', clip: 'designed_voices/lady.wav', text: 'Hello.', description: 'Warm.', language: 'English', from: 'you', seconds: null },
    { id: 'd2', kind: 'designed', name: 'КЕННЕТ', clip: 'designed_voices/k.wav', text: 'Да.', description: 'Low.', language: 'Russian', from: 'book', seconds: null },
    { id: 'd3', kind: 'designed', name: 'БЕРГ', clip: 'designed_voices/b.wav', text: null, description: null, language: null, from: 'other', seconds: null },
    { id: 'r1', kind: 'recording', name: 'my_voice.wav', clip: 'clone_voices/my_voice_1.wav', text: null, description: null, language: 'Russian', from: 'you', seconds: 18.2 },
  ])
})

it('deletes a voice from its library and stops its sound', async () => {
  const api = fakeApi({ ...replies, 'DELETE /api/voice_design/d1': { status: 'deleted' }, 'DELETE /api/clone_voices/r1': { status: 'deleted' } })
  await library.refresh()
  player.toggle({ key: 'saved:designed:d1', src: '/designed_voices/lady.wav' })
  api.replies['GET /api/voice_design/list'] = designed.slice(1)
  expect(await library.remove(library.entries[0]!)).toBe(true)
  expect([player.key, library.entries.length]).toEqual([null, 3])
  expect(await library.remove(library.entries.at(-1)!)).toBe(true)
  expect(api.calls.filter(c => c.method === 'DELETE').map(c => c.path)).toEqual(['/api/voice_design/d1', '/api/clone_voices/r1'])
})

it('says why a voice was not deleted', async () => {
  fakeApi({ ...replies, 'DELETE /api/voice_design/d1': new Refused(409, { detail: 'Wait until it has finished.' }) })
  await library.refresh()
  expect(await library.remove(library.entries[0]!)).toBe(false)
  expect(notices.list.map(n => n.text)).toEqual(['Wait until it has finished.'])
  expect(library.entries.length).toBe(4)
})

it('stops the sound of a voice whose audio was replaced or that is gone', async () => {
  const api = fakeApi(replies)
  await library.refresh()
  player.toggle({ key: 'saved:designed:d1', src: '/designed_voices/lady.wav' })
  await library.refresh()
  expect(player.key).toBe('saved:designed:d1') // the same file
  api.replies['GET /api/voice_design/list'] = [{ ...designed[0], filename: 'lady_new.wav' }, ...designed.slice(1)]
  await library.refresh()
  expect([player.key, player.playing]).toEqual([null, false])

  player.toggle({ key: 'saved:recording:r1', src: '/clone_voices/my_voice_1.wav' })
  api.replies['GET /api/clone_voices/list'] = []
  await library.refresh()
  expect(player.key).toBeNull()

  player.toggle({ key: 'voice:A', src: '/designed_voices/a.wav' })
  await library.refresh()
  expect(player.key).toBe('voice:A') // not a saved voice
})
