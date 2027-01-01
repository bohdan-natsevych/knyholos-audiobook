<!-- A speaker: its sound, how the voice should sound, what the sample says, and what waits for a decision. -->
<script lang="ts">
  import { count } from '../../lib/logic/numbers'
  import { trackOf, type Row } from '../../lib/logic/voiceRows'
  import { checks } from '../../lib/state/checks.svelte'
  import { player } from '../../lib/state/player.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import { voicesView } from '../../lib/state/voicesView.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import PlayButton from '../../lib/voices/PlayButton.svelte'
  import Position from '../../lib/voices/Position.svelte'
  import Sample from '../../lib/voices/Sample.svelte'
  import SamePerson from './SamePerson.svelte'
  import SampleCheck from './SampleCheck.svelte'

  let {
    row,
    wide,
    full,
    editing,
    chosen = false,
    onedit,
    onchoose,
  }: {
    row: Row
    wide: boolean // with the description
    full: boolean // of the texts
    editing: boolean
    chosen?: boolean
    onedit(): void
    onchoose?(on: boolean): void
  } = $props()

  const key = $derived(`voice:${row.label}`)
  const current = $derived(player.key === key)
  const single = $derived(project.status?.narration?.mode === 'single')
  // Only in the list: while a voice is edited, or some are chosen, nothing asks.
  const asks = $derived(voicesView.mode === 'list' && !voicesView.edit)
  const checked = $derived(asks && row.state === 'check')
  const other = $derived(asks ? voices.pairs.get(row.label) : undefined)
  const clamp = $derived(!(full || current || editing || checked || other))
  const words = $derived(checked ? row.voice.sample_check?.takes[0]?.said : undefined)
  const tone = $derived(
    ['changed', 'version', 'check', 'broken'].includes(row.state)
      ? 'warn'
      : ['heard', 'edited'].includes(row.state) ? 'ok' : '',
  )
</script>

<article
  class={{ ring: current || editing || checks.at === row.label }}
  aria-label={row.name}
  data-label={row.label}
  data-marked={checks.at === row.label ? 'yes' : 'no'}
>
  {#if voicesView.mode === 'choose'}
    <span class="tick">
      {#if onchoose}
        <input
          type="checkbox"
          aria-label="Make a new version of {row.name}"
          checked={chosen}
          onchange={event => onchoose(event.currentTarget.checked)}
        />
      {/if}
    </span>
  {/if}
  <div class="who">
    <PlayButton track={trackOf(row)} name={row.name} size={48} />
    <div>
      <h2>{row.name}</h2>
      <div class="small">{count(row.lines, 'line')}</div>
      <div class="note {tone}">{row.note}</div>
    </div>
  </div>
  {#if wide}
    <div class="sound">
      {#if row.description}
        <p class={{ clamp, 'sub-text': row.source === 'same' }}>{row.description}</p>
      {:else if row.state === 'waiting' && !single}
        <p class="sub-text">The text model will write how this speaker should sound.</p>
      {/if}
    </div>
  {/if}
  <div class="says">
    {#if row.sample}
      <Sample text={row.sample} trackKey={key} length={row.length} {words} {clamp} />
    {:else if row.state === 'waiting' && !single}
      <p class="sub-text">It will also pick a passage of the book for the sample.</p>
    {/if}
    {#if current}<div class="position"><Position trackKey={key} length={row.length} /></div>{/if}
    {#if checked}<SampleCheck {row} />{/if}
    {#if other}<SamePerson {row} {other} />{/if}
  </div>
  <Button
    class="edit"
    icon="pencil"
    disabled={row.state === 'waiting' && !single}
    aria-label={editing ? `Close the editor of ${row.name}` : `Edit ${row.name}`}
    onclick={onedit}
  >
    {editing ? 'Close' : 'Edit'}
  </Button>
</article>

<style>
  article {
    flex: none;
    display: flex;
    gap: 20px;
    align-items: flex-start;
    padding: 16px;
    border: 1px solid var(--line);
    border-radius: 10px;
    background: #fff;
    box-shadow: 0 0 0 1px var(--line);
  }
  .ring {
    border-color: var(--blue);
    box-shadow: 0 0 0 1px var(--blue);
  }
  .tick {
    width: 20px;
    min-height: 48px;
    flex: none;
    display: flex;
    align-items: center;
  }
  .tick input {
    width: 20px;
    height: 20px;
    margin: 0;
    accent-color: var(--blue);
  }
  .who {
    width: 206px;
    flex: none;
    display: flex;
    gap: 12px;
  }
  .who > div {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  h2 {
    font-size: 16px;
  }
  .small {
    font-size: 13px;
    color: var(--sub);
  }
  .note {
    font-size: 13px;
    font-weight: 500;
    color: var(--sub);
  }
  .note.warn {
    color: var(--warn);
  }
  .note.ok {
    color: var(--ok);
  }
  .sound {
    flex: 0 1 380px; /* gives room to the sample in a small window */
    min-width: 0;
    font-size: 14px;
    overflow-wrap: anywhere;
  }
  .says {
    flex: 1 0 260px;
    min-width: 0;
  }
  p {
    margin: 0;
  }
  .clamp {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 3;
    line-clamp: 3;
    overflow: hidden;
  }
  .sub-text {
    font-size: 14px;
    color: var(--sub);
  }
  .position {
    margin-top: 10px;
  }
  article :global(.edit) {
    flex: none;
    width: 96px;
    padding: 0 12px;
  }
  @container (max-width: 620px) {
    article {
      flex-wrap: wrap;
    }
    .says {
      flex-basis: 100%;
      order: 1;
    }
    article :global(.edit) {
      margin-left: auto;
    }
  }
</style>
