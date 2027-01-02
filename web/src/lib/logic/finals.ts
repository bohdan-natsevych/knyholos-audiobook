// The finished files: what they need, how they are asked for and how the list writes them.
import type { Details, ExportKind, Kind, Screen } from '../api/types'
import { count, num } from './numbers'
import type { Counts } from './recording'

export type FileKind = ExportKind

export const FILE_OF: Partial<Record<Kind, FileKind>> = { merge: 'mp3', m4b_export: 'm4b', audacity_export: 'audacity' }

export const MAKE: Record<FileKind, string> = {
  m4b: 'Make the audiobook',
  mp3: 'Make the MP3',
  audacity: 'Make the Audacity tracks',
}

// The work that a file of each kind waits for (jobs.py).
const ALL_WAIT: Kind[] = ['script', 'review', 'persona', 'voices', 'render', 'line']
export const WAITS_FOR: Record<FileKind, Kind[]> = {
  mp3: [...ALL_WAIT, 'check_clips', 'merge'],
  m4b: [...ALL_WAIT, 'm4b_export'],
  audacity: [...ALL_WAIT, 'audacity_export'],
}

export interface Condition {
  ok: boolean
  text: string
  screen: Screen | null // where it can be met
  section?: string // which of its lines to show there
}

const met = (text: string): Condition => ({ ok: true, text, screen: null })
const not = (text: string, screen: Screen, section?: string): Condition => ({ ok: false, text, screen, section })

export function conditionsOf(
  c: Counts,
  f: { differences: number; lost: number; voiced: number; speakers: number; checksOn: boolean },
): Condition[] {
  const text = [
    ...(f.differences ? [not(count(f.differences, 'difference from the book', 'differences from the book'), 'script')] : []),
    ...(f.lost ? [not(`${count(f.lost, 'line has', 'lines have')} no speaker`, 'script')] : []),
  ]
  const voices =
    f.voiced === f.speakers
      ? met('Every speaker has a voice')
      : not(`${num(f.voiced)} of ${count(f.speakers, 'speaker')} ${f.voiced === 1 ? 'has' : 'have'} a voice`, 'voices')
  const recorded = !c.total
    ? not('No line is recorded yet', 'recording')
    : c.waiting
      ? not(`${count(c.waiting, 'line is', 'lines are')} not recorded yet`, 'recording', 'waiting')
      : met(c.total === 1 ? 'The line is recorded' : `All ${num(c.total)} lines are recorded`)
  const checks = [
    ...(c.toCheck ? [not(`${count(c.toCheck, 'recording')} to check`, 'recording', 'check')] : []),
    ...(c.checking ? [not(`${count(c.checking, 'recording is', 'recordings are')} being checked`, 'recording')] : []),
    ...(c.notChecked ? [not(`${count(c.notChecked, 'recording is', 'recordings are')} not checked`, 'recording')] : []),
  ]
  return [
    ...(text.length ? text : [met('Every word of the book is in the script')]),
    voices,
    recorded,
    ...(!f.checksOn ? [met('The checks are switched off')] : checks.length ? checks : [met('Every recording passed the check')]),
  ]
}

// A preview is made without the lines whose recording is to check.
export const previewLines = (c: Counts): number => c.recorded - c.toCheck

// What is said at the button of the preview. `hindrance`: why none can be made now.
export function previewHintOf(c: Counts, hindrance: string | undefined): string {
  if (!c.recorded) return 'A preview needs at least one recorded line.'
  if (!previewLines(c)) return 'A preview needs at least one recorded line that is not to check.'
  const held = c.toCheck ? `${num(previewLines(c))} of the ${count(c.recorded, 'line')}` : `the ${count(c.recorded, 'line')}`
  return hindrance ?? `A preview holds ${held} recorded so far. Needs no model.`
}

const PATHS: Record<FileKind, string> = { mp3: '/api/merge', m4b: '/api/merge_m4b', audacity: '/api/export_audacity' }

export function requestOf(kind: FileKind, preview: boolean, details: Details): { path: string; body: object } {
  const body = { allow_partial: preview }
  if (kind !== 'm4b') return { path: PATHS[kind], body }
  const { chapter_per_line, ...named } = details
  return { path: PATHS[kind], body: { ...body, ...named, per_chunk_chapters: chapter_per_line } }
}

export function fileTime(seconds: number): string {
  const minutes = Math.floor(seconds / 60)
  if (!minutes) return 'less than a minute'
  return minutes < 60 ? count(minutes, 'minute') : `${num(Math.floor(minutes / 60))} h ${minutes % 60} min`
}

export const fileSize = (bytes: number): string =>
  bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${num(Math.round(bytes / 1024 / 1024))} MB`
