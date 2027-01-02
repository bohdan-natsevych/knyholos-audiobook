import { beforeEach, describe, expect, it } from 'vitest'
import { Answer, fakeApi, Refused } from '../../test/fakeApi'
import { line, stages, status } from '../../test/samples'
import { textCheck } from '../logic/scriptChecks.test'
import { lines, reset as resetLines } from './lines.svelte'
import { project, reset as resetProject } from './project.svelte'
import { route } from './route.svelte'
import { reset, scriptChecks } from './scriptChecks.svelte'

const open = { revision: 'whole', backup: null, upload: null, started_at: null }
const replies = (version: string) => ({
  'GET /api/chunks': new Answer([line({ uid: 'a' })], { 'X-Chunks-Version': version }),
  'GET /api/text_check': textCheck([]) as unknown,
  'GET /api/speaker_checks': { flags: [] },
  'GET /api/script/review_changes': { speakers: {} },
})

describe('when the script is compared with the book', () => {
  beforeEach(() => {
    reset()
    resetLines()
    resetProject()
    route.go('script')
    project.status = status({ lines: 1, stages: stages({}) })
  })
  const compared = (api: ReturnType<typeof fakeApi>) => api.calls.filter(call => call.path === '/api/text_check').length

  it('is once for the same lines', async () => {
    const api = fakeApi(replies('v1'))
    await lines.refresh()
    await scriptChecks.poll()
    project.status = status({ lines: 1, stages: stages({}) })
    await scriptChecks.poll()
    expect([compared(api), !!scriptChecks.text]).toEqual([1, true])
  })

  it('is when an interrupted open was ended, also for the same lines', async () => {
    const api = fakeApi(replies('v1'))
    await lines.refresh()
    project.status = status({ lines: 1, stages: stages({}), interrupted_open: open })
    await scriptChecks.poll()
    expect(compared(api)).toBe(0)
    project.status = status({ lines: 1, stages: stages({}) })
    await scriptChecks.poll()
    expect([compared(api), !!scriptChecks.text]).toEqual([1, true])
  })

  it('is again after a refusal once the project was asked about', async () => {
    const api = fakeApi({ ...replies('v1'), 'GET /api/text_check': new Refused(409, { detail: 'text_check.json is damaged' }) })
    await lines.refresh()
    await scriptChecks.poll()
    await scriptChecks.poll()
    expect([compared(api), scriptChecks.text]).toEqual([1, null])
    api.replies['GET /api/text_check'] = textCheck([])
    project.status = status({ lines: 1, stages: stages({}) })
    await scriptChecks.poll()
    expect([compared(api), !!scriptChecks.text]).toEqual([2, true])
  })
})
