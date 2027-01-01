<!-- Describe, create, listen: how far the voices are, and the button for what comes next. -->
<script lang="ts">
  import { createSeconds, describeSeconds } from '../../lib/logic/estimates'
  import { count, num, roughly } from '../../lib/logic/numbers'
  import { creatable, needsVoice, own, phaseOf, trackOf, undescribed } from '../../lib/logic/voiceRows'
  import { planNote, waits } from '../../lib/logic/work'
  import { facts } from '../../lib/state/facts.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Stages, { type Stage } from '../../lib/ui/Stages.svelte'

  let {
    writeIt,
    onwrite,
    onlisten,
    onwork,
  }: {
    writeIt: boolean // a narrator whose voice only the user can describe
    onwrite(): void
    onlisten(): void
    onwork(work: () => Promise<unknown>): void
  } = $props()

  const rows = $derived(voices.list)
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
    const create =
      phase === 'describe'
        ? 'Opens after Describe'
        : made ? `${num(made)} of ${num(owners.length)} made` : about(createSeconds(toCreate.length))
    const listen = phase !== 'listen' ? 'Opens after Create' : unheard ? `${num(unheard)} not heard yet` : 'All heard'
    return [
      { title: 'Describe', note: describe, state: phase === 'describe' ? 'now' : 'done' },
      { title: 'Create', note: create, state: phase === 'describe' ? 'locked' : phase === 'create' ? 'now' : 'done' },
      { title: 'Listen', note: listen, state: phase === 'listen' ? 'now' : 'locked' },
    ]
  })
</script>

<Card class="voice-stages" aria-label="Making the voices">
  <Stages {stages}>
    {#if phase === 'listen' && owners.some(row => trackOf(row))}
      <Button onclick={onlisten}>Listen one by one</Button>
    {:else if !working && phase === 'describe' && writeIt}
      <Button kind="primary" onclick={onwrite}>Write it</Button>
    {:else if !working && phase === 'describe'}
      <span class="sub">{other ? wait : note('describe')}</span>
      <Button kind="primary" disabled={!!other} title={wait} onclick={() => onwork(() => voices.describe(false))}>
        {described === 0
          ? `Describe ${count(toDescribe.length, 'voice')}`
          : toDescribe.length === 1 ? 'Describe the other voice' : `Describe the other ${num(toDescribe.length)} voices`}
      </Button>
    {:else if !working && toCreate.length}
      <span class="sub">{other ? wait : note('create')}</span>
      <Button kind="primary" disabled={!!other} title={wait} onclick={() => onwork(() => voices.create(null))}>
        {made === 0
          ? `Create ${count(toCreate.length, 'voice')}`
          : toCreate.length === 1 ? 'Create the other voice' : `Create the other ${num(toCreate.length)} voices`}
      </Button>
    {/if}
  </Stages>
</Card>

<style>
  :global(.voice-stages) {
    display: flex;
    min-height: 44px;
    padding: 12px 16px;
  }
</style>
