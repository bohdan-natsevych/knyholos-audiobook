<!-- A sample that was heard differently: the try to use, and what it really says. -->
<script lang="ts">
  import { clipUrl } from '../../../lib/logic/clips'
  import type { Row } from '../../../lib/logic/voiceRows'
  import { jobs } from '../../../lib/state/jobs.svelte'
  import { voiceDraft } from '../../../lib/state/voiceDraft.svelte'
  import { voices } from '../../../lib/state/voices.svelte'
  import { voicesView } from '../../../lib/state/voicesView.svelte'
  import Button from '../../../lib/ui/Button.svelte'
  import Words from '../../../lib/voices/Words.svelte'
  import Take from './Take.svelte'

  let { row }: { row: Row } = $props()

  let picked = $state(0) // the best first
  let says = $state<'script' | 'heard'>('script')
  const takes = $derived(row.voice.sample_check?.takes ?? [])
  const take = $derived(takes[picked] ?? takes[0])

  const track = (index: number) => {
    const { audio, seconds } = takes[index]!
    const src = clipUrl(audio)
    return src ? { key: `take:${index}:${row.label}`, src, length: seconds ?? 0 } : null
  }

  async function use() {
    if (await voices.settle(row.label, picked, says)) voicesView.fix = false
  }

  async function remake() {
    voiceDraft.source = 'description'
    voicesView.fix = false
    await voices.create([row.label])
  }
</script>

<div class="body">
  <div class="intro">Listen and choose the try to use.</div>
  {#each takes as one, i (one.audio)}
    <Take track={track(i)} name="try {i + 1} of {row.name}" title="Try {i + 1}" note="{Math.round(one.match * 100)}% match">
      <label class="use"><input type="radio" name="try" value={i} aria-label="Use try {i + 1}" bind:group={picked} />Use</label>
    </Take>
  {/each}
  {#if take}
    <div>
      <div class="label">What this try really says</div>
      <div class="choices">
        <div class={['choice', { on: says === 'script' }]}>
          <label><input type="radio" name="says" value="script" bind:group={says} />The sample text</label>
          <Words words={take.said} />
        </div>
        <div class={['choice', { on: says === 'heard' }]}>
          <label><input type="radio" name="says" value="heard" bind:group={says} />What was heard</label>
          <Words words={take.heard} />
        </div>
      </div>
    </div>
  {/if}
</div>
<div class="pin">
  <Button class="grow" icon="redo" disabled={!!jobs.shown} onclick={() => void remake()}>Make a new version</Button>
  <Button kind="primary" onclick={() => void use()}>Use this</Button>
</div>

<style>
  .body {
    flex: 1;
    min-height: 0;
    overflow: auto;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 14px 24px;
  }
  .intro {
    font-size: 14px;
  }
  .label {
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  .choices {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .choice {
    padding: 12px;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
  }
  .choice.on {
    border-color: var(--blue);
    background: var(--tint);
  }
  .choice label {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 6px;
    font-weight: 600;
  }
  .choice :global(p) {
    margin-left: 30px;
  }
  .use {
    display: inline-flex;
    align-items: center;
    gap: 10px;
  }
  input {
    width: 20px;
    height: 20px;
    margin: 0;
    accent-color: var(--blue);
  }
  .pin {
    flex: none;
    display: flex;
    gap: 8px;
    padding: 12px 24px;
    border-top: 1px solid var(--line);
  }
  .pin :global(.grow) {
    flex: 1;
  }
</style>
