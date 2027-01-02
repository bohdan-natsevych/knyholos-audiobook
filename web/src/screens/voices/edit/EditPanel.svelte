<!-- The panel that edits exactly one voice. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { count } from '../../../lib/logic/numbers'
  import { changeQuestion } from '../../../lib/logic/voiceQuestions'
  import type { Row, Source } from '../../../lib/logic/voiceRows'
  import { notices } from '../../../lib/state/notices.svelte'
  import { questions } from '../../../lib/state/questions.svelte'
  import { route } from '../../../lib/state/route.svelte'
  import { voiceDraft } from '../../../lib/state/voiceDraft.svelte'
  import { voices } from '../../../lib/state/voices.svelte'
  import { voicesView } from '../../../lib/state/voicesView.svelte'
  import Button from '../../../lib/ui/Button.svelte'
  import Icon from '../../../lib/ui/Icon.svelte'
  import type { Change } from './change'
  import Fix from './Fix.svelte'
  import FromDescription from './FromDescription.svelte'
  import ReadyMade from './ReadyMade.svelte'
  import Recording from './Recording.svelte'
  import SameAs from './SameAs.svelte'
  import Saved from './Saved.svelte'
  import Versions from './Versions.svelte'

  let { row, onclose }: { row: Row; onclose(): void } = $props()

  const SOURCES: [Source, string][] = [
    ['description', 'From the description'],
    ['recording', 'My recording'],
    ['saved', 'Saved voice'],
    ['ready', 'Ready-made voice'],
    ['same', 'Same as another speaker'],
  ]
  // The settings of a voice that a press of "Use this voice" saves: what differs here is recorded again.
  const RENDERED = ['type', 'ref_audio', 'ref_text', 'voice', 'character_style', 'alias_of']

  let panel = $state<HTMLElement>()
  let change = $state<Change | null>(null)
  let refused = $state<string | null>(null) // why the voice was not saved

  const source = $derived(voiceDraft.source)
  const fix = $derived(voicesView.fix && !!row.voice.sample_check)

  $effect(() => {
    const now = row
    untrack(() => voiceDraft.follow(now))
  })
  // It opens at a press of the user, who goes on in it.
  $effect(() => {
    void row.label
    panel?.focus({ preventScroll: true })
  })
  // What was refused was about the source and the speaker before.
  $effect(() => {
    void source
    void row.label
    refused = null
  })

  async function pick(next: Source) {
    await voiceDraft.flush()
    voiceDraft.source = next
  }

  async function design() {
    await voiceDraft.flush()
    route.go('saved-voices')
  }

  async function use() {
    const chosen = change
    if (!chosen) return
    await voiceDraft.flush()
    const label = row.label
    const settings: Record<string, unknown> = { ...(row.voice.config.alias_of ? { alias_of: null } : {}), ...chosen.settings }
    const differs = RENDERED.some(key => key in settings && (settings[key] ?? '') !== (row.voice.config[key] ?? ''))
    if (differs && row.recorded && !(await questions.ask(changeQuestion([row.name], row.recorded)))) return
    refused = null
    if (!(await voices.save({ [label]: settings }, detail => (refused = detail)))) return
    await chosen.after?.().catch(error => notices.failed(error))
  }
</script>

<aside bind:this={panel} tabindex="-1" aria-label="Edit voice">
  <header>
    <div>
      <h2>{row.name}</h2>
      <div class="small">{count(row.lines, 'line')}</div>
    </div>
    <button type="button" class="close" aria-label="Close" onclick={onclose}><Icon name="close" /></button>
  </header>
  {#if fix}
    {#key row.label}<Fix {row} />{/key}
  {:else}
    <div class="body">
      <div>
        <div class="label">Where the voice comes from</div>
        <div class="sources">
          {#each SOURCES as [id, name] (id)}
            <button type="button" aria-pressed={source === id} onclick={() => void pick(id)}>{name}</button>
          {/each}
        </div>
      </div>
      {#key row.label}
        {#if source === 'description'}<FromDescription {row} />
        {:else if source === 'recording'}<Recording {row} bind:change onrefused={detail => (refused = detail)} />
        {:else if source === 'saved'}<Saved {row} bind:change />
        {:else if source === 'ready'}<ReadyMade {row} bind:change />
        {:else}<SameAs {row} bind:change />{/if}
      {/key}
      {#if refused}<p class="refused" role="alert">{refused}</p>{/if}
    </div>
    {#if source === 'description'}
      <Versions {row} {onclose} onrefused={detail => (refused = detail)} />
    {:else}
      <div class="pin">
        <Button kind="primary" disabled={!change} onclick={() => void use()}>Use this voice</Button>
        {#if source === 'saved'}<Button onclick={() => void design()}>Design a new voice</Button>{/if}
      </div>
    {/if}
  {/if}
</aside>

<style>
  aside {
    width: 440px;
    flex: none;
    min-height: 0;
    display: flex;
    flex-direction: column;
    border-left: 1px solid var(--line);
    background: #fff;
  }
  aside:focus-visible {
    outline-offset: -3px;
  }
  header {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px 24px 10px;
    border-bottom: 1px solid var(--line);
  }
  header > div {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  h2 {
    font-size: 19px;
    font-weight: 700;
  }
  .small {
    font-size: 13px;
    color: var(--sub);
  }
  .close {
    width: 44px;
    height: 44px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--ink);
  }
  .body {
    flex: 1;
    min-height: 0;
    overflow: auto;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 14px 24px;
  }
  .label {
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  .sources {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }
  .sources button {
    min-height: 44px;
    padding: 0 10px;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
    background: #fff;
    color: var(--ink);
    font-size: 14px;
    font-weight: 500;
  }
  .sources button[aria-pressed='true'] {
    border-color: var(--blue);
    background: var(--tint);
  }
  .refused {
    margin: 0;
    padding: 10px 12px;
    border-radius: 8px;
    background: #fbe3e1;
    color: #8a1c12;
    font-size: 14px;
  }
  .pin {
    flex: none;
    display: flex;
    gap: 8px;
    padding: 12px 24px;
    border-top: 1px solid var(--line);
  }
</style>
