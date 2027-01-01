<!-- How far the recording is, and the button that starts or pauses it. -->
<script module lang="ts">
  import { Speed } from '../../lib/logic/recording'

  // The speed of the run that is under way. It is kept while another screen is open.
  let run: { job: string; speed: Speed } | null = null
</script>

<script lang="ts">
  import { count, num, roughly } from '../../lib/logic/numbers'
  import { charactersLeft, type Counts } from '../../lib/logic/recording'
  import { planNote, waits } from '../../lib/logic/work'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { project } from '../../lib/state/project.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'

  let { counts, blocked, onrecord }: { counts: Counts; blocked: boolean; onrecord(): void } = $props()

  const job = $derived(jobs.active.find(job => job.kind === 'render'))
  // Work that a recording waits for. Single lines record beside it.
  const other = $derived(job || jobs.shown?.kind === 'line' ? null : jobs.shown)
  const toRender = $derived(project.status?.stages?.to_render ?? [])
  const percent = $derived(counts.total ? Math.floor((100 * counts.recorded) / counts.total) : 0)

  const time = $derived.by(() => {
    if (!job) run = null
    else {
      if (run?.job !== job.id) run = { job: job.id, speed: new Speed() }
      run.speed.see(lines.all, Date.now())
    }
    // While it runs, the server does not name the lines that it is recording.
    const left = job ? lines.all.filter(line => line.has_word && line.status !== 'done').map(line => line.uid) : toRender
    const characters = charactersLeft(lines.all, left)
    if (!characters) return ''
    const about = roughly((run?.speed ?? new Speed()).secondsFor(characters))
    return `${about.charAt(0).toUpperCase()}${about.slice(1)} ${job ? 'left' : 'for the rest'}`
  })

  const legend = $derived(
    [
      [counts.passed, 'passed the check'],
      [counts.checking, 'being checked'],
      [counts.toCheck, 'to check'],
      [counts.notChecked, 'not checked'],
    ].filter(([number]) => number),
  )
  const label = $derived(
    !counts.recorded ? 'Start recording' : counts.recorded < counts.total ? 'Record the rest' : `Record ${count(toRender.length, 'line')} again`,
  )
</script>

<Card class="recording-progress" aria-label="Recording progress">
  <div class="how">
    <div class="row">
      <strong>{num(counts.recorded)} of {count(counts.total, 'line')} recorded</strong>
      <span class="time">{time}</span>
    </div>
    <span class="bar" role="progressbar" aria-label="Lines recorded" aria-valuemin="0" aria-valuemax="100" aria-valuenow={percent}>
      <span style:width="{percent}%"></span>
    </span>
    {#if legend.length}
      <div class="legend">
        {#each legend as [number, text] (text)}<span>{num(Number(number))} {text}</span>{/each}
      </div>
    {/if}
  </div>
  {#if job}
    {#if jobs.stopping.has(job.id)}<Button kind="primary" disabled>Pausing</Button>
    {:else}<Button kind="primary" onclick={() => jobs.stop(job)}>Pause recording</Button>{/if}
  {:else if toRender.length}
    <span class="sub">{other ? waits(other) : planNote(models.planOf('record'), models.reply?.models ?? [])}</span>
    <Button kind="primary" disabled={!!other || blocked} title={other ? waits(other) : undefined} onclick={onrecord}>{label}</Button>
  {/if}
</Card>

<style>
  :global(.recording-progress) {
    display: flex;
    align-items: center;
    gap: 20px;
    padding: 14px 16px;
  }
  .how {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .row {
    display: flex;
    gap: 12px;
  }
  strong {
    font-weight: 600;
  }
  .time {
    margin-left: auto;
    color: var(--sub);
  }
  .bar {
    display: flex;
    height: 8px;
    overflow: hidden;
    border-radius: 4px;
    background: #e3e8ee;
  }
  .bar span {
    background: var(--blue);
  }
  .legend {
    display: flex;
    gap: 16px;
    font-size: 13px;
    color: var(--sub);
  }
</style>
