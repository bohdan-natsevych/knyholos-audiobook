<!-- What a sample says, with the phrase that is read marked, and with `words` those that were heard differently. -->
<script lang="ts">
  import { phraseAt, phrases, type Phrase } from '../logic/phrases'
  import { player } from '../state/player.svelte'
  import { settings } from '../state/settings.svelte'
  import { differs } from './words'

  let {
    text,
    trackKey,
    length,
    words,
    clamp = false,
    large = false,
  }: {
    text: string
    trackKey: string
    length: number
    words?: [string, string][] // of the whole text, as the check compared them
    clamp?: boolean // three lines
    large?: boolean
  } = $props()

  interface Part {
    text: string
    differs: boolean
  }

  const list = $derived(phrases(text))
  // The pieces of each phrase: with `words`, every word is one of its own, else the phrase is one.
  const parts = $derived.by((): Part[][] => {
    let word = 0
    return list.map((phrase: Phrase) => {
      if (!words) return [{ text: phrase.text, differs: false }]
      return phrase.text
        .split(/(\s+)/)
        .filter(Boolean)
        .map(piece => ({ text: piece, differs: !!piece.trim() && differs(words[word++]?.[1]) }))
    })
  })
  const now = $derived(
    player.key === trackKey && (player.playing || player.at > 0)
      ? phraseAt(list, player.at, player.length || length)
      : -1,
  )
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
</script>

<p class={['book-type', { clamp, large }]} {lang}>
  {#each parts as phrase, i (i)}
    <span class={{ now: i === now }}>
      {#each phrase as part, j (j)}
        {#if part.differs}<span class="differs" title="Heard differently">{part.text}</span
          >{:else}{part.text}{/if}
      {/each}
    </span>
  {/each}
</p>

<style>
  p {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .clamp {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 3;
    line-clamp: 3;
    overflow: hidden;
  }
  .large {
    font-size: 22px;
  }
  span {
    border-radius: 3px;
  }
  .now {
    background: var(--wheat);
  }
  .differs {
    background: var(--differs);
  }
  .now .differs {
    background: var(--wheat);
    box-shadow: inset 0 -2px var(--warn);
  }
</style>
