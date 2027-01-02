<!-- The voices that every book can use, and where a new one is designed. -->
<script lang="ts">
  import { onDestroy, onMount } from 'svelte'
  import { send } from '../../lib/api/client'
  import { clipUrl } from '../../lib/logic/clips'
  import { clock } from '../../lib/logic/numbers'
  import { deleteSavedQuestion } from '../../lib/logic/voiceQuestions'
  import { designer } from '../../lib/state/designer.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { library, originText, savedName, savedSound, type Saved } from '../../lib/state/library.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import PlayButton from '../../lib/voices/PlayButton.svelte'
  import DesignVoice from './DesignVoice.svelte'
  import EditRecording from './EditRecording.svelte'

  let recording = $state<string | null>(null) // the id of the recording that is edited
  let uploading = $state(false)

  const edited = $derived(library.entries.find(e => e.kind === 'recording' && e.id === recording))

  const refresh = () => void library.refresh().catch(error => notices.failed(error))
  onMount(refresh)
  // Making voices adds to the library of designed voices.
  onDestroy(jobs.whenEnded(() => refresh()))

  const track = (entry: Saved) => {
    const src = clipUrl(entry.clip)
    return src ? { key: savedSound(entry), src, length: entry.seconds ?? 0 } : null
  }
  const origin = (entry: Saved) =>
    entry.seconds === null ? originText(entry) : `${originText(entry)}, ${clock(entry.seconds)}`

  function edit(entry: Saved) {
    if (entry.kind === 'recording') recording = entry.id
    else {
      recording = null
      designer.edit(entry)
    }
  }

  async function remove(entry: Saved) {
    if (!(await questions.ask(deleteSavedQuestion(savedName(entry))))) return
    if (!(await library.remove(entry))) return
    if (entry.kind === 'designed' && designer.editing === entry.id) designer.clear()
    if (entry.kind === 'recording' && recording === entry.id) recording = null
  }

  async function add(event: Event & { currentTarget: HTMLInputElement }) {
    const input = event.currentTarget
    const file = input.files?.[0]
    input.value = '' // the same file can be chosen again
    if (!file || uploading) return
    uploading = true
    const data = new FormData()
    data.append('file', file)
    try {
      const reply = await send<{ voice_id: string }>('POST', '/api/clone_voices/upload', data)
      await library.refresh()
      recording = reply.voice_id
    } catch (error) {
      notices.failed(error)
    } finally {
      uploading = false
    }
  }
</script>

<div class="library">
  <header>
    <div>
      <h1>Saved voices</h1>
      <p class="lead">Voices you can use in any book.</p>
    </div>
    <label class="add">
      <Icon name="plus" />{uploading ? 'Loading' : 'Add a recording'}
      <input type="file" accept=".wav,.mp3,.flac,.ogg" disabled={uploading} onchange={add} />
    </label>
  </header>
  <div class="columns">
    <Card class="list">
      <ul>
        {#each library.entries as entry (savedSound(entry))}
          <li aria-label={savedName(entry)}>
            <PlayButton track={track(entry)} name={savedName(entry)} tone="tint" />
            <div class="what">
              <div class="name">{savedName(entry)} <span class="origin">{origin(entry)}</span></div>
              <div class="description">{entry.description ?? ''}</div>
            </div>
            <Button icon="pencil" aria-label="Edit {savedName(entry)}" onclick={() => edit(entry)}>Edit</Button>
            <button type="button" class="trash" aria-label="Delete {savedName(entry)}" title="Delete {savedName(entry)}" onclick={() => void remove(entry)}>
              <Icon name="trash" />
            </button>
          </li>
        {/each}
      </ul>
    </Card>
    {#if edited}
      {#key edited.id}<EditRecording entry={edited} onclose={() => (recording = null)} />{/key}
    {:else}
      <DesignVoice />
    {/if}
  </div>
</div>

<style>
  .library {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px 32px 0;
  }
  header {
    display: flex;
    align-items: flex-start;
    gap: 12px;
  }
  header > div {
    flex: 1;
    min-width: 0;
  }
  .add {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 16px;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
    background: #fff;
    font-weight: 500;
    cursor: pointer;
  }
  .add:focus-within {
    outline: 3px solid #7c9bf2;
    outline-offset: 2px;
  }
  .add input {
    position: absolute;
    width: 1px;
    height: 1px;
    opacity: 0;
  }
  .columns {
    flex: 1;
    min-height: 0;
    display: flex;
    gap: 24px;
    align-items: flex-start;
    overflow: auto;
    padding-bottom: 20px;
  }
  .columns :global(.list) {
    flex: 1 1 440px;
    min-width: 0;
    overflow: hidden;
  }
  ul {
    margin: 0;
    padding: 0;
    list-style: none;
  }
  li {
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--line);
  }
  li:last-child {
    border-bottom: 0;
  }
  .what {
    flex: 1;
    min-width: 0;
  }
  .name {
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .origin {
    font-size: 13px;
    font-weight: 400;
    color: var(--sub);
  }
  .description {
    font-size: 14px;
    color: var(--sub);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .trash {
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
</style>
