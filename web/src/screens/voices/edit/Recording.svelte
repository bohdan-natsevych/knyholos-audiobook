<!-- A recording of the user as the voice. -->
<script lang="ts">
  import { onMount, untrack } from 'svelte'
  import { send } from '../../../lib/api/client'
  import { clipUrl } from '../../../lib/logic/clips'
  import { deleteSavedQuestion } from '../../../lib/logic/voiceQuestions'
  import type { Row } from '../../../lib/logic/voiceRows'
  import { library } from '../../../lib/state/library.svelte'
  import { player } from '../../../lib/state/player.svelte'
  import { questions } from '../../../lib/state/questions.svelte'
  import Icon from '../../../lib/ui/Icon.svelte'
  import type { Change } from './change'
  import Take from './Take.svelte'

  let {
    row,
    change = $bindable(null),
    onrefused,
  }: { row: Row; change?: Change | null; onrefused(detail: string): void } = $props()

  // The recording that the speaker has.
  const own = untrack(() => (row.source === 'recording' ? (row.voice.config.ref_audio ?? '') : ''))
  let clip = $state(clipUrl(own) ? own : '')
  let path = $state(clipUrl(own) ? '' : own)
  let text = $state(untrack(() => (own ? (row.voice.config.ref_text ?? '') : '')))
  let uploaded = $state<{ id: string; name: string } | null>(null)
  let uploading = $state(false)

  const entry = $derived(library.entries.find(e => e.kind === 'recording' && e.clip === clip))
  const known = $derived(uploaded ?? entry ?? null)
  const track = $derived.by(() => {
    const src = clip && clipUrl(clip)
    return src ? { key: `recording:${row.label}`, src, length: entry?.seconds ?? 0 } : null
  })
  const key = $derived(`recording:${row.label}`)

  $effect(() => {
    const reference = path.trim() || clip
    const words = text.trim()
    const recording = path.trim() ? null : known
    change =
      reference && words
        ? {
            settings: { type: 'clone', ref_audio: reference, ref_text: words },
            after: recording
              ? () => send('PUT', `/api/clone_voices/${encodeURIComponent(recording.id)}`, { name: recording.name, sample_text: words })
              : undefined,
          }
        : null
    return () => (change = null)
  })

  onMount(() => void library.refresh().catch(() => {})) // for the name and the length of the recording

  const refused = (error: unknown) => onrefused(error instanceof Error ? error.message : String(error))

  async function upload(event: Event & { currentTarget: HTMLInputElement }) {
    const input = event.currentTarget
    const file = input.files?.[0]
    input.value = '' // the same file can be chosen again
    if (!file || uploading) return
    uploading = true
    const data = new FormData()
    data.append('file', file)
    try {
      const reply = await send<{ voice_id: string; filename: string }>('POST', '/api/clone_voices/upload', data)
      player.forget(key)
      uploaded = { id: reply.voice_id, name: file.name.replace(/\.[^.]*$/, '') }
      clip = `clone_voices/${reply.filename}`
      path = text = ''
      await library.refresh().catch(() => {})
    } catch (error) {
      refused(error)
    } finally {
      uploading = false
    }
  }

  async function remove() {
    const recording = known
    if (!recording || !(await questions.ask(deleteSavedQuestion(recording.name)))) return
    try {
      await send('DELETE', `/api/clone_voices/${encodeURIComponent(recording.id)}`)
    } catch (error) {
      return refused(error)
    }
    player.forget(key)
    uploaded = null
    clip = text = ''
    await library.refresh().catch(() => {})
  }
</script>

<div>
  <div class="label">Your recording</div>
  <div class="choose">
    <label class="file">
      <Icon name="folder" />{uploading ? 'Loading' : 'Choose a file'}
      <input type="file" accept=".wav,.mp3,.flac,.ogg" disabled={uploading} onchange={upload} />
    </label>
    <input
      type="text"
      class="field"
      aria-label="Path of a file on this PC"
      placeholder="or the path of a file on this PC"
      bind:value={path}
    />
  </div>
  <div class="help">One person, calm speech, 30 seconds at most. WAV, MP3, FLAC or OGG.</div>
</div>
{#if track && !path.trim()}
  <Take {track} name="the recording" title={known?.name ?? clip.split('/').pop()!}>
    {#if known}
      <button type="button" class="trash" aria-label="Delete the recording" title="Delete the recording" onclick={() => void remove()}>
        <Icon name="trash" />
      </button>
    {/if}
  </Take>
{/if}
<div>
  <label class="label" for="recording-words">What it says, word for word</label>
  <textarea id="recording-words" rows="4" placeholder="What the recording says" bind:value={text}></textarea>
</div>

<style>
  .label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  .choose {
    display: flex;
    gap: 8px;
  }
  .file {
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 12px;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
    font-weight: 500;
    cursor: pointer;
  }
  .file:focus-within {
    outline: 3px solid #7c9bf2;
    outline-offset: 2px;
  }
  /* The label opens the file dialog; the input stays for the keyboard and the screen reader. */
  .file input {
    position: absolute;
    width: 1px;
    height: 1px;
    opacity: 0;
  }
  .field,
  textarea {
    width: 100%;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
  }
  .field {
    flex: 1;
    min-width: 0;
    min-height: 44px;
    padding: 10px;
    font-size: 14px;
  }
  textarea {
    resize: vertical;
  }
  .help {
    margin-top: 4px;
    font-size: 13px;
    color: var(--sub);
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
