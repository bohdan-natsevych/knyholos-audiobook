<!-- How the last work ended, until it is closed. -->
<script lang="ts">
  import { FILE_OF } from '../logic/finals'
  import { countsOf, endOfRecording } from '../logic/recording'
  import { endedText, withoutModel } from '../logic/work'
  import { facts } from '../state/facts.svelte'
  import { files } from '../state/files.svelte'
  import { jobs } from '../state/jobs.svelte'
  import { lines as list } from '../state/lines.svelte'
  import { log } from '../state/log.svelte'
  import { OPEN_MODELS } from '../state/notices.svelte'
  import Button from '../ui/Button.svelte'
  import Icon from '../ui/Icon.svelte'

  const job = $derived.by(() => {
    const ended = jobs.ended
    if (ended?.kind !== 'render' && ended?.kind !== 'line') return ended
    const end = endOfRecording(ended, list.all)
    return end?.kind === 'line' && end.state === 'succeeded' ? null : end
  })
  const text = $derived.by(() => {
    if (!job) return ''
    const { lines, speakers, percent, voiced } = facts()
    const { toCheck, waiting: toRecord, notChecked } = countsOf(list.all)
    const kind = FILE_OF[job.kind]
    const made = kind ? files.madeSince(kind, job.started_at) : null
    const now = { lines, speakers, percent, voiced, toCheck, toRecord, notChecked }
    return endedText(job, { ...now, file: made?.entry.file_name ?? null, preview: made?.role === 'preview' })
  })
</script>

{#if jobs.told}
  <section role="status">
    <strong>{jobs.told}</strong>
    <button type="button" aria-label="Hide this message" onclick={() => jobs.dismiss()}><Icon name="close" /></button>
  </section>
{:else if job}
  <section role="status" class={{ bad: job.state === 'failed' }}>
    <strong>{text}</strong>
    {#if job.state === 'failed'}<Button onclick={() => (log.open = true)}>Show log</Button>{/if}
    {#if withoutModel(job)}
      <Button onclick={OPEN_MODELS.press}>{OPEN_MODELS.text}</Button>
      {#if jobs.again}<Button onclick={jobs.again}>Try again</Button>{/if}
    {/if}
    <button type="button" aria-label="Hide this message" onclick={() => jobs.dismiss()}><Icon name="close" /></button>
  </section>
{/if}

<style>
  section {
    flex: none;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 20px 8px 32px;
    background: var(--ok-bg);
    color: #084c3e;
    font-size: 14px;
  }
  .bad {
    background: #fbe3e1;
    color: #8a1c12;
  }
  strong {
    flex: 1;
    font-weight: 600;
  }
  button {
    width: 40px;
    height: 40px;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: inherit;
  }
</style>
