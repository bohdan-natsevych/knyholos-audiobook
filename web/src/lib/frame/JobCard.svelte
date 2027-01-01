<!-- The work that runs: what it closes and opens, and what it does. -->
<script lang="ts">
  import { SCREEN_NAMES } from '../logic/steps'
  import { cardSteps, screenOf } from '../logic/work'
  import { jobs } from '../state/jobs.svelte'
  import { models } from '../state/models.svelte'
  import { route } from '../state/route.svelte'
  import Button from '../ui/Button.svelte'
  import Stages from '../ui/Stages.svelte'

  const job = $derived(jobs.shown)
  const screen = $derived(job && screenOf(job.kind))
  const switching = $derived(job?.models?.state === 'closing' || job?.models?.state === 'opening')
  // While lines are recorded, the Recording screen shows the progress itself.
  const own = $derived(job?.kind === 'render' && job.state === 'running' && !switching && route.screen === 'recording')
  const stages = $derived(
    job ? cardSteps(job, models.reply?.models ?? []).map(step => ({ title: step.label, note: step.note, state: step.state })) : [],
  )
</script>

{#if job && screen && !own}
  <section aria-label="Running work">
    <div class="row">
      <h2>{job.title}</h2>
      <Stages {stages} small>
        {#if route.screen !== screen}<Button onclick={() => route.go(screen)}>Go to {SCREEN_NAMES[screen]}</Button>{/if}
        {#if jobs.stopping.has(job.id)}<Button disabled>Stopping</Button>
        {:else}<Button onclick={() => jobs.stop(job)}>{job.kind === 'render' ? 'Pause' : 'Stop'}</Button>{/if}
      </Stages>
    </div>
    {#if switching && job.models?.why}<p><strong>Why:</strong> {job.models.why}</p>{/if}
  </section>
{/if}

<style>
  section {
    flex: none;
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 12px 32px;
    border-bottom: 1px solid var(--line);
    background: #fff;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 18px;
  }
  h2 {
    width: 172px;
    flex: none;
    margin: 0;
    font-size: 16px;
    font-weight: 600;
  }
  p {
    margin: 0;
    font-size: 14px;
    color: var(--sub);
  }
  strong {
    font-weight: 600;
    color: var(--ink);
  }
</style>
