<!-- The speakers of the book: describe them, make their voices, and hear them. -->
<script lang="ts">
  import { onDestroy, tick, untrack } from 'svelte'
  import { SvelteSet } from 'svelte/reactivity'
  import { roughly } from '../../lib/logic/numbers'
  import { count, num } from '../../lib/logic/numbers'
  import { createSeconds, describeSeconds } from '../../lib/logic/estimates'
  import { describeAgainQuestion, makeAllQuestion } from '../../lib/logic/voiceQuestions'
  import {
    creatable, needsVoice, openingSample, own, phaseOf, undescribed, type Row,
  } from '../../lib/logic/voiceRows'
  import { planNote, waits } from '../../lib/logic/work'
  import { checks } from '../../lib/state/checks.svelte'
  import { facts } from '../../lib/state/facts.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import { voicesView } from '../../lib/state/voicesView.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Stages, { type Stage } from '../../lib/ui/Stages.svelte'
  import AgainMenu from './AgainMenu.svelte'
  import ChooseAgain from './ChooseAgain.svelte'
  import EditPanel from './edit/EditPanel.svelte'
  import VoiceRow from './VoiceRow.svelte'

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
  const toDescribe = $derived(undescribed(rows))
  const toCreate = $derived(creatable(rows))
  const made = $derived(owners.length - needsVoice(rows).length)
  const described = $derived(owners.length - toDescribe.length)
  const unheard = $derived(facts().unheard)
  const working = $derived(jobs.active.find(job => job.kind === 'persona' || job.kind === 'voices'))
  const other = $derived(working ? null : jobs.shown)
  const wait = $derived(jobs.shown ? waits(jobs.shown) : undefined)
  const note = (action: 'describe' | 'create') => planNote(models.planOf(action), models.reply?.models ?? [])

  const about = (seconds: number) => roughly(seconds).replace(/^a/, 'A')
  const stages = $derived.by((): Stage[] => {
    const reading = working?.kind === 'persona' && working.progress?.step === 'discovery'
    const describe = writeIt
      ? 'Write how the narrator should sound'
      : described
        ? `${num(described)} of ${num(owners.length)} described`
        : reading
          ? 'Reading the lines'
          : about(describeSeconds(owners.length))
    const create = phase === 'describe' ? 'Opens after Describe' : made ? `${num(made)} of ${num(owners.length)} made` : about(createSeconds(toCreate.length))
    const listen = phase !== 'listen' ? 'Opens after Create' : unheard ? `${num(unheard)} not heard yet` : 'All heard'
    return [
      { title: 'Describe', note: describe, state: phase === 'describe' ? 'now' : 'done' },
      { title: 'Create', note: create, state: phase === 'describe' ? 'locked' : phase === 'create' ? 'now' : 'done' },
      { title: 'Listen', note: listen, state: phase === 'listen' ? 'now' : 'locked' },
    ]
  })

  // Those that a new version can be made of.
  const eligible = $derived(owners.filter(row => row.description))
  const choosing = $derived(voicesView.mode === 'choose')
  const ticked = $derived(eligible.filter(row => chosen.has(row.label)))
  const editing = $derived(rows.find(row => row.label === voicesView.edit))
  const again = $derived([
    {
      title: 'Choose voices to make again',
      note: 'New versions of the voices you tick',
      press: () => {
        chosen.clear()
        voicesView.close()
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
    if (await questions.ask(makeAllQuestion(labels.length, note('create')))) await voices.create(labels)
  }

  async function describeAgain() {
    const descriptions = owners.filter(row => row.description).length
    if (await questions.ask(describeAgainQuestion(descriptions, note('describe')))) await voices.describe(true)
  }

  async function makeChosen() {
    const labels = ticked.map(row => row.label)
    voicesView.mode = 'list'
    chosen.clear()
    await voices.create(labels)
  }

  function open(row: Row, fix = false) {
    voicesView.open(row, { opening: row.label === narrator?.label ? openingSample(lines.all) : '', fix })
  }

  function toggle(row: Row) {
    if (voicesView.edit === row.label && !voicesView.fix) voicesView.close()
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
    const row = [...(list?.querySelectorAll<HTMLElement>('[data-label]') ?? [])].find(e => e.dataset.label === label)
    const smooth = !matchMedia('(prefers-reduced-motion: reduce)').matches
    row?.scrollIntoView?.({ block: 'center', behavior: smooth ? 'smooth' : 'auto' })
  }
  $effect(() => {
    const ids = toCheck
    untrack(() => checks.set(ids, label => void goTo(label)))
  })
  onDestroy(() => {
    checks.clear()
    if (voicesView.mode === 'choose') voicesView.mode = 'list'
    voicesView.close()
  })
</script>

<div class="voices">
  <div class="main">
    <header>
      <div>
        <h1>Voices</h1>
        <p class="lead">{choosing ? 'Tick the voices that should get a new version.' : LEADS[phase]}</p>
      </div>
      {#if !choosing && rows.some(row => row.voice.has_voice)}
        <AgainMenu items={again} disabled={!!jobs.shown} title={wait} />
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
      <Card class="voice-stages" aria-label="Making the voices">
        <Stages {stages}>
          {#if phase === 'listen'}
            <Button onclick={() => { voicesView.close(); voicesView.mode = 'one' }}>Listen one by one</Button>
          {:else if !working && phase === 'describe' && writeIt}
            <Button kind="primary" onclick={() => open(narrator!)}>Write it</Button>
          {:else if !working && phase === 'describe'}
            <span class="sub">{other ? wait : note('describe')}</span>
            <Button kind="primary" disabled={!!other} title={wait} onclick={() => void voices.describe(false)}>
              {described === 0
                ? `Describe ${count(toDescribe.length, 'voice')}`
                : toDescribe.length === 1 ? 'Describe the other voice' : `Describe the other ${num(toDescribe.length)} voices`}
            </Button>
          {:else if !working && toCreate.length}
            <span class="sub">{other ? wait : note('create')}</span>
            <Button kind="primary" disabled={!!other} title={wait} onclick={() => void voices.create(null)}>
              {made === 0
                ? `Create ${count(toCreate.length, 'voice')}`
                : toCreate.length === 1 ? 'Create the other voice' : `Create the other ${num(toCreate.length)} voices`}
            </Button>
          {/if}
        </Stages>
      </Card>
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
  {#if editing && !choosing}
    <EditPanel row={editing} onclose={() => voicesView.close()} />
  {/if}
</div>

<style>
  .voices {
    flex: 1;
    min-height: 0;
    display: flex;
  }
  .main {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px 32px 0;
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
  .main :global(.voice-stages) {
    display: flex;
    min-height: 44px;
    padding: 12px 16px;
  }
  .heads {
    display: flex;
    gap: 20px;
    padding: 0 17px;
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
    width: 380px;
    flex: none;
    display: flex;
    align-items: center;
  }
  .sound :global(.full) {
    margin-left: auto;
    font-size: 13px;
    padding: 0;
  }
  .says {
    flex: 1;
  }
  .list {
    flex: 1;
    min-height: 0;
    overflow: auto;
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding: 2px 2px 20px;
  }
</style>
