<!-- The activity log at the foot of the screen. -->
<script lang="ts">
  import { log } from '../state/log.svelte'

  const TABS = [
    ['all', 'Everything'],
    ['Models', 'Models'],
    ['Work', 'Work'],
  ] as const
  const entries = $derived(log.tab === 'all' ? log.entries : log.entries.filter(entry => entry.who === log.tab))

  let box = $state<HTMLElement>()
  let follow = true // until the user scrolls up

  $effect(() => {
    if (box && entries.length && follow) box.scrollTop = box.scrollHeight
  })
  const scrolled = () => {
    if (box) follow = box.scrollHeight - box.scrollTop - box.clientHeight < 8
  }
</script>

{#if log.open}
  <section aria-label="Log">
    <div class="head">
      <h2>Log</h2>
      {#each TABS as [id, name] (id)}
        <button type="button" aria-pressed={log.tab === id} onclick={() => (log.tab = id)}>{name}</button>
      {/each}
    </div>
    <div class="entries" role="log" bind:this={box} onscroll={scrolled}>
      {#each entries as entry (entry.n)}
        <div class="entry"><span class="time">{entry.time}</span><span class="who">{entry.who}</span><span>{entry.text}</span></div>
      {:else}
        <p>Nothing has run yet.</p>
      {/each}
    </div>
  </section>
{/if}

<style>
  section {
    flex: none;
    height: 260px;
    display: flex;
    flex-direction: column;
    background: var(--navy);
    color: #fff;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 6px 32px;
  }
  h2 {
    margin: 0 12px 0 0;
    font-size: 14px;
    font-weight: 600;
  }
  button {
    min-height: 32px;
    padding: 0 12px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    color: #fff;
    font-size: 13px;
  }
  button[aria-pressed='true'] {
    background: #2f4270;
  }
  .entries {
    flex: 1;
    min-height: 0;
    overflow: auto;
    padding: 2px 32px 12px;
    font-family: ui-monospace, Consolas, monospace;
    font-size: 13px;
    line-height: 1.6;
  }
  .entry {
    display: flex;
    gap: 16px;
  }
  .time {
    flex: none;
    color: #c5cee2;
  }
  .who {
    width: 60px;
    flex: none;
    color: var(--wheat);
  }
  p {
    margin: 0;
    color: #c5cee2;
  }
</style>
