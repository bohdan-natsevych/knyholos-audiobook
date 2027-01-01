import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fakeApi, Refused } from '../../test/fakeApi'
import { book, models as reply, status } from '../../test/samples'
import { models, reset as resetModels } from './models.svelte'
import { notices, reset as resetNotices } from './notices.svelte'
import { project, reset as resetProject } from './project.svelte'
import { questions, reset as resetQuestions } from './questions.svelte'

beforeEach(() => {
  resetModels()
  resetNotices()
  resetProject()
  resetQuestions()
})

describe('the project', () => {
  it('has the state and the book', async () => {
    fakeApi({ 'GET /api/project/status': status(), 'GET /api/book': book() })
    await project.refresh()
    expect([project.status?.lines, project.book?.name]).toEqual([3, 'example1.txt'])
  })

  it('has no book while none is loaded, and keeps the book that it has', async () => {
    const api = fakeApi({ 'GET /api/project/status': status(), 'GET /api/book': book() })
    await project.refresh()
    const first = project.book
    await project.refresh()
    expect(project.book).toBe(first)
    api.replies['GET /api/book'] = new Refused(404, { detail: 'No book is loaded.' })
    await project.refresh()
    expect(project.book).toBeNull()
  })
})

describe('the models', () => {
  it('gives the plan of an action and closes a model', async () => {
    const api = fakeApi({ 'GET /api/models': reply(), 'POST /api/models/text/close': { status: 'closed' } })
    expect(models.planOf('record')).toBeNull()
    await models.refresh()
    expect(models.planOf('record')?.needs).toEqual(['speech'])
    await models.close('text')
    expect(api.calls.map(c => c.method + ' ' + c.path)).toContain('POST /api/models/text/close')
  })

  it('tells why a model could not be closed', async () => {
    fakeApi({ 'POST /api/models/text/close': new Refused(409, { detail: 'The model is in use.' }), 'GET /api/models': reply() })
    await models.close('text')
    expect(notices.list.map(n => [n.tone, n.text])).toEqual([['bad', 'The model is in use.']])
  })
})

describe('questions and notices', () => {
  it('a new question cancels the one before', async () => {
    const first = questions.ask({ title: 'a', text: '', yes: 'y' })
    const second = questions.ask({ title: 'b', text: '', yes: 'y' })
    expect(await first).toBeNull()
    questions.answer({})
    expect(await second).toEqual({})
    expect(questions.current).toBeNull()
  })

  it('a notice with a time goes by itself', () => {
    vi.useFakeTimers()
    notices.show({ text: 'Saved.', tone: 'ok', buttons: [], seconds: 5 })
    const id = notices.show({ text: 'Stays.', tone: 'plain', buttons: [] })
    vi.advanceTimersByTime(5000)
    expect(notices.list.map(n => n.text)).toEqual(['Stays.'])
    notices.close(id)
    expect(notices.list).toEqual([])
    vi.useRealTimers()
  })
})
