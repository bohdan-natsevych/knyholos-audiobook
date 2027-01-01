<!-- Plays one sound, or pauses it. Without a sound it is grey. -->
<script lang="ts">
  import { player, type Track } from '../state/player.svelte'
  import Icon from '../ui/Icon.svelte'

  let {
    track,
    name,
    size = 44,
    tone = 'main',
  }: { track: Track | null; name: string; size?: 44 | 48 | 72; tone?: 'main' | 'tint' } = $props()

  const on = $derived(!!track && player.playing && player.key === track.key && player.src === track.src)
</script>

<button
  type="button"
  class={tone}
  style:width="{size}px"
  style:height="{size}px"
  aria-label="{on ? 'Pause' : 'Play'} {name}"
  disabled={!track}
  onclick={() => track && player.toggle(track)}
>
  <Icon name={on ? 'pause' : 'play'} size={20} />
</button>

<style>
  button {
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 0;
    border: 0;
    border-radius: 50%;
  }
  .main {
    background: var(--blue);
    color: #fff;
  }
  .tint {
    background: var(--tint);
    color: var(--blue);
  }
  button:disabled {
    background: #e3e8ee;
    color: #5b6878;
  }
</style>
