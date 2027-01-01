<!-- Design a voice from a description, or change a designed one. -->
<script lang="ts">
  import { planNote, waits } from '../../lib/logic/work'
  import { designer, PREVIEW } from '../../lib/state/designer.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import Take from '../voices/edit/Take.svelte'

  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
  const wait = $derived(jobs.shown ? waits(jobs.shown) : undefined)
  const note = $derived(wait ?? planNote(models.planOf('create'), models.reply?.models ?? []))
  const named = $derived(!!designer.name.trim() && !!designer.sample.trim())
  const track = $derived(
    designer.preview ? { key: PREVIEW, src: designer.preview.url, length: designer.preview.seconds } : null,
  )
</script>

<Card class="design" aria-label="Design a voice">
  <div class="top">
    <h2>Design a voice</h2>
    {#if designer.editing}
      <button type="button" class="close" aria-label="Close" onclick={() => designer.clear()}><Icon name="close" /></button>
    {/if}
  </div>
  <div>
    <label for="design-name">Name</label>
    <input id="design-name" type="text" bind:value={designer.name} />
  </div>
  <div>
    <label for="design-description">Description</label>
    <textarea id="design-description" rows="4" bind:value={designer.description}></textarea>
  </div>
  <div>
    <label for="design-sample">Sample it reads</label>
    <textarea id="design-sample" rows="4" class="book-type" {lang} bind:value={designer.sample}></textarea>
  </div>
  <Button
    icon="redo"
    disabled={!designer.description.trim() || !designer.sample.trim() || !!jobs.shown}
    title={wait}
    onclick={() => void designer.make()}>Make a sample</Button
  >
  <span class="small">{note}</span>
  {#if track}
    <Take {track} name="the new sample" title="New sample" />
    {#if designer.preview?.warning}<p class="warning" role="alert">{designer.preview.warning}</p>{/if}
  {/if}
  <div>
    <label for="design-speaker">Use for a speaker of this book</label>
    <select id="design-speaker" bind:value={designer.speaker}>
      <option value="">No one</option>
      {#each voices.list as row (row.label)}<option value={row.label}>{row.name}</option>{/each}
    </select>
  </div>
  <div class="buttons">
    <Button
      class="grow"
      disabled={!named || !(designer.preview || designer.editing) || designer.busy}
      onclick={() => void designer.saveNew()}>Save as new</Button
    >
    {#if designer.editing}
      <Button kind="primary" class="grow" disabled={!named || designer.busy} onclick={() => void designer.saveChanges()}
        >Save changes</Button
      >
    {/if}
  </div>
</Card>

<style>
  :global(.design) {
    flex: 0 1 440px; /* both columns give way in a small window */
    min-width: 360px;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 20px;
  }
  .top {
    display: flex;
    align-items: center;
  }
  .top h2 {
    flex: 1;
  }
  .close {
    width: 44px;
    height: 44px;
    margin: -10px -10px -10px 0;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--ink);
  }
  label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  input,
  textarea,
  select {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    background: #fff;
    font-size: 15px;
  }
  textarea {
    resize: vertical;
  }
  .small {
    margin-top: -8px;
    font-size: 13px;
    color: var(--sub);
  }
  .warning {
    margin: 0;
    font-size: 14px;
    color: #8a1c12;
  }
  .buttons {
    display: flex;
    gap: 8px;
  }
  .buttons :global(.grow) {
    flex: 1;
  }
</style>
