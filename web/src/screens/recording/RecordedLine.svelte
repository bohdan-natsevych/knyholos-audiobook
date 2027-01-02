<!-- One line on the Recording screen: its sound, its speaker, its text and how its recording is. -->
<script lang="ts">
  import type { Line } from '../../lib/api/types'
  import LineEditor from '../../lib/lines/LineEditor.svelte'
  import SpeakerSelect from '../../lib/lines/SpeakerSelect.svelte'
  import { STATE_TEXT, stateOf } from '../../lib/logic/lineState'
  import { num } from '../../lib/logic/numbers'
  import { lines } from '../../lib/state/lines.svelte'
  import { trackOfLine } from '../../lib/state/playLines.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import PlayButton from '../../lib/voices/PlayButton.svelte'
  import LineCheck from './LineCheck.svelte'

  let {
    line,
    marked,
    playing,
    locked,
    recordWait,
    onrecord,
  }: {
    line: Line
    marked: boolean
    playing: boolean
    locked: string | undefined // why the line cannot be changed now
    recordWait: string | undefined // why it cannot be recorded now
    onrecord(): void
  } = $props()

  const number = $derived(lines.numberOf(line.uid))
  const state = $derived(stateOf(line))
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
</script>

<div class={['line', { marked, playing }]} data-uid={line.uid}>
  <PlayButton track={trackOfLine(line)} name="line {number}" tone="tint" />
  <div class="who">
    <SpeakerSelect {line} disabled={!!locked} title={locked} />
    <span class="number">Line {num(number)}</span>
  </div>
  <div class="what">
    <p class="book-type" {lang}>{line.text}</p>
    {#if line.spoken}<p class="note">Spoken: <span {lang}>{line.spoken}</span></p>{/if}
    <p class="note">{line.instruct}</p>
    <LineCheck {line} {recordWait} {onrecord} />
    {#if lines.drafts.has(line.uid) && !locked}
      <LineEditor {line} more={{ text: 'Save and record', press: onrecord, disabled: !!recordWait, title: recordWait }} />
    {/if}
  </div>
  <span class={['state', state]}>{STATE_TEXT[state]}</span>
  <button
    type="button"
    class="pencil"
    aria-label="Edit line {number}"
    title={locked ?? `Edit line ${number}`}
    disabled={!!locked}
    onclick={() => lines.edit(line.uid)}
  >
    <Icon name="pencil" />
  </button>
</div>

<style>
  .line {
    display: flex;
    gap: 16px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--line);
  }
  .marked {
    background: #fff9e6;
  }
  .playing {
    background: #fff6d6;
  }
  .who {
    width: 156px;
    flex: none;
  }
  .number {
    display: block;
    margin-top: 2px;
    font-size: 13px;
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
  .state {
    width: 92px;
    flex: none;
    padding-top: 4px;
    text-align: right;
    font-size: 13px;
    font-weight: 500;
    color: var(--sub);
  }
  .check,
  .recording,
  .checking {
    color: var(--warn);
  }
  .passed {
    color: var(--ok);
  }
  .error {
    color: #8a1c12;
  }
  .pencil {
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
  .pencil:disabled {
    color: #8794a5;
  }
</style>
