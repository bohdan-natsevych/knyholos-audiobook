<!-- Which file is made. -->
<script lang="ts">
  import type { FileKind } from '../../lib/logic/finals'
  import { details } from '../../lib/state/details.svelte'
  import Card from '../../lib/ui/Card.svelte'

  const KINDS: { kind: FileKind; title: string; text: string }[] = [
    { kind: 'm4b', title: 'Audiobook (M4B)', text: 'One file with chapters and a cover, for audiobook players.' },
    { kind: 'mp3', title: 'Audio (MP3)', text: 'One file that plays everywhere. No chapters.' },
    { kind: 'audacity', title: 'Audacity tracks', text: 'A track for every speaker, to edit by hand.' },
  ]
</script>

<Card class="kinds">
  <h2>What do you need</h2>
  <div role="radiogroup" aria-label="What do you need">
    {#each KINDS as item (item.kind)}
      <label class={{ on: details.kind === item.kind }}>
        <input type="radio" name="kind" checked={details.kind === item.kind} onchange={() => (details.kind = item.kind)} />
        <span>
          <span class="title">{item.title}</span>
          <span class="text">{item.text}</span>
        </span>
      </label>
    {/each}
  </div>
</Card>

<style>
  :global(.kinds) {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 20px;
  }
  [role='radiogroup'] {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px;
  }
  label {
    display: flex;
    gap: 12px;
    padding: 14px;
    border: 1px solid #aeb9c6;
    border-radius: 10px;
    cursor: pointer;
  }
  .on {
    border-color: var(--blue);
    background: var(--tint);
  }
  input {
    width: 20px;
    height: 20px;
    margin: 0;
    flex: none;
    accent-color: var(--blue);
  }
  .title {
    display: block;
    font-size: 16px;
    font-weight: 600;
  }
  .text {
    display: block;
    font-size: 14px;
    color: var(--sub);
  }
</style>
