// What App needs in a test: a reply for every request that it makes, and stores that are new.
import { connection } from '../lib/state/connection.svelte'
import { reset as checkReviews } from '../lib/state/checkReviews.svelte'
import { reset as checks } from '../lib/state/checks.svelte'
import { reset as designer } from '../lib/state/designer.svelte'
import { reset as details } from '../lib/state/details.svelte'
import { reset as files } from '../lib/state/files.svelte'
import { reset as footerButton } from '../lib/state/footerButton.svelte'
import { reset as heard } from '../lib/state/heard.svelte'
import { reset as jobs } from '../lib/state/jobs.svelte'
import { reset as library } from '../lib/state/library.svelte'
import { reset as lines } from '../lib/state/lines.svelte'
import { reset as live } from '../lib/state/live.svelte'
import { reset as log } from '../lib/state/log.svelte'
import { reset as models } from '../lib/state/models.svelte'
import { reset as notices } from '../lib/state/notices.svelte'
import { reset as player } from '../lib/state/player.svelte'
import { reset as playLines } from '../lib/state/playLines.svelte'
import { reset as project } from '../lib/state/project.svelte'
import { reset as questions } from '../lib/state/questions.svelte'
import { reset as reader } from '../lib/state/reader.svelte'
import { reset as revisions } from '../lib/state/revisions.svelte'
import { reset as route } from '../lib/state/route.svelte'
import { reset as scriptChecks } from '../lib/state/scriptChecks.svelte'
import { reset as settings } from '../lib/state/settings.svelte'
import { reset as voiceDraft } from '../lib/state/voiceDraft.svelte'
import { reset as voices } from '../lib/state/voices.svelte'
import { reset as voicesView } from '../lib/state/voicesView.svelte'
import { Answer } from './fakeApi'
import { media } from './setup'
import { book, config, jobs as jobsReply, line, live as liveReply, models as modelsReply, status, voice } from './samples'

export function resetAll(): void {
  location.hash = ''
  localStorage.clear()
  connection.lost = false
  media.sound = null
  for (const reset of [
    checkReviews, checks, details, files, footerButton, heard, jobs, library, lines, live, log, models, notices, player, playLines, project, questions, reader, revisions, route, scriptChecks,
    settings, voiceDraft, voices, voicesView, designer,
  ])
    reset()
}

// A project with a script and no voices; `change` replaces replies.
export const everything = (change: Record<string, unknown> = {}): Record<string, unknown> => ({
  'GET /api/jobs': jobsReply(),
  'GET /api/models': modelsReply(),
  'GET /api/activity': { last: 0, entries: [] },
  'GET /api/project/status': status(),
  'GET /api/book': book(),
  'GET /api/config': config(),
  'GET /api/capabilities': { languages: ['English', 'Russian'], clone_engines: [], voice_types: [], tts_modes: [], preset_voices: [], limits: {} },
  'GET /api/chunks': new Answer([line({ uid: 'a' }), line({ uid: 'b', speaker: 'КЕННЕТ' })], { 'X-Chunks-Version': 'v1' }),
  'GET /api/voices': new Answer([voice(), voice({ name: 'КЕННЕТ' })], { 'X-Voices-Revision': 'r1' }),
  'GET /api/exports': { final: {}, preview: {}, folder: null, can_open_folder: false },
  'GET /api/project/details': { title: '', author: '', narrator: '', year: '', description: '', chapter_per_line: false },
  'GET /api/script/live': liveReply(),
  'GET /api/projects': [],
  'GET /api/voice_design/list': [],
  'GET /api/clone_voices/list': [],
  'GET /api/text_check': { source_id: 'abc', checked_at: '', discrepancies: [], unresolved: 0, fallback_lines: 0, fallback_rows: [] },
  'GET /api/speaker_checks': { available: true, flags: [] },
  'GET /api/script/review_changes': { speakers: {} },
  ...change,
})
