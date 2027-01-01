<!-- The words of a text, with those that were heard differently marked. -->
<script lang="ts">
  import { settings } from '../state/settings.svelte'
  import { differs } from './words'

  let { words }: { words: [string, string][] } = $props()

  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
</script>

<p class="book-type" {lang}>
  {#each words as [word, state], i (i)}
    {#if differs(state)}<span class="differs" title="Heard differently">{word}</span>{:else}{word}{/if}{i <
    words.length - 1
      ? ' '
      : ''}
  {/each}
</p>

<style>
  p {
    margin: 0;
    overflow-wrap: anywhere;
  }
  .differs {
    border-radius: 3px;
    background: var(--differs);
  }
</style>
