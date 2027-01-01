<!-- The voice of another speaker, for one person with two names. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { leadsTo, type Row } from '../../../lib/logic/voiceRows'
  import { voices } from '../../../lib/state/voices.svelte'
  import type { Change } from './change'

  let { row, change = $bindable(null) }: { row: Row; change?: Change | null } = $props()

  let picked = $state(untrack(() => row.voice.config.alias_of ?? ''))

  // Every other speaker, but those whose voice would come back here.
  const others = $derived(
    voices.list.filter(other => other.label !== row.label && !leadsTo(voices.rows, other.label, row.label)),
  )
  const target = $derived(others.some(other => other.label === picked) ? picked : (others[0]?.label ?? ''))

  $effect(() => {
    change = target ? { settings: { alias_of: target } } : null
    return () => (change = null)
  })
</script>

<div>
  <label for="same-voice">Use the voice of</label>
  <select id="same-voice" value={target} onchange={event => (picked = event.currentTarget.value)}>
    {#each others as other (other.label)}<option value={other.label}>{other.name}</option>{/each}
  </select>
  <div class="help">For one person who has two names in the script.</div>
</div>

<style>
  label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  select {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    background: #fff;
    font-size: 15px;
  }
  .help {
    margin-top: 4px;
    font-size: 13px;
    color: var(--sub);
  }
</style>
