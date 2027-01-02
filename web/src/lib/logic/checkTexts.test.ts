import { describe, expect, it } from 'vitest'
import type { LineCheck } from '../api/types'
import { reasonText, sentence } from './checkTexts'

const failed = (reason: string): LineCheck => ({ state: 'failed', take: 't', reason, heard: '', accepted: null })

describe('what a check found', () => {
  it.each([
    ['ends early', 'The end was not heard.'],
    ['misses words', 'Words were left out.'],
    ['repeats words', 'Words were repeated.'],
    ['extra words', 'More was heard than the line says.'],
    ['too long', 'The recording is too long for its text.'],
    ['identifier', 'A code or a number was heard in another form.'],
    ['latin word', 'A word in Latin letters was heard in another form.'],
    ['protected word', 'A number or a “not” was heard differently.'],
    ['something new', 'The check is not sure: something new.'],
  ])('%s', (reason, text) => expect(reasonText(failed(reason))).toBe(text))

  it('makes a sentence of a reason of the server', () => {
    expect(sentence('its check did not end')).toBe('Its check did not end.')
    expect(sentence('No model.')).toBe('No model.')
  })
})
