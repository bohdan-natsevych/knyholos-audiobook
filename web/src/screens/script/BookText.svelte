<!-- The text of the book, with the passage that the script run reads. -->
<script lang="ts">
  import { tick } from 'svelte'
  import { pieces, placeOf, type Piece } from '../../lib/logic/bookText'
  import { live } from '../../lib/state/live.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import VirtualList from '../../lib/ui/VirtualList.svelte'

  const list = $derived(pieces(project.book?.text ?? ''))
  const stage = $derived(live.reply?.stage)
  const place = $derived(stage === 'lines' ? placeOf(list, live.reply!.book) : null)
  const at = $derived(place?.first)
  const parts = $derived(live.reply?.parts)
  const done = $derived(
    stage === 'guide'
      ? 'Reading the whole book'
      : parts?.done && parts.total
        ? `${Math.floor((100 * parts.done) / parts.total)}% done`
        : '',
  )
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')

  let following = $state(true) // until the reader scrolls, in each run anew
  let view = $state<VirtualList<Piece>>()

  $effect(() => {
    if (!stage) following = true
  })

  $effect(() => {
    const index = at
    if (index === undefined || !following) return
    void tick().then(() => view?.show(list[index]!.from, 'start', true))
  })
</script>

<Card class="pane" aria-label="The book">
  <header>
    <h2>The book</h2>
    {#if !following && place}
      <Button kind="link" onclick={() => (following = true)}>Back to the current place</Button>
    {/if}
    <span class="sub">{done}</span>
  </header>
  <VirtualList
    bind:this={view}
    items={list}
    key={piece => piece.from}
    estimate={58}
    startAt={90}
    label="The text of the book"
    onuserscroll={() => place && (following = false)}
  >
    {#snippet row(piece: Piece, i: number)}
      {const now = $derived(!!place && i >= place.first && i <= place.last)}
      <p
        class={[
          'book-type',
          { now, from: now && i === place!.first, to: now && i === place!.last },
          { done: place && i < place.first, heading: piece.heading },
        ]}
        data-now={now ? 'yes' : 'no'}
        {lang}>{piece.text}</p>
    {/snippet}
  </VirtualList>
</Card>

<style>
  p {
    margin: 0 10px;
    padding: 5px 10px 5px 12px;
    border-left: 3px solid transparent;
    overflow-wrap: anywhere;
  }
  .now {
    background: var(--mark);
  }
  .from {
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
  }
  .to {
    border-bottom-left-radius: 6px;
    border-bottom-right-radius: 6px;
  }
  .done {
    border-left-color: #6fd3b4;
  }
  .heading {
    font-weight: 700;
  }
</style>
