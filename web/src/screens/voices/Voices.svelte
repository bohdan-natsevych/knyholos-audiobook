<!-- The speakers of the book: describe them, make their voices, and hear them. -->
<script lang="ts">
  import { onDestroy, tick, untrack } from 'svelte'
  import { SvelteSet } from 'svelte/reactivity'
  import { num } from '../../lib/logic/numbers'
  import { describeAgainQuestion, makeAllQuestion } from '../../lib/logic/voiceQuestions'
  import { openingSample, own, phaseOf, trackOf, type Row } from '../../lib/logic/voiceRows'
  import { planNote, waits } from '../../lib/logic/work'
  import { checks } from '../../lib/state/checks.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import { voiceDraft } from '../../lib/state/voiceDraft.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import { voicesView } from '../../lib/state/voicesView.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import MenuButton from '../../lib/ui/MenuButton.svelte'
    import ChooseAgain from './ChooseAgain.svelte'
  import EditPanel from './edit/EditPanel.svelte'
  import OneByOne from './OneByOne.svelte'
  import VoiceRow from './VoiceRow.svelte'
  import VoiceStages from './VoiceStages.svelte'

  const LEADS = {
    describe: 'The text model first writes how each speaker should sound.',
    create: 'Read the descriptions and correct what is wrong.',
    listen: 'Press play on a voice and follow the words.',
  }

  let full = $state(false)
  let list = $state<HTMLElement>()
  const chosen = new SvelteSet<string>()

  const rows = $derived(voices.list)
  const single = $derived(project.status?.narration?.mode === 'single')
  const narrator = $derived(
    single ? (rows.find(row => row.label === project.status?.narration?.narrator) ?? rows[0]) : undefined,
  )
  // Nothing but what the user writes describes the narrator.
  const byHand = $derived(single && !String(settings.config?.generation.narrator_voice_description ?? '').trim())
  const writeIt = $derived(byHand && !!narrator && !narrator.description)

  const phase = $derived(phaseOf(rows))
  const owners = $derived(own(rows))
  const wait = $derived(jobs.shown ? waits(jobs.shown) : undefined)
  // The text model has nothing to do in a book of one narrator: its description is that of the settings or the user's.
  const note = (action: 'describe' | 'create') =>
    single && action === 'describe' ? 'Needs no model' : planNote(models.planOf(action), models.reply?.models ?? [])
  const lead = $derived(
    !single || phase !== 'describe' ? LEADS[phase] : writeIt ? 'Write how the narrator should sound.' : '',
  )

  // Those that a new version can be made of.
  const eligible = $derived(owners.filter(row => row.description))
  const choosing = $derived(voicesView.mode === 'choose')
  const ticked = $derived(eligible.filter(row => chosen.has(row.label)))
  const editing = $derived(rows.find(row => row.label === voicesView.edit))
  const hearable = $derived(owners.filter(row => trackOf(row)))
  const again = $derived([
    {
      title: 'Choose voices to make again',
      note: 'New versions of the voices you tick',
      press: () => {
        chosen.clear()
        void voicesView.close()
        voicesView.mode = 'choose'
      },
    },
    {
      title: eligible.length === 1 ? 'Make the voice again' : `Make all ${num(eligible.length)} voices again`,
      note: 'New versions of every voice',
      press: () => void makeAll(),
    },
    // Nothing writes the description of a narrator whose voice only the user describes.
    ...(byHand
      ? []
      : [{ title: 'Describe all voices again', note: 'The text model writes new descriptions', press: () => void describeAgain() }]),
  ])

  async function makeAll() {
    const labels = eligible.map(row => row.label)
    if (await questions.ask(makeAllQuestion(labels.length, note('create')))) await run(() => voices.create(labels))
  }

  async function describeAgain() {
    const descriptions = owners.filter(row => row.description).length
    if (await questions.ask(describeAgainQuestion(descriptions, note('describe')))) await run(() => voices.describe(true))
  }

  const makeChosen = () =>
    run(async () => {
      const labels = ticked.map(row => row.label)
      voicesView.mode = 'list'
      chosen.clear()
      await voices.create(labels)
    })

  // A work that starts from the texts: what was typed in the panel is saved before it.
  async function run(work: () => Promise<unknown>) {
    if (!(await voiceDraft.flush()) && voiceDraft.unsaved) return
    await work()
  }

  function open(row: Row, fix = false) {
    void voicesView.open(row, { opening: row.label === narrator?.label ? openingSample(lines.all) : '', fix })
  }

  const rowOf = (label: string | null) =>
    [...(list?.querySelectorAll<HTMLElement>('[data-label]') ?? [])].find(e => e.dataset.label === label)

  // The button that opened the panel has the focus again.
  async function closePanel() {
    const label = voicesView.edit
    await voicesView.close()
    if (voicesView.edit) return // what was typed is not saved
    await tick()
    rowOf(label)?.querySelector<HTMLElement>('.edit')?.focus({ preventScroll: true })
  }

  function toggle(row: Row) {
    if (voicesView.edit === row.label && !voicesView.fix) void voicesView.close()
    else open(row)
  }

  // What the footer lists to check: samples that were heard differently and speakers who may be the same person.
  const toCheck = $derived(
    voicesView.mode === 'list'
      ? rows.filter(row => row.state === 'check' || voices.pairs.has(row.label)).map(row => row.label)
      : [],
  )
  async function goTo(label: string) {
    await tick()
    const smooth = !matchMedia('(prefers-reduced-motion: reduce)').matches
    rowOf(label)?.scrollIntoView?.({ block: 'center', behavior: smooth ? 'smooth' : 'auto' })
  }
  $effect(() => {
    const ids = toCheck
    untrack(() => checks.set(ids, label => void goTo(label)))
  })
  onDestroy(() => {
    checks.clear()
    if (voicesView.mode === 'choose') voicesView.mode = 'list'
    void voicesView.close()
  })
</script>

{#if voicesView.mode === 'one' && hearable.length}
  <OneByOne
    rows={hearable}
    onedit={row => {
      voicesView.mode = 'list'
      open(row)
    }}
  />
{:else}
<div class="voices">
  <div class="main">
    <header>
      <div>
        <h1>Voices</h1>
        <p class="lead">{choosing ? 'Tick the voices that should get a new version.' : lead}</p>
      </div>
      {#if !choosing && rows.some(row => row.voice.has_voice)}
        <MenuButton label="Make again" icon="redo" items={again} disabled={!!jobs.shown} title={wait} />
      {/if}
    </header>

    {#if choosing}
      <ChooseAgain
        chosen={ticked.length}
        note={note('create')}
        {wait}
        onall={() => eligible.forEach(row => chosen.add(row.label))}
        onnone={() => chosen.clear()}
        oncancel={() => (voicesView.mode = 'list')}
        onmake={() => void makeChosen()}
      />
    {:else if rows.length}
      <VoiceStages
        {writeIt}
        {note}
        onwrite={() => open(narrator!)}
        onlisten={() => {
          void voicesView.close()
          voicesView.mode = 'one'
        }}
        onwork={run}
      />
    {/if}

    <div class="heads">
      <span class={['speaker', { choosing }]}>Speaker</span>
      {#if !editing}
        <span class="sound">
          How the voice should sound
          <Button kind="link" class="full" onclick={() => (full = !full)}>{full ? 'Shorten' : 'Show full text'}</Button>
        </span>
      {/if}
      <span class="says">What the sample says</span>
      <span class="edit-space"></span>
    </div>
    <div class="list" bind:this={list}>
      {#each rows as row (row.label)}
        <VoiceRow
          {row}
          wide={!editing}
          {full}
          editing={voicesView.edit === row.label}
          chosen={chosen.has(row.label)}
          onedit={() => toggle(row)}
          onchoose={choosing && eligible.includes(row)
            ? on => void (on ? chosen.add(row.label) : chosen.delete(row.label))
            : undefined}
        />
      {/each}
    </div>
  </div>
  {#if editing}
    <EditPanel row={editing} onclose={() => void closePanel()} />
  {/if}
</div>
{/if}

<style>
  .voices {
    flex: 1;
    min-height: 0;
    display: flex;
  }
  /* The rows follow its width: beside the panel in a small window the sample goes under the name. */
  .main {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px 32px 0;
    container-type: inline-size;
  }
  header {
    display: flex;
    align-items: flex-start;
    gap: 12px;
  }
  header > div {
    flex: 1;
    min-width: 0;
  }
  .heads {
    display: flex;
    gap: 20px;
    padding: 0 17px;
    overflow: hidden;
    scrollbar-gutter: stable; /* as wide as the rows */
    font-size: 13px;
    font-weight: 600;
    color: var(--sub);
  }
  .speaker {
    width: 206px;
    flex: none;
  }
  .speaker.choosing {
    width: 246px;
  }
  .sound {
    flex: 0 1 380px;
    min-width: 0;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    column-gap: 8px;
  }
  .sound :global(.full) {
    margin-left: auto;
    font-size: 13px;
    padding: 0;
  }
  .says {
    flex: 1 0 260px;
  }
  .edit-space {
    width: 96px;
    flex: none;
  }
  .list {
    flex: 1;
    min-height: 0;
    overflow: auto;
    scrollbar-gutter: stable;
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding: 2px 2px 20px;
  }
  @container (max-width: 620px) {
    .heads .says,
    .edit-space {
      display: none;
    }
  }
</style>
