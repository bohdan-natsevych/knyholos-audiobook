<!-- The lines of the book and their recordings. -->
<script lang="ts">
  import { onDestroy, onMount, tick, untrack } from 'svelte'
  import type { ApiError } from '../../lib/api/client'
  import type { Line } from '../../lib/api/types'
  import { isRecorded, stateOf } from '../../lib/logic/lineState'
  import { displayName } from '../../lib/logic/names'
  import { count, num } from '../../lib/logic/numbers'
  import { countsOf, tooLongText } from '../../lib/logic/recording'
  import { waits } from '../../lib/logic/work'
  import { checks } from '../../lib/state/checks.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { playLines } from '../../lib/state/playLines.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { route } from '../../lib/state/route.svelte'
  import { scriptChecks } from '../../lib/state/scriptChecks.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Notice from '../../lib/ui/Notice.svelte'
  import VirtualList from '../../lib/ui/VirtualList.svelte'
  import LineTabs, { type Tab } from './LineTabs.svelte'
  import MoreMenu from './MoreMenu.svelte'
  import Progress from './Progress.svelte'
  import RecordedLine from './RecordedLine.svelte'

  const TABS: Tab[] = ['all', 'check', 'recorded', 'waiting']
  let tab = $state<Tab>('all')
  // An address can name the tab, as a link of another screen does.
  $effect(() => {
    const named = TABS.find(id => id === route.section)
    if (named) tab = named
  })
  let list = $state<ReturnType<typeof VirtualList<Line>>>()

  const counts = $derived(countsOf(lines.all))
  const inTab: Record<Tab, (line: Line) => boolean> = {
    all: () => true,
    check: line => stateOf(line) === 'check',
    recorded: isRecorded,
    waiting: line => line.has_word && !isRecorded(line),
  }
  const shown = $derived(tab === 'all' ? lines.all : lines.all.filter(inTab[tab]))
  const checksOn = $derived(settings.config?.tts.check_clips !== false)

  // A script or review run replaces the lines; a line records beside a batch, not beside other work.
  const locked = $derived(jobs.active.find(job => job.kind === 'script' || job.kind === 'review'))
  const recordWait = $derived(jobs.shown && jobs.shown.kind !== 'line' ? waits(jobs.shown) : undefined)

  // --- In the way of a start ---
  const differences = $derived(scriptChecks.text?.unresolved ?? 0)
  const lost = $derived(scriptChecks.text?.fallback_rows.length ?? 0)
  // Once lines are recorded the screen stays open, also when a speaker has no voice.
  const missing = $derived(counts.recorded ? lines.labels.filter(label => !voices.works(label)) : [])
  // Whose voices are made for them: an alias takes that of its target.
  const owners = $derived([...new Set(missing.map(label => voices.list.find(row => row.label === label)?.target ?? label))])
  const described = $derived(owners.every(label => voices.list.find(row => row.label === label)?.description))

  // --- Recording ---
  function tooLong(error: ApiError) {
    const uids = Object.keys((error.body.direction_errors ?? {}) as Record<string, string>)
    if (!uids.length) return null
    const press = () => {
      route.go('recording')
      lines.wanted = uids[0]!
    }
    const text = tooLongText(uids.map(uid => lines.numberOf(uid)))
    return { text, tone: 'plain' as const, buttons: [{ text: 'Show the line', press }] }
  }
  // `before`: what is asked for at each start.
  const record = (uids: () => string[], before?: () => Promise<void>) => {
    const batch = () => ({ uids: uids(), voice_revision: voices.revision, chunks_version: lines.version })
    const first = async () => {
      await before?.()
      const body = batch()
      return body.uids.length ? body : null
    }
    const renewed = async (error: ApiError) => {
      if (!error.body.lines_changed && !error.body.voices_changed) return null
      await Promise.all([lines.refresh(), voices.refresh(), project.refresh()])
      return batch()
    }
    void jobs.start('/api/generate_batch_fast', first, { renewed, tell: tooLong })
  }
  // A line that was recorded since the page last asked what is left is not recorded twice.
  const recordRest = () => record(() => project.status?.stages?.to_render ?? [], () => project.refresh())
  async function recordLine(uid: string) {
    const body = { voice_revision: voices.revision }
    if (!(await jobs.start(`/api/chunks/${uid}/generate`, body, { tell: tooLong }))) await lines.refresh().catch(() => {})
  }

  // --- Playing ---
  function playAll() {
    if (playLines.on) return playLines.stop()
    const seen = (list?.visible() ?? []) as string[]
    playLines.start(playLines.uid && seen.includes(playLines.uid) ? playLines.uid : seen[0])
  }
  $effect(() => {
    const uid = playLines.on ? playLines.uid : null
    if (uid) untrack(() => void list?.show(uid, 'center', true))
  })

  // --- One line: of the footer, or of a message ---
  async function goTo(uid: string) {
    if (!shown.some(line => line.uid === uid)) {
      tab = 'all'
      await tick()
    }
    await list?.show(uid, 'center', true)
  }
  $effect(() => {
    const uid = lines.wanted
    if (!uid) return
    untrack(() => {
      lines.wanted = null
      lines.open(uid)
      void goTo(uid)
    })
  })
  $effect(() => {
    const ids = lines.all.filter(inTab.check).map(line => line.uid)
    untrack(() => checks.set(ids, uid => void goTo(uid)))
  })
  onMount(() => void scriptChecks.refresh().catch(() => {})) // the poll asks again
  onDestroy(() => checks.clear())
</script>

<div class="recording">
  <header>
    <div>
      <h1>Recording</h1>
      <p class="lead">{checksOn ? 'Every line is recorded and then checked by listening to it.' : 'Every line is recorded.'}</p>
    </div>
    <MoreMenu blocked={differences > 0 || missing.length > 0} wait={recordWait} onrecord={record} />
  </header>
  {#if differences}
    <Notice
      text="{count(differences, 'difference from the book has', 'differences from the book have')} to be settled first."
      buttons={[{ text: 'Go to Script', press: () => route.go('script') }]}
    />
  {/if}
  {#if missing.length}
    <Notice
      text="{count(missing.length, 'speaker has', 'speakers have')} no voice yet: {missing.map(displayName).join(', ')}."
      buttons={[
        described
          ? {
              text: owners.length === 1 ? 'Create this voice' : `Create these ${num(owners.length)} voices`,
              press: () => void voices.create(owners),
              disabled: !!jobs.shown,
              title: jobs.shown ? waits(jobs.shown) : undefined,
            }
          : { text: 'Go to Voices', press: () => route.go('voices') },
      ]}
    />
  {/if}
  {#if lost}
    <Notice
      text="{count(lost, 'line has', 'lines have')} no speaker and {lost === 1 ? 'is' : 'are'} left out."
      buttons={[{ text: 'Go to Script', press: () => route.go('script') }]}
    />
  {/if}
  <Progress {counts} blocked={differences > 0 || missing.length > 0} onrecord={recordRest} />
  <div class="bar">
    <LineTabs {tab} {counts} onpick={picked => (tab = picked)} />
    <span class="space"></span>
    <Button icon={playLines.on ? 'pause' : 'play'} disabled={!counts.recorded} onclick={playAll}>
      {playLines.on ? 'Pause' : 'Play the recorded lines'}
    </Button>
  </div>
  <Card class="lines-card">
    <VirtualList bind:this={list} items={shown} key={line => line.uid} estimate={72} label="The lines" keepPlace>
      {#snippet row(line: Line)}
        <RecordedLine
          {line}
          marked={checks.at === line.uid}
          playing={playLines.on && playLines.uid === line.uid}
          locked={locked ? waits(locked) : undefined}
          {recordWait}
          onrecord={() => void recordLine(line.uid)}
        />
      {/snippet}
    </VirtualList>
  </Card>
</div>

<style>
  .recording {
    flex: 1;
    min-height: 0;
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
  }
  .recording > :global(.notice) {
    margin: 0;
  }
  .bar {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .space {
    margin-left: auto;
  }
  .recording :global(.lines-card) {
    flex: 1;
    min-height: 240px;
    display: flex;
    flex-direction: column;
    border-bottom: 0;
    border-radius: 10px 10px 0 0;
  }
</style>
