<!-- The Script screen with the finished script: its lines, speakers and checks. -->
<script lang="ts">
  import { onDestroy, onMount, tick, untrack } from 'svelte'
  import type { Line } from '../../lib/api/types'
  import { reviewSeconds } from '../../lib/logic/estimates'
  import { displayName } from '../../lib/logic/names'
  import { count, roughly } from '../../lib/logic/numbers'
  import { againQuestion, reviewQuestion } from '../../lib/logic/scriptQuestions'
  import { planNote, progressNote, waits } from '../../lib/logic/work'
  import { checks } from '../../lib/state/checks.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { live } from '../../lib/state/live.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { reader } from '../../lib/state/reader.svelte'
  import { scriptChecks } from '../../lib/state/scriptChecks.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Notice from '../../lib/ui/Notice.svelte'
  import Stages, { type Stage } from '../../lib/ui/Stages.svelte'
  import VirtualList from '../../lib/ui/VirtualList.svelte'
  import Rename from './Rename.svelte'
  import ScriptLine from './ScriptLine.svelte'
  import Speakers from './Speakers.svelte'

  let picked = $state<string | null>(null)
  let renaming = $state(false)
  let view = $state<VirtualList<Line>>()

  const single = $derived(project.status?.narration?.mode === 'single')
  const done = $derived(project.status?.stages?.review === 'done')
  const checking = $derived(jobs.active.find(job => job.kind === 'review'))
  const controls = $derived(!checking && !jobs.active.some(job => job.kind === 'script'))
  const other = $derived(jobs.shown)
  const wait = $derived(other ? waits(other) : undefined)
  const shown = $derived(picked ? lines.all.filter(line => line.speaker === picked) : lines.all)
  const recorded = $derived(lines.all.filter(line => line.status === 'done').length)
  const parts = $derived(live.reply?.parts)
  // A new script that was stopped half way goes on from there.
  const stopped = $derived(parts?.done && parts.total ? `${Math.floor((100 * parts.done) / parts.total)}% of the book` : '')
  const madeFor = $derived(project.status?.stages?.script_language)
  const language = $derived(settings.config?.language)
  const note = (action: 'script' | 'review') => planNote(models.reply?.plans[action] ?? null, models.reply?.models ?? [])

  const stages = $derived.by((): Stage[] => {
    const speakers = lines.labels.length
    const split: Stage = {
      title: 'Split into lines',
      note: single ? count(lines.all.length, 'line') : `${count(lines.all.length, 'line')}, ${count(speakers, 'speaker')}`,
      state: 'done',
    }
    const compare: Stage = { title: 'Compare with the book', note: '', state: 'waiting' }
    const differences = scriptChecks.text?.discrepancies ?? []
    const open = differences.filter(d => !d.approved && !d.other_book).length
    if (project.status && !project.book) Object.assign(compare, { note: "The book's file is gone", state: 'now' })
    else if (differences.some(d => d.other_book))
      Object.assign(compare, { note: 'The script is of another book', state: 'now' })
    else if (scriptChecks.text)
      Object.assign(compare, open ? { note: count(open, 'difference'), state: 'now' } : { note: 'Every word is there', state: 'done' })
    if (single) return [split, compare]
    const review = project.status?.stages?.review
    const check: Stage = checking
      ? { title: 'Check the speakers', note: progressNote(checking), state: 'now' }
      : {
          title: 'Check the speakers',
          note: review === 'done' ? 'Done' : review === 'partial' ? 'Done in part' : `Optional, ${roughly(reviewSeconds(lines.all.length))}`,
          state: review === 'done' ? 'done' : 'waiting',
        }
    const list = [split, compare, check]
    const characters = live.reply?.guide.characters.length
    if (characters) list.unshift({ title: 'Learn who is who', note: count(characters, 'character'), state: 'done' })
    return list
  })

  async function again() {
    const tell = reader.mode === 'single' ? 'Needs no model' : note('script')
    if (!(await questions.ask(againQuestion({ lines: lines.all.length, recorded, note: tell })))) return
    await jobs.start('/api/generate_script', { source_id: project.book?.source_id, ...reader.request })
  }

  async function check() {
    const answers = await questions.ask(
      reviewQuestion({
        lines: lines.all.length,
        edited: !!project.status?.stages?.edited,
        recorded,
        note: note('review'),
        seconds: reviewSeconds(lines.all.length),
      }),
    )
    if (!answers) return
    if (answers.around) await jobs.start('/api/review_script_contextual', { window_size: Number(answers.window) })
    else await jobs.start('/api/review_script')
  }

  function pick(label: string | null) {
    picked = label
    renaming = false
  }

  async function goTo(id: string) {
    const found = scriptChecks.list.find(c => c.id === id)
    if (!found) return
    if (picked && lines.get(found.uid)?.speaker !== picked) pick(null)
    await tick()
    await view?.show(found.uid, 'center', true)
  }

  const marked = $derived(checks.at ? scriptChecks.list.find(c => c.id === checks.at)?.uid : undefined)

  $effect(() => {
    const ids = controls ? scriptChecks.list.map(c => c.id) : []
    untrack(() => checks.set(ids, id => void goTo(id)))
  })
  onMount(() => void scriptChecks.refresh().catch(() => {})) // the poll asks again
  onDestroy(() => checks.clear())
</script>

<div class="made">
  <header class="head">
    <h1>Script</h1>
    {#if done && !single && !checking}
      <Button disabled={!!other} title={wait} onclick={check}>Check the speakers again</Button>
    {/if}
    {#if controls}
      <Button icon="redo" disabled={!!other || !project.book} title={wait ?? (stopped || undefined)} onclick={again}>
        {stopped ? 'Go on with the new script' : 'Make the script again'}
      </Button>
    {/if}
  </header>
  {#if madeFor && language && madeFor !== language}
    <Notice
      text="The script was made for {madeFor}, and the language of the book is {language} now."
      buttons={[{ text: 'Make the script again', press: () => void again(), disabled: !!other, title: wait }]}
    />
  {/if}
  <Card class="stages-card" aria-label="Making the script">
    <Stages {stages}>
      {#if !single && !done && !checking}
        <span class="sub">{note('review')}</span>
        <Button disabled={!!other} title={wait} onclick={check}>Check the speakers</Button>
      {/if}
    </Stages>
  </Card>
  <div class="panes">
    <Card class="pane">
      {#if picked}
        <div class="speaker">
          <div>
            <h2>{displayName(picked)}</h2>
            <span class="sub">{count(shown.length, 'line')}</span>
            {#if !renaming && controls}<Button icon="pencil" onclick={() => (renaming = true)}>Rename</Button>{/if}
          </div>
          {#if renaming && controls}
            <Rename
              label={picked}
              onrenamed={to => pick(to)}
              oncancel={() => (renaming = false)}
            />
          {/if}
        </div>
      {/if}
      <VirtualList bind:this={view} items={shown} key={line => line.uid} estimate={80} label="The lines">
        {#snippet row(line: Line)}
          <ScriptLine {line} {controls} marked={line.uid === marked} />
        {/snippet}
      </VirtualList>
    </Card>
    <Speakers {picked} onpick={pick} />
  </div>
</div>

<style>
  .made {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px 32px 0;
  }
  .made > :global(.notice) {
    margin: 0;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  h1 {
    flex: 1;
    margin: 0;
  }
  .made :global(.stages-card) {
    display: flex;
    min-height: 44px;
    padding: 12px 16px;
  }
  .panes {
    flex: 1;
    min-height: 0;
    display: flex;
    gap: 24px;
  }
  .panes :global(.pane) {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    border-bottom: 0;
    border-radius: 10px 10px 0 0;
  }
  .speaker {
    flex: none;
    padding: 10px 24px;
    border-bottom: 1px solid var(--line);
  }
  .speaker > div {
    display: flex;
    align-items: center;
    gap: 12px;
    min-height: 44px;
  }
  .speaker .sub {
    flex: 1;
  }
</style>
