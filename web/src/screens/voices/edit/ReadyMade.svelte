<!-- A ready-made voice with a style. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { presetName, type Row } from '../../../lib/logic/voiceRows'
  import { models } from '../../../lib/state/models.svelte'
  import { settings } from '../../../lib/state/settings.svelte'
  import type { Change } from './change'

  let { row, change = $bindable(null) }: { row: Row; change?: Change | null } = $props()

  const own = untrack(() => (row.voice.config.type === 'custom' ? row.voice.config : null))
  let picked = $state(own?.voice ?? '')
  let style = $state(own?.character_style ?? '')

  const presets = $derived(settings.capabilities?.preset_voices ?? [])
  const voice = $derived(picked || presets[0] || '')
  const inside = $derived(!!models.reply?.models.some(model => model.id === 'inside' && model.state === 'closed'))

  $effect(() => {
    change = voice ? { settings: { type: 'custom', voice, character_style: style } } : null
    return () => (change = null)
  })
</script>

<div>
  <label for="ready-voice">Voice</label>
  <select id="ready-voice" value={voice} onchange={event => (picked = event.currentTarget.value)}>
    {#each presets as preset (preset)}<option value={preset}>{presetName(preset)}</option>{/each}
  </select>
</div>
<div>
  <label for="ready-style">Style</label>
  <input
    id="ready-style"
    type="text"
    placeholder="e.g. refined aristocratic tone, heavy Scottish accent"
    bind:value={style}
  />
</div>
{#if inside}<p class="sub-note">Recorded with the models inside Knyholos.</p>{/if}

<style>
  label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  select,
  input {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    background: #fff;
    font-size: 15px;
  }
  .sub-note {
    margin: 0;
    font-size: 13px;
    color: var(--sub);
  }
</style>
