import { describe, expect, it } from 'vitest'
import type { Details } from '../api/types'
import { conditionsOf, fileTime, fileSize, previewHintOf, requestOf } from './finals'
import type { Counts } from './recording'

const counts = (change: Partial<Counts> = {}): Counts => ({
  total: 1199, recorded: 1199, passed: 1199, checking: 0, toCheck: 0, waiting: 0, notChecked: 0, ...change,
})
const book = { differences: 0, lost: 0, voiced: 19, speakers: 19, checksOn: true }
const texts = (c: Counts, f: Partial<typeof book> = {}) => conditionsOf(c, { ...book, ...f }).map(x => [x.ok, x.text, x.screen])

describe('what the final file needs', () => {
  it('is met', () =>
    expect(texts(counts())).toEqual([
      [true, 'Every word of the book is in the script', null],
      [true, 'Every speaker has a voice', null],
      [true, 'All 1,199 lines are recorded', null],
      [true, 'Every recording passed the check', null],
    ]))

  it('names what is not met', () =>
    expect(
      texts(counts({ recorded: 36, waiting: 1163, toCheck: 3, checking: 2, notChecked: 12 }), { differences: 1, lost: 2, voiced: 16 }),
    ).toEqual([
      [false, '1 difference from the book', 'script'],
      [false, '2 lines have no speaker', 'script'],
      [false, '16 of 19 speakers have a voice', 'voices'],
      [false, '1,163 lines are not recorded yet', 'recording'],
      [false, '3 recordings to check', 'recording'],
      [false, '2 recordings are being checked', 'recording'],
      [false, '12 recordings are not checked', 'recording'],
    ]))

  it('needs no check with the checks off', () =>
    expect(texts(counts({ notChecked: 5 }), { checksOn: false }).at(-1)).toEqual([true, 'The checks are switched off', null]))
})

const details: Details = {
  title: 'Книга', author: 'A', narrator: 'N', year: '2020', description: 'D', chapter_per_line: true,
}

describe('what is said at the preview', () => {
  const counted = (recorded: number, toCheck: number): Counts => ({
    total: 40, recorded, passed: recorded - toCheck, checking: 0, toCheck, waiting: 40 - recorded, notChecked: 0,
  })

  it('is how many lines it holds', () =>
    expect(previewHintOf(counted(36, 0), undefined)).toBe('A preview holds the 36 lines recorded so far. Needs no model.'))

  it('leaves out the lines to check', () =>
    expect(previewHintOf(counted(36, 2), undefined)).toBe(
      'A preview holds 34 of the 36 lines recorded so far. Needs no model.',
    ))

  it('is why there is none', () => {
    expect(previewHintOf(counted(36, 2), '1 difference from the book')).toBe('1 difference from the book')
    expect(previewHintOf(counted(0, 0), undefined)).toBe('A preview needs at least one recorded line.')
    expect(previewHintOf(counted(1, 1), undefined)).toBe(
      'A preview needs at least one recorded line that is not to check.',
    )
  })
})

describe('the request for a file', () => {
  it.each([
    ['mp3', false, { path: '/api/merge', body: { allow_partial: false } }],
    ['mp3', true, { path: '/api/merge', body: { allow_partial: true } }],
    ['audacity', false, { path: '/api/export_audacity', body: { allow_partial: false } }],
    [
      'm4b',
      true,
      {
        path: '/api/merge_m4b',
        body: {
          allow_partial: true, title: 'Книга', author: 'A', narrator: 'N', year: '2020', description: 'D', per_chunk_chapters: true,
        },
      },
    ],
  ] as const)('%s, preview %s', (kind, preview, request) => expect(requestOf(kind, preview, details)).toEqual(request))
})

describe('a file in the list', () => {
  it.each([
    [30, 'less than a minute'],
    [240, '4 minutes'],
    [60, '1 minute'],
    [8040, '2 h 14 min'],
  ])('lasts %d s', (seconds, text) => expect(fileTime(seconds)).toBe(text))

  it.each([
    [127_926_272, '122 MB'],
    [4_200_000, '4 MB'],
    [20_480, '20 KB'],
  ])('is %d bytes', (bytes, text) => expect(fileSize(bytes)).toBe(text))
})
