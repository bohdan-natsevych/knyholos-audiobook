<!-- One voice large, then the next one that was not heard. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { count, num } from '../../lib/logic/numbers'
  import { trackOf, type Row } from '../../lib/logic/voiceRows'
  import { heard } from '../../lib/state/heard.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { player } from '../../lib/state/player.svelte'
  import { voicesView } from '../../lib/state/voicesView.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import PlayButton from '../../lib/voices/PlayButton.svelte'
  import Position from '../../lib/voices/Position.svelte'
  import Sample from '../../lib/voices/Sample.svelte'

  // `rows`: the speakers with a voice of their own that has a sound.
  let { rows, onedit }: { rows: Row[]; onedit(row: Row): void } = $props()

  const unheard = (row: Row) => !heard.has(row.clip!)
  // Fixed once, at the start: hearing a voice must not move on by itself.
  let current = $state(untrack(() => (rows.find(unheard) ?? rows[0]!).label))

  const index = $derived(Math.max(0, rows.findIndex(row => row.label === current)))
  const row = $derived(rows[index]!)
  const key = $derived(`voice:${row.label}`)

  function pick(label: string) {
    player.pause()
    current = label
  }

  function next() {
    heard.add(row.clip!)
    const after = [...rows.slice(index + 1), ...rows.slice(0, index)].find(unheard)
    if (!after) {
      voicesView.mode = 'list'
      jobs.tell(rows.length === 1 ? 'The voice is heard.' : `All ${num(rows.length)} voices are heard.`)
      return
    }
    current = after.label
    player.play(trackOf(after)!)
  }
</script>

<div class="one">
  <div class="main">
    <div class="in">
      <div class="head">
        <PlayButton track={trackOf(row)} name={row.name} size={72} />
        <div>
          <h1>{row.name}</h1>
          <div class="sub-text">Voice {num(index + 1)} of {num(rows.length)}, speaks {count(row.lines, 'line')}</div>
        </div>
      </div>
      <div class="sample">
        {#if row.sample}<Sample text={row.sample} trackKey={key} length={row.length} large />{/if}
      </div>
      <Position trackKey={key} length={row.length} />
      <Card class="sounds">
        <h2>How the voice should sound</h2>
        <p>{row.description ?? ''}</p>
      </Card>
      <div class="buttons">
        <Button icon="pencil" onclick={() => onedit(row)}>Edit this voice</Button>
        <Button kind="primary" class="next" onclick={next}>Sounds right, next voice</Button>
      </div>
    </div>
  </div>
  <aside aria-label="All voices">
    <div class="top">
      <h2>All voices</h2>
      <Button kind="link" onclick={() => (voicesView.mode = 'list')}>Show as list</Button>
    </div>
    {#each rows as other (other.label)}
      <button type="button" class={{ on: other.label === row.label }} aria-pressed={other.label === row.label} onclick={() => pick(other.label)}>
        <span class="name">{other.name}</span>
        {#if !unheard(other)}<span class="heard"><Icon name="check" size={16} />Heard</span>{/if}
      </button>
    {/each}
  </aside>
</div>

<style>
  .one {
    flex: 1;
    min-height: 0;
    display: flex;
  }
  .main {
    flex: 1;
    min-width: 0;
    overflow: auto;
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 24px 32px;
  }
  .in {
    width: 100%;
    max-width: 760px;
    display: flex;
    flex-direction: column;
    gap: 22px;
    margin: auto 0;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 20px;
  }
  .head > div {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  h1 {
    margin: 0;
    font-size: 30px;
    line-height: 1.2;
  }
  .sub-text {
    color: var(--sub);
  }
  .sample {
    min-height: 170px;
  }
  .sample :global(p) {
    line-height: 1.55;
  }
  .in :global(.sounds) {
    padding: 16px 20px;
  }
  .in :global(.sounds h2) {
    margin: 0 0 4px;
    font-size: 14px;
  }
  .in :global(.sounds p) {
    margin: 0;
  }
  .buttons {
    display: flex;
    gap: 12px;
  }
  .buttons :global(.next) {
    margin-left: auto;
  }
  aside {
    width: 280px;
    flex: none;
    overflow: auto;
    padding: 16px 12px;
    border-left: 1px solid var(--line);
    background: #fff;
  }
  .top {
    display: flex;
    align-items: center;
    padding: 0 12px 12px;
  }
  .top h2 {
    flex: 1;
  }
  aside > button {
    display: flex;
    width: 100%;
    min-height: 44px;
    align-items: center;
    gap: 8px;
    padding: 0 12px;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--ink);
    font-size: 15px;
    text-align: left;
  }
  aside > button.on {
    background: var(--tint);
  }
  .name {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .heard {
    display: flex;
    align-items: center;
    gap: 4px;
    font-size: 13px;
    color: var(--ok);
  }
</style>
