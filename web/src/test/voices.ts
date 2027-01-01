// Voices and their lines for the tests of the screens of the voices.
import { render, screen } from '@testing-library/svelte'
import { expect } from 'vitest'
import App from '../App.svelte'
import type { Line, VoiceRow } from '../lib/api/types'
import { lines as stored } from '../lib/state/lines.svelte'
import { route } from '../lib/state/route.svelte'
import { everything } from './app'
import { Answer, fakeApi } from './fakeApi'
import { line, status, voice } from './samples'

export const TEXT = 'Одно длинное предложение здесь. Второе длинное предложение.'
export const described = { description: 'Low and calm.', ref_text: TEXT }

// A speaker with a clone voice that was made from its description.
export const made = (name: string, lines: number, change: Partial<VoiceRow> = {}): VoiceRow =>
  voice({
    name, lines, description: described, has_voice: true, seconds: 10, route: { engine: 'drama3' },
    config: { type: 'clone', ref_audio: `designed_voices/${name}.wav`, ref_text: TEXT, ref_designer: {} }, ...change,
  })
export const noVoice = (name: string, lines: number, change: Partial<VoiceRow> = {}): VoiceRow =>
  voice({ name, lines, description: described, config: {}, ...change })
export const bare = (name: string, lines: number, change: Partial<VoiceRow> = {}): VoiceRow =>
  noVoice(name, lines, { description: null, ...change })

export const linesOf = (voices: VoiceRow[]): Line[] =>
  voices.flatMap(v => Array.from({ length: v.lines }, (_, i) => line({ uid: `${v.name}${i}`, speaker: v.name })))

export const listed = (voices: VoiceRow[]) => new Answer(voices, { 'X-Voices-Revision': 'r1' })

// The page on `#/voices` of a project with these voices and their lines.
export async function show(voices: VoiceRow[], change: Record<string, unknown> = {}, lines = linesOf(voices)) {
  const api = fakeApi(
    everything({
      'GET /api/voices': listed(voices),
      'GET /api/chunks': new Answer(lines, { 'X-Chunks-Version': 'v1' }),
      'GET /api/project/status': status({ lines: lines.length }),
      ...change,
    }),
  )
  location.hash = '#/voices'
  route.read()
  render(App)
  await screen.findByRole('article', { name: new RegExp(`^${lines[0]!.speaker}$`, 'i') })
  await expect.poll(() => stored.all.length).toBe(lines.length)
  return api
}

export const posts = (api: ReturnType<typeof fakeApi>) =>
  api.calls.filter(c => c.method !== 'GET').map(c => [`${c.method} ${c.path}`, c.body])

export const article = (name: string) => screen.getByRole('article', { name })
