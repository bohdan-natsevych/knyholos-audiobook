<!-- Which lines the list shows. -->
<script module lang="ts">
  export type Tab = 'all' | 'check' | 'recorded' | 'waiting'
</script>

<script lang="ts">
  import type { Counts } from '../../lib/logic/recording'
  import { num } from '../../lib/logic/numbers'

  let { tab, counts, onpick }: { tab: Tab; counts: Counts; onpick(tab: Tab): void } = $props()

  const tabs = $derived<[Tab, string][]>([
    ['all', 'All lines'],
    ['check', `To check (${num(counts.toCheck)})`],
    ['recorded', `Recorded (${num(counts.recorded)})`],
    ['waiting', `Waiting (${num(counts.waiting)})`],
  ])
</script>

{#each tabs as [id, label] (id)}
  <button type="button" aria-pressed={tab === id} onclick={() => onpick(id)}>{label}</button>
{/each}

<style>
  button {
    min-height: 40px;
    padding: 0 14px;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
    background: #fff;
    color: var(--ink);
    font-size: 14px;
    font-weight: 500;
  }
  button[aria-pressed='true'] {
    border-color: var(--blue);
    background: var(--tint);
  }
</style>
