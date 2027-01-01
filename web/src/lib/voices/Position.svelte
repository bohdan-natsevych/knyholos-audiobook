<!-- Where the sound of `trackKey` is, and a slider that moves in it. -->
<script lang="ts">
  import { clock } from '../logic/numbers'
  import { player } from '../state/player.svelte'

  let { trackKey, length }: { trackKey: string; length: number } = $props()

  const on = $derived(player.key === trackKey)
  const total = $derived((on && player.length) || length)
  const at = $derived(on ? Math.min(player.at, total) : 0)
</script>

<div class="position">
  <input
    type="range"
    aria-label="Position in the sample"
    min="0"
    max={total}
    step="0.25"
    value={at}
    disabled={!on}
    oninput={event => player.seek(trackKey, Number(event.currentTarget.value))}
  />
  <span>{clock(at)} / {clock(total)}</span>
</div>

<style>
  .position {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  input {
    flex: 1;
    min-width: 0;
    accent-color: var(--blue);
  }
  span {
    font-size: 13px;
    font-variant-numeric: tabular-nums;
    color: var(--sub);
  }
</style>
