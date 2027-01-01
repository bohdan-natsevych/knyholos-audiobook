<!-- A sound of the panel: play, its name, where it is, and what is done with it. -->
<script lang="ts">
  import type { Snippet } from 'svelte'
  import { clock } from '../../../lib/logic/numbers'
  import { player, type Track } from '../../../lib/state/player.svelte'
  import PlayButton from '../../../lib/voices/PlayButton.svelte'
  import Position from '../../../lib/voices/Position.svelte'

  let {
    track,
    name,
    title,
    note,
    children,
  }: {
    track: Track | null
    name: string // of the sound, for the button
    title: string
    note?: string // else the length of the sound
    children?: Snippet
  } = $props()

  const current = $derived(!!track && player.key === track.key)
</script>

<div class="take">
  <PlayButton {track} {name} tone="tint" />
  <div class="text">
    <div class="title">{title}</div>
    {#if note}<div class="small">{note}</div>{/if}
    {#if current}<Position trackKey={track!.key} length={track!.length ?? 0} />
    {:else if !note && track}<div class="small time">0:00 / {clock(track.length ?? 0)}</div>{/if}
  </div>
  {@render children?.()}
</div>

<style>
  .take {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 6px 12px;
    border: 1px solid var(--line);
    border-radius: 8px;
  }
  .text {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .title {
    font-size: 14px;
    font-weight: 600;
  }
  .small {
    font-size: 13px;
    color: var(--sub);
  }
  .time {
    font-variant-numeric: tabular-nums;
  }
</style>
