<!-- A voice of the libraries as the voice of the speaker. -->
<script lang="ts">
  import { onMount, untrack } from 'svelte'
  import { send } from '../../../lib/api/client'
  import { clipUrl } from '../../../lib/logic/clips'
  import type { Row } from '../../../lib/logic/voiceRows'
  import { library, originText, savedName, savedSound, type Saved } from '../../../lib/state/library.svelte'
  import type { Change } from './change'
  import Take from './Take.svelte'

  let { row, change = $bindable(null) }: { row: Row; change?: Change | null } = $props()

  const own = untrack(() => row.voice.config.ref_audio)
  let picked = $state<string | null>(null)
  let words = $state('')

  const selected = $derived(
    library.entries.find(e => (picked ? savedSound(e) === picked : e.clip === own)),
  )

  $effect(() => {
    const entry = selected
    const text = entry?.text ?? words.trim()
    change =
      entry && text
        ? {
            settings: { type: 'clone', ref_audio: entry.clip, ref_text: text, description: entry.description ?? '' },
            // A recording keeps the words that were written for it.
            after:
              entry.kind === 'recording' && !entry.text
                ? () => send('PUT', `/api/clone_voices/${encodeURIComponent(entry.id)}`, { name: entry.name, sample_text: text })
                : undefined,
          }
        : null
    return () => (change = null)
  })

  onMount(() => void library.refresh().catch(() => {}))

  const track = (entry: Saved) => {
    const src = clipUrl(entry.clip)
    return src ? { key: savedSound(entry), src, length: entry.seconds ?? 0, clip: entry.clip } : null
  }

  function pick(entry: Saved) {
    picked = savedSound(entry)
    words = ''
  }
</script>

<div class="list">
  {#each library.entries as entry (savedSound(entry))}
    <Take track={track(entry)} name={savedName(entry)} title={savedName(entry)} note={originText(entry)}>
      <label class="use">
        <input
          type="radio"
          name="saved-voice"
          aria-label="Use {savedName(entry)}"
          checked={selected === entry}
          onchange={() => pick(entry)}
        />Use
      </label>
    </Take>
  {/each}
</div>
{#if selected && !selected.text}
  <div>
    <label class="label" for="saved-words">What it says, word for word</label>
    <textarea id="saved-words" rows="4" placeholder="What the recording says" bind:value={words}></textarea>
  </div>
{/if}

<style>
  .list {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .use {
    display: inline-flex;
    align-items: center;
    gap: 10px;
  }
  .use input {
    width: 20px;
    height: 20px;
    margin: 0;
    accent-color: var(--blue);
  }
  .label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  textarea {
    width: 100%;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
    resize: vertical;
  }
</style>
