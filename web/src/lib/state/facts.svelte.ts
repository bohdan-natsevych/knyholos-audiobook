// What the sidebar and the footer stand on, from the stores.
import type { Facts } from '../logic/steps'
import { trackOf } from '../logic/voiceRows'
import { checks } from './checks.svelte'
import { files } from './files.svelte'
import { heard } from './heard.svelte'
import { jobs } from './jobs.svelte'
import { lines } from './lines.svelte'
import { live } from './live.svelte'
import { project } from './project.svelte'
import { scriptChecks } from './scriptChecks.svelte'
import { voices } from './voices.svelte'

export function facts(): Facts {
  const status = project.status
  const otherBook = !!status?.stages?.other_book
  // A job with another scope asks only for lost speakers: the lines stay meanwhile.
  const scripted = !!status?.lines && !otherBook && !jobs.active.some(job => job.kind === 'script' && job.scope === 'project')
  const parts = live.reply?.parts
  const spoken = lines.all.filter(line => line.has_word)
  const recorded = spoken.filter(line => line.status === 'done').length
  const owners = voices.list.filter(row => row.source !== 'same')
  return {
    book: project.book?.name ?? null,
    scripted,
    single: status?.narration?.mode === 'single',
    lines: otherBook ? 0 : lines.all.length || (status?.lines ?? 0),
    speakers: lines.labels.length,
    percent: parts?.total ? Math.floor((100 * parts.done) / parts.total) : 0,
    started: !!parts?.done || !!live.reply?.guide.done,
    job: jobs.shown,
    aliases: voices.list.length - owners.length,
    described: owners.filter(row => row.description).length,
    voiced: lines.labels.filter(label => voices.works(label)).length,
    recorded,
    toRecord: spoken.length - recorded,
    preview: Object.keys(files.reply?.preview ?? {}).length > 0,
    final: Object.keys(files.reply?.final ?? {}).length > 0,
    toCheck: scriptChecks.text && !jobs.active.some(job => job.kind === 'review') ? checks.items.length : null,
    unheard: owners.filter(row => trackOf(row) && !heard.has(row.clip!)).length,
  }
}
