<!-- One line of the finished script, with what it is asked and its editor. -->
<script lang="ts">
  import type { Line } from '../../lib/api/types'
  import LineEditor from '../../lib/lines/LineEditor.svelte'
  import SpeakerSelect from '../../lib/lines/SpeakerSelect.svelte'
  import { displayName, inkOf } from '../../lib/logic/names'
  import { lines } from '../../lib/state/lines.svelte'
  import { scriptChecks } from '../../lib/state/scriptChecks.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import LineQuestion from './LineQuestion.svelte'

  let { line, controls, marked }: { line: Line; controls: boolean; marked: boolean } = $props()

  const number = $derived(lines.numberOf(line.uid))
  const before = $derived(scriptChecks.changed[line.uid])
  const editing = $derived(controls && lines.drafts.has(line.uid))
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
</script>

<div class={['line', { marked }]} data-uid={line.uid} data-marked={marked ? 'yes' : 'no'}>
  <div class="who">
    {#if controls}
      <SpeakerSelect {line} />
    {:else}
      <span class="name" style:color={inkOf(line.speaker, lines.labels)}>{displayName(line.speaker)}</span>
    {/if}
    <span class="number">Line {number}</span>
  </div>
  <div class="what">
    <p class="book-type" {lang}>{line.text}</p>
    {#if line.spoken}<p class="note">Spoken: <span {lang}>{line.spoken}</span></p>{/if}
    <p class="note">{line.instruct}</p>
    {#if line.heading}<p class="note">Chapter title</p>{/if}
    {#if line.scene_break_after}<p class="note">Scene break after this line</p>{/if}
    {#if before}<p class="changed">The check changed this speaker. Before: {displayName(before)}.</p>{/if}
    {#if !line.has_word}<p class="note">Not spoken</p>{/if}
    {#if controls}
      {#each scriptChecks.of(line.uid) as check (check.id)}<LineQuestion {check} {line} />{/each}
    {/if}
    {#if editing}<LineEditor {line} />{/if}
  </div>
  {#if controls}
    <button type="button" class="pencil" aria-label="Edit line {number}" title="Edit line {number}" onclick={() => lines.edit(line.uid)}>
      <Icon name="pencil" />
    </button>
  {/if}
</div>

<style>
  .line {
    display: flex;
    gap: 20px;
    padding: 12px 24px;
    border-bottom: 1px solid var(--line);
  }
  .marked {
    background: #fff9e6;
  }
  .who {
    width: 148px;
    flex: none;
  }
  .name {
    display: block;
    font-size: 14px;
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .number {
    display: block;
    margin-top: 2px;
    font-size: 12px;
    color: var(--sub);
  }
  .what {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  p {
    margin: 0;
  }
  .note {
    margin-top: 2px;
    font-size: 13px;
    color: var(--sub);
  }
  .changed {
    margin-top: 6px;
    font-size: 14px;
    color: var(--ok);
  }
  .pencil {
    width: 40px;
    height: 40px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--sub);
  }
</style>
