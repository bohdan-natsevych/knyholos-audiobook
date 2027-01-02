<!-- The finished files, and what stands in the way of the next one. -->
<script lang="ts">
  import { onDestroy, onMount } from 'svelte'
  import { conditionsOf, MAKE, requestOf, WAITS_FOR } from '../../lib/logic/finals'
  import { count } from '../../lib/logic/numbers'
  import { countsOf } from '../../lib/logic/recording'
  import { waits } from '../../lib/logic/work'
  import { details } from '../../lib/state/details.svelte'
  import { facts } from '../../lib/state/facts.svelte'
  import { files } from '../../lib/state/files.svelte'
  import { footerButton } from '../../lib/state/footerButton.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { scriptChecks } from '../../lib/state/scriptChecks.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Conditions from './Conditions.svelte'
  import Details from './Details.svelte'
  import Files from './Files.svelte'
  import Kinds from './Kinds.svelte'

  const counts = $derived(countsOf(lines.all))
  const differences = $derived(scriptChecks.text?.unresolved ?? 0)
  const conditions = $derived.by(() => {
    const { voiced, speakers } = facts()
    const lost = scriptChecks.text?.fallback_rows.length ?? 0
    const checksOn = settings.config?.tts.check_clips !== false
    return conditionsOf(counts, { differences, lost, voiced, speakers, checksOn })
  })
  const known = $derived(!!scriptChecks.text) // nothing is said about the words before they were compared
  const ready = $derived(known && conditions.every(condition => condition.ok))
  const kind = $derived(details.kind)
  const blocking = $derived(jobs.active.find(job => WAITS_FOR[kind].includes(job.kind)))
  const wait = $derived(blocking ? waits(blocking) : undefined)

  const differing = $derived(conditions.find(condition => !condition.ok && condition.screen === 'script' && differences))
  const previewHint = $derived(
    !counts.recorded
      ? 'A preview needs at least one recorded line.'
      : (differing?.text ??
          wait ??
          `A preview holds the ${count(counts.recorded, 'line')} recorded so far. Needs no model.`),
  )

  async function make(preview: boolean) {
    if (!details.value) return
    try {
      await details.flush() // the file is named by the title
    } catch (error) {
      notices.failed(error)
      return
    }
    const request = requestOf(details.kind, preview, details.value)
    if (await jobs.start(request.path, request.body)) await files.refresh().catch(() => {}) // the poll asks again
  }

  $effect(() => {
    footerButton.current = {
      text: `${MAKE[kind]}${files.reply?.final[kind] ? ' again' : ''}`,
      note: wait ?? (ready ? '' : 'Opens when everything on the right is done.'),
      disabled: !ready || !!wait || !details.value,
      press: () => void make(false),
    }
  })
  onMount(() => {
    void details.load().catch(error => notices.failed(error))
    void scriptChecks.refresh().catch(() => {}) // the poll asks again
  })
  onDestroy(() => {
    footerButton.current = null
    void details.flush().catch(error => notices.failed(error))
  })
</script>

<div class="audiobook">
  <h1>Audiobook</h1>
  {#if files.list.length}<Files />{/if}
  <div class="panes">
    <div class="make">
      <Kinds />
      <Details />
    </div>
    <Conditions
      conditions={known ? conditions : conditions.slice(1)}
      previewText={files.reply?.preview[kind] ? 'Make the preview again' : 'Make a preview now'}
      {previewHint}
      previewOff={!counts.recorded || !!differences || !!wait || !details.value}
      onpreview={() => void make(true)}
    />
  </div>
</div>

<style>
  .audiobook {
    display: flex;
    flex-direction: column;
    gap: 20px;
    padding: 24px 32px;
  }
  h1 {
    margin: 0;
  }
  .panes {
    display: flex;
    align-items: flex-start;
    gap: 24px;
  }
  .make {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 20px;
  }
</style>
