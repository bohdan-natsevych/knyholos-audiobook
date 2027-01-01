<!-- All speakers with their number of lines; choosing one shows only its lines. -->
<script lang="ts">
  import { displayName, inkOf } from '../../lib/logic/names'
  import { num } from '../../lib/logic/numbers'
  import { lines } from '../../lib/state/lines.svelte'
  import Card from '../../lib/ui/Card.svelte'

  let { picked, onpick }: { picked: string | null; onpick: (label: string | null) => void } = $props()
</script>

<Card class="speakers" aria-label="Speakers">
  <h2>Speakers</h2>
  <ul>
    <li>
      <button type="button" class={{ on: picked === null }} aria-pressed={picked === null} onclick={() => onpick(null)}>
        <span>Everyone</span> <span class="count">{num(lines.all.length)}</span>
      </button>
    </li>
    {#each lines.speakers as speaker (speaker.label)}
      <li>
        <button
          type="button"
          class={{ on: picked === speaker.label }}
          aria-pressed={picked === speaker.label}
          onclick={() => onpick(speaker.label)}
        >
          <span style:color={inkOf(speaker.label, lines.labels)}>{displayName(speaker.label)}</span>
          <span class="count">{num(speaker.lines)}</span>
        </button>
      </li>
    {/each}
  </ul>
</Card>

<style>
  :global(.speakers) {
    width: 240px;
    flex: none;
    display: flex;
    flex-direction: column;
    min-height: 0;
    padding: 12px 8px;
    border-bottom: 0;
    border-radius: 10px 10px 0 0;
  }
  h2 {
    padding: 0 8px 8px;
  }
  ul {
    flex: 1;
    min-height: 0;
    overflow: auto;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  button {
    display: flex;
    width: 100%;
    align-items: center;
    gap: 8px;
    min-height: 40px;
    padding: 0 8px;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--ink);
    font-size: 14px;
    font-weight: 600;
    text-align: left;
  }
  button span:first-child {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .on {
    background: var(--tint);
  }
  .count {
    font-weight: 400;
    color: var(--sub);
  }
</style>
