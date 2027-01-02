import { describe, expect, it } from 'vitest'
import type { Capabilities } from '../api/types'
import { config } from '../../test/samples'
import { optionsOf, partOf, problemText, questionOf, readAs, savedOf, settingOf, shownOf } from './values'

const setting = (key: string) => settingOf(key)!.setting
const offers: Capabilities = {
  languages: ['English', 'Russian'], clone_engines: ['drama3', 'qwen', 'new'], voice_types: [], tts_modes: [], preset_voices: [], limits: {},
}
const texts = (key: string, saved: unknown, canOpen = true) =>
  optionsOf(setting(key).control, saved, offers, canOpen).map(option => option.text)

describe('the values of the settings', () => {
  it('finds a value and makes the body that saves it', () => {
    expect(savedOf(config(), 'language')).toBe('Russian')
    expect(savedOf(config(), 'llm.model_name')).toBe('qwen4-35b-a3b')
    expect(savedOf(config(), 'files.audiobook_folder')).toBeUndefined()
    expect(partOf('language', 'English')).toEqual({ language: 'English' })
    expect(partOf('tts.batch_seed', null)).toEqual({ tts: { batch_seed: null } })
  })

  it.each([
    ['tts.max_chunk_chars', '400', 500, { value: 400 }],
    ['tts.max_chunk_chars', '', 500, { reason: 'Give a number.' }],
    ['tts.batch_seed', '', 7, { value: null }],
    ['generation.temperature', '0.7', 0.6, { value: 0.7 }],
    ['generation.banned_tokens', ' <think>, , <reasoning>', [], { value: ['<think>', '<reasoning>'] }],
    ['tts.check_clips', 'false', true, { value: false }],
    ['generation.persona_from_all_lines', 'false', true, { value: false }],
    ['llm.base_url', ' http://x/v1 ', '', { value: 'http://x/v1' }],
    ['llm.api_key', ' k', '', { value: ' k' }],
    ['prompts.system_prompt', '', 'x', { value: '' }],
  ])('reads %s from "%s"', (key, typed, saved, read) =>
    expect(readAs(setting(key), typed, saved, optionsOf(setting(key).control, saved, offers, true))).toEqual(read))

  it('shows a list with commas and nothing for none', () =>
    expect([shownOf(['a', 'b']), shownOf([]), shownOf(null), shownOf(0), shownOf(false)]).toEqual(['a, b', '', '', '0', 'false']))

  it('offers what the app offers, and what is saved', () => {
    expect(texts('language', 'Russian')).toEqual(['English', 'Russian'])
    expect(texts('tts.clone_engine', 'drama3')).toEqual(['Drama 3', 'Qwen3-TTS, inside Knyholos', 'new'])
    expect(texts('tts.device', 'auto')).toEqual(['Automatic, the first NVIDIA card', 'NVIDIA card 0', 'NVIDIA card 1'])
    expect(texts('tts.device', 'cuda:3').at(-1)).toBe('NVIDIA card 3')
    expect(texts('models.voice', 'self', false)).toEqual(['This PC, I open it myself'])
    expect(texts('models.voice', 'self')).toEqual(['This PC, Knyholos opens it', 'This PC, I open it myself'])
  })

  it.each([
    ['tts.clone_engine', 'qwen', 'Change the speech engine to Qwen3-TTS?'],
    ['language', 'English', 'Change the language to English?'],
    ['tts.batch_seed', '', 'Change Seed to Random?'],
    ['tts.batch_seed', '7', 'Change Seed to 7?'],
    ['tts.check_clips', 'false', 'Change Listen to every recording to Off?'],
    ['llm.api_key', 'secret', 'Change Key?'],
  ])('asks about %s', (key, typed, title) =>
    expect(questionOf(setting(key), typed, optionsOf(setting(key).control, '', offers, true))).toBe(title))

  it.each([
    ['tts.check_retry_passes: Input should be less than or equal to 3 (value: 99)', '“Times to record a failed line again” is 99'],
    ['llm.base_url: Input should be a valid string', '“Address”: Input should be a valid string'],
    ['tts.nothing: unknown setting', 'tts.nothing: unknown setting'],
  ])('names the setting of "%s"', (problem, text) => expect(problemText(problem)).toBe(text))
})
