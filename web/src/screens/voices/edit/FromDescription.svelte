<!-- How the voice should sound and what its sample says. -->
<script lang="ts">
  import type { Row } from '../../../lib/logic/voiceRows'
  import { settings } from '../../../lib/state/settings.svelte'
  import { voiceDraft } from '../../../lib/state/voiceDraft.svelte'
  import Button from '../../../lib/ui/Button.svelte'

  let { row }: { row: Row } = $props()

  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
  const byModel = $derived(row.voice.description?.by_model)
  const differs = $derived(
    !!byModel && (voiceDraft.description !== byModel.description || voiceDraft.sample !== byModel.ref_text),
  )

  function restore() {
    if (!byModel) return
    voiceDraft.description = byModel.description
    voiceDraft.sample = byModel.ref_text
    void voiceDraft.flush()
  }
</script>

<div>
  <label for="voice-description">Description</label>
  <textarea id="voice-description" rows="7" bind:value={voiceDraft.description} oninput={() => voiceDraft.typed()}></textarea>
  <div class="under">
    {#if !voiceDraft.description.trim()}<span class="missing">Write something here.</span>{/if}
    {#if differs}<Button kind="link" class="restore" onclick={restore}>Restore the model's text</Button>{/if}
  </div>
</div>
<div>
  <label for="voice-sample">Sample it reads</label>
  <textarea id="voice-sample" rows="5" class="book-type" {lang} bind:value={voiceDraft.sample} oninput={() => voiceDraft.typed()}
  ></textarea>
  {#if !voiceDraft.sample.trim()}<div class="under"><span class="missing">Write something here.</span></div>{/if}
  <div class="help">Calm speech works best: the recording copies its tone.</div>
</div>

<style>
  label {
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
    font-size: 14px;
    resize: vertical;
  }
  textarea.book-type {
    font-size: 16px;
  }
  .under {
    display: flex;
    gap: 12px;
    font-size: 13px;
  }
  .missing {
    color: var(--warn);
  }
  .under :global(.restore) {
    margin-left: auto;
    font-size: 13px;
    padding: 0;
  }
  .help {
    margin-top: 4px;
    font-size: 13px;
    color: var(--sub);
  }
</style>
