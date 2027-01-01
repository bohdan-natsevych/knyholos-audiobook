import { describe, expect, it } from 'vitest'
import { line, voice } from '../../test/samples'
import type { VoiceRow } from '../api/types'
import { clipOfKey, creatable, leadsTo, openingSample, phaseOf, presetName, rowsOf, samePerson, trackOf, type Row, type VoiceState } from './voiceRows'

const clip = 'designed_voices/k.wav'
const described = { description: 'Low.', ref_text: 'Said to be read.' }
const clone = (change: Partial<VoiceRow> = {}, config: VoiceRow['config'] = {}): VoiceRow =>
  voice({
    name: 'КЕННЕТ', lines: 5, has_voice: true, seconds: 12, description: described,
    config: { type: 'clone', ref_audio: clip, ref_text: 'Said in the clip.', ref_designer: {}, ...config }, ...change,
  })
const bare = (change: Partial<VoiceRow> = {}): VoiceRow => voice({ name: 'КЕННЕТ', config: {}, ...change })
const never = (_clip: string) => false
const only = (v: VoiceRow, heard: (clip: string) => boolean = never): Row => rowsOf([v], [], heard)[0]!
const version = { id: 'v2', ref_audio: 'designed_voices/k2.wav', ref_text: 'New.', description: 'Low.', made_at: '', seconds: 9 }
const check = { takes: [{ audio: 'designed_voices/takes/1.wav', match: 0.76, seconds: 9, text: 'A b.', heard_text: 'A c.', said: [], heard: [] }] }

describe('what a row shows', () => {
  it.each<[VoiceState, string, VoiceRow, (c: string) => boolean]>([
    ['waiting', 'No description yet', bare(), never],
    ['no_audio', 'No audio yet', bare({ description: described }), never],
    ['edited', 'Edited by you', bare({ description: { ...described, edited: true } }), never],
    ['unheard', 'Not heard yet', clone(), never],
    ['heard', 'Heard', clone(), c => c === clip],
    ['changed', 'Text changed, voice not yet', clone({ text_changed: true }), () => true],
    ['check', 'Sample to check', clone({ text_changed: true, sample_check: check }), never],
    ['version', 'New version to compare', clone({ sample_check: check, version }), never],
    ['broken', 'No voice works: the clip is missing; too long', clone({ version, problems: ['the clip is missing', 'too long'] }), never],
    ['broken', 'No voice works: choose another voice', bare({ has_voice: true, type_refused: 'choose another voice' }), never],
    ['other', 'Your recording', clone({}, { ref_designer: undefined, ref_audio: 'D:\\me.wav' }), never],
    ['other', 'Ready-made voice, Uncle Fu', bare({ has_voice: true, config: { type: 'custom', voice: 'Uncle_fu' } }), never],
  ])('%s: %s', (state, note, v, heard) => {
    const row = only(v, heard)
    expect([row.state, row.note]).toEqual([state, note])
  })

  it('has the texts, the clip and the source of the voice', () => {
    const row = only(clone())
    expect([row.name, row.lines, row.description, row.sample, row.clip, row.length, row.source, row.target]).toEqual(
      ['Кеннет', 5, 'Low.', 'Said in the clip.', clip, 12, 'description', null])
    expect([only(bare({ description: described })).sample, only(bare()).sample, only(bare()).description]).toEqual(
      ['Said to be read.', null, null])
  })

  it.each([
    ['description', clone()],
    ['description', bare()],
    ['saved', clone({}, { ref_designer: undefined })],
    ['recording', clone({}, { ref_designer: undefined, ref_audio: 'clone_voices/me.wav' })],
    ['recording', clone({}, { ref_designer: undefined, ref_audio: 'D:\\me.wav' })],
    ['ready', bare({ has_voice: true, config: { type: 'custom', voice: 'Ryan' } })],
    ['same', bare({ config: { alias_of: 'БЕРГ' } })],
  ] as const)('comes from %s', (source, v) => expect(only(v).source).toBe(source))

  it('shows for an alias the voice that it uses in the end', () => {
    const owner = clone({ name: 'АНГАВ', lines: 9 })
    const middle = bare({ name: 'АНДАН', lines: 2, has_voice: true, config: { alias_of: 'АНГАВ' } })
    const first = bare({ name: 'ЦИВ', lines: 1, has_voice: true, config: { alias_of: 'АНДАН' } })
    const rows = rowsOf([first, middle, owner], [], c => c === clip)
    expect(rows.map(r => r.label)).toEqual(['АНГАВ', 'АНДАН', 'ЦИВ'])
    expect(rows.map(r => [r.state, r.note, r.target])).toEqual([
      ['heard', 'Heard', null],
      ['alias', 'Same voice as Ангав', 'АНГАВ'],
      ['alias', 'Same voice as Ангав', 'АНГАВ'],
    ])
    const alias = rows[2]!
    expect([alias.clip, alias.length, alias.description, alias.sample, alias.source]).toEqual(
      [clip, 12, 'Low.', 'Said in the clip.', 'same'])
  })

  it('says that the voice an alias uses is none', () => {
    const rows = rowsOf([bare({ name: 'АНГАВ', lines: 9 }), bare({ name: 'АНДАН', config: { alias_of: 'АНГАВ' } })], [], never)
    expect([rows[1]!.note, rows[1]!.clip]).toEqual(['Same voice as Ангав, who has none', null])
  })

  it('finds no voice in a circle of aliases', () => {
    const rows = rowsOf([
      bare({ name: 'АНДАН', lines: 2, config: { alias_of: 'АНГАВ' } }),
      bare({ name: 'АНГАВ', lines: 1, config: { alias_of: 'АНДАН' } }),
    ], [], never)
    expect(rows.map(r => [r.state, r.note, r.target])).toEqual([
      ['broken', 'No voice works: its aliases lead in a circle: Андан -> Ангав -> Андан', null],
      ['broken', 'No voice works: its aliases lead in a circle: Ангав -> Андан -> Ангав', null],
    ])
  })

  it('has the most lines first and counts what is recorded, also of the aliases', () => {
    const rows = rowsOf(
      [bare({ name: 'A', lines: 1 }), bare({ name: 'NARRATOR', lines: 3 }), bare({ name: 'B', lines: 2, config: { alias_of: 'NARRATOR' } })],
      [
        line({ uid: '1', speaker: 'NARRATOR', status: 'done' }),
        line({ uid: '2', speaker: 'NARRATOR', status: 'done', has_word: false }),
        line({ uid: '3', speaker: 'NARRATOR' }),
        line({ uid: '4', speaker: 'B', status: 'done' }),
      ],
      never,
    )
    expect(rows.map(r => [r.name, r.recorded])).toEqual([['Narrator', 2], ['B', 1], ['A', 0]])
  })

  it('names the ready-made voices', () => {
    expect([presetName('Ono_anna'), presetName('Uncle_fu'), presetName('Ryan')]).toEqual(['Ono Anna', 'Uncle Fu', 'Ryan'])
  })
})

describe('the sounds of the rows', () => {
  it('gives the sound of a row, none without a clip or for a file elsewhere', () => {
    expect(trackOf(only(clone()))).toEqual({ key: 'voice:КЕННЕТ', src: '/designed_voices/k.wav', length: 12, clip })
    expect(trackOf(only(bare()))).toBeNull()
    expect(trackOf(only(clone({}, { ref_audio: 'D:\\me.wav' })))).toBeNull()
  })

  it('knows which file a key stands for now', () => {
    const rows = rowsOf([clone({ version, sample_check: check })], [], never)
    expect(clipOfKey(rows, 'voice:КЕННЕТ')).toBe(clip)
    expect(clipOfKey(rows, 'version:КЕННЕТ')).toBe('designed_voices/k2.wav')
    expect(clipOfKey(rows, 'take:0:КЕННЕТ')).toBe('designed_voices/takes/1.wav')
    expect([clipOfKey(rows, 'take:1:КЕННЕТ'), clipOfKey(rows, 'voice:НИКТО')]).toEqual([null, null])
    expect(clipOfKey(rows, 'saved:designed:x')).toBeUndefined() // not a voice of the book
  })
})

describe('what comes next', () => {
  const ready = bare({ name: 'R', has_voice: true, config: { type: 'custom', voice: 'Ryan' } })

  it('is describing while a speaker without a voice has no description', () => {
    const rows = rowsOf([bare({ name: 'A' }), bare({ name: 'B', description: described }), ready], [], never)
    expect(phaseOf(rows)).toBe('describe')
  })

  it('is creating while a speaker has no voice that works', () => {
    expect(phaseOf(rowsOf([bare({ description: described }), ready], [], never))).toBe('create')
    const broken = clone({ problems: ['the clip is missing'] })
    expect(phaseOf(rowsOf([broken], [], never))).toBe('create')
    expect(phaseOf(rowsOf([{ ...broken, description: null }], [], never))).toBe('describe')
  })

  it('is listening when all have one, whatever an alias lacks', () => {
    const alias = bare({ name: 'A', config: { alias_of: 'R' }, has_voice: true })
    expect(phaseOf(rowsOf([ready, alias, clone()], [], never))).toBe('listen')
    const circle = bare({ name: 'C', config: { alias_of: 'D' } })
    expect(phaseOf(rowsOf([ready, circle, bare({ name: 'D', config: { alias_of: 'C' } })], [], never))).toBe('listen')
  })

  it('does not create over a recording of the user that cannot be used', () => {
    const recording = clone({ problems: ['too long'] }, { ref_designer: undefined, ref_audio: 'clone_voices/me.wav' })
    const designed = clone({ name: 'B', problems: ['too long'] })
    const rows = rowsOf([recording, designed, bare({ name: 'C' })], [], never)
    expect(creatable(rows).map(r => r.label).sort()).toEqual(['B', 'C'])
  })
})

describe('who may be the same person', () => {
  it('asks each pair once, at the speaker with fewer lines', () => {
    const rows = rowsOf([
      bare({ name: 'АНГАВ', lines: 9, similar: ['АНДАН'] }),
      bare({ name: 'АНДАН', lines: 2, similar: ['АНГАВ', 'ЦИВ'] }),
      bare({ name: 'ЦИВ', lines: 2, similar: ['АНДАН', 'НИКТО'] }),
    ], [], never)
    expect(samePerson(rows)).toEqual([{ label: 'АНДАН', other: 'АНГАВ' }, { label: 'ЦИВ', other: 'АНДАН' }])
  })

  it('does not ask about an alias', () => {
    const rows = rowsOf([bare({ name: 'A', similar: ['B'] }), bare({ name: 'B', config: { alias_of: 'A' }, similar: ['A'] })], [], never)
    expect(samePerson(rows)).toEqual([])
  })
})

describe('the first sample of a narrator', () => {
  const lines = (...texts: string[]) => texts.map((text, i) => line({ uid: `${i}`, text }))

  it('is the start of the script up to the end of a sentence after 200 characters', () => {
    const first = 'Один. '.repeat(30).trim() // 179 characters
    const second = 'А это предложение уже заканчивается за двухсотым знаком.'
    const sample = openingSample(lines(first, second, 'Дальше.'))
    expect(sample).toBe(`${first} ${second}`)
    expect(sample.length).toBeGreaterThan(200)
  })

  it('is the whole of a short script, and is cut at 300 characters without a sentence end', () => {
    expect(openingSample(lines('Раз.', '', 'Два.'))).toBe('Раз. Два.')
    const words = 'слово '.repeat(80)
    const cut = openingSample(lines(words))
    expect(cut.length).toBeLessThanOrEqual(300)
    expect(cut.endsWith('слово')).toBe(true)
  })
})

describe('aliases', () => {
  it('says whose alias goes through a speaker', () => {
    const rows = [
      bare({ name: 'A', config: { alias_of: 'B' } }), bare({ name: 'B', config: { alias_of: 'C' } }), bare({ name: 'C' }),
      bare({ name: 'X', config: { alias_of: 'Y' } }), bare({ name: 'Y', config: { alias_of: 'X' } }),
    ]
    expect([leadsTo(rows, 'A', 'B'), leadsTo(rows, 'A', 'C'), leadsTo(rows, 'B', 'A'), leadsTo(rows, 'C', 'A')]).toEqual(
      [true, true, false, false])
    expect([leadsTo(rows, 'X', 'A'), leadsTo(rows, 'X', 'Y')]).toEqual([false, true])
  })
})
