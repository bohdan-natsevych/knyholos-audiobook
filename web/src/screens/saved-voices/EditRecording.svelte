<!-- The name of a recording and what it says. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { send } from '../../lib/api/client'
  import { library, type Saved } from '../../lib/state/library.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'

  let { entry, onclose }: { entry: Saved; onclose(): void } = $props()

  let name = $state(untrack(() => entry.name))
  let text = $state(untrack(() => entry.text ?? ''))
  let busy = $state(false)
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')

  async function save() {
    busy = true
    try {
      await send('PUT', `/api/clone_voices/${encodeURIComponent(entry.id)}`, { name: name.trim(), sample_text: text.trim() || null })
    } catch (error) {
      notices.failed(error)
      return
    } finally {
      busy = false
    }
    await library.refresh().catch(() => {}) // saved
    onclose()
  }
</script>

<Card class="own-recording" aria-label="Your recording">
  <h2>Your recording</h2>
  <div>
    <label for="recording-name">Name</label>
    <input id="recording-name" type="text" bind:value={name} />
  </div>
  <div>
    <label for="recording-text">What it says, word for word</label>
    <textarea id="recording-text" rows="5" class="book-type" {lang} placeholder="What the recording says" bind:value={text}></textarea>
  </div>
  <div class="buttons">
    <Button class="grow" onclick={onclose}>Cancel</Button>
    <Button kind="primary" class="grow" disabled={!name.trim() || busy} onclick={() => void save()}>Save changes</Button>
  </div>
</Card>

<style>
  :global(.own-recording) {
    flex: 0 1 440px; /* both columns give way in a small window */
    min-width: 360px;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 20px;
  }
  label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  input,
  textarea {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
  }
  textarea {
    resize: vertical;
  }
  .buttons {
    display: flex;
    gap: 8px;
  }
  .buttons :global(.grow) {
    flex: 1;
  }
</style>
