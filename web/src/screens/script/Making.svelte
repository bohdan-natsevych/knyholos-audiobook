<!-- The Script screen before the script is ready: the stages, the book and what is written so far. -->
<script lang="ts">
  import { scriptSeconds } from '../../lib/logic/estimates'
  import { roughly } from '../../lib/logic/numbers'
  import { planNote, waits } from '../../lib/logic/work'
  import { facts } from '../../lib/state/facts.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { live } from '../../lib/state/live.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { reader } from '../../lib/state/reader.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Stages, { type Stage } from '../../lib/ui/Stages.svelte'
  import BookText from './BookText.svelte'
  import LiveLines from './LiveLines.svelte'

  const job = $derived(jobs.active.find(j => j.kind === 'script') ?? null)
  const other = $derived(jobs.shown ?? jobs.active[0] ?? null)
  const single = $derived(reader.mode === 'single')
  const note = $derived(single ? 'Needs no model' : planNote(models.reply?.plans.script ?? null, models.reply?.models ?? []))

  const stages = $derived.by((): Stage[] => {
    const reply = live.reply
    const parts = reply?.parts
    const percent = parts?.total ? Math.floor((100 * parts.done) / parts.total) : 0
    const time = roughly(scriptSeconds(project.book?.characters ?? 0))
    const splitting = !!job && reply?.stage === 'lines'
    const split: Stage = {
      title: 'Split into lines',
      note: splitting || percent ? `${percent}% of the book` : single ? 'At once' : time.replace(/^./, c => c.toUpperCase()),
      state: splitting ? 'now' : 'waiting',
    }
    const compare: Stage = { title: 'Compare with the book', note: 'At the end', state: 'waiting' }
    if (single) return [split, compare]
    const list = [split, compare, { title: 'Check the speakers', note: `Optional, ${time}`, state: 'waiting' } as Stage]
    if (!(settings.config?.generation.character_guide_section_chars ?? 0)) return list
    const characters = reply?.guide.characters.length ?? 0
    const learnt = splitting || !!parts?.done
    const learning = !!job && !learnt
    return [
      {
        title: 'Learn who is who',
        note: learnt ? `${characters} characters` : learning && characters ? `${characters} so far` : 'About 2 minutes',
        state: learnt ? 'done' : learning ? 'now' : 'waiting',
      },
      ...list,
    ]
  })

  const make = () =>
    jobs.start('/api/generate_script', {
      source_id: project.book?.source_id,
      only_failed: false,
      single_speaker: single,
      speaker_name: reader.name,
      instruct: reader.how,
    })
</script>

<div class="making">
  <div>
    <h1>Script</h1>
    <p class="lead">The text model reads the book and writes down who says what.</p>
  </div>
  <Card class="stages-card" aria-label="Making the script">
    <Stages {stages}>
      {#if !job}
        <span class="sub">{note}</span>
        <Button kind="primary" disabled={!project.book || !!other} title={other ? waits(other) : undefined} onclick={make}>
          {facts().started && !single ? 'Go on with the script' : 'Make the script'}
        </Button>
      {/if}
    </Stages>
  </Card>
  <div class="panes">
    <BookText />
    <LiveLines />
  </div>
</div>

<style>
  .making {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px 32px 0;
  }
  .making :global(.stages-card) {
    display: flex;
    min-height: 44px;
    padding: 12px 16px;
  }
  .panes {
    flex: 1;
    min-height: 0;
    display: flex;
    gap: 20px;
  }
  .panes :global(.pane) {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    border-bottom: 0;
    border-radius: 10px 10px 0 0;
  }
  .panes :global(.pane.lines) {
    flex: 1.15;
  }
  .panes :global(header) {
    display: flex;
    align-items: baseline;
    gap: 16px;
    padding: 12px 20px;
    border-bottom: 1px solid var(--line);
  }
  .panes :global(h2) {
    flex: 1;
  }
</style>
