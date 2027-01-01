<!-- How the voice should sound and what its sample says. -->
<script lang="ts">
  import { settings } from '../../../lib/state/settings.svelte'
  import { voiceDraft } from '../../../lib/state/voiceDraft.svelte'

  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
</script>

<div>
  <label for="voice-description">Description</label>
  <textarea id="voice-description" rows="7" bind:value={voiceDraft.description}></textarea>
</div>
<div>
  <label for="voice-sample">Sample it reads</label>
  <textarea id="voice-sample" rows="5" class="book-type" {lang} bind:value={voiceDraft.sample}></textarea>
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
</style>
