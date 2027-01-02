<!-- A number, a short text, a choice or a switch. -->
<script lang="ts">
  import { onDestroy } from 'svelte'
  import { SettingDraft } from '../../lib/settings/draft.svelte'
  import type { Setting } from '../../lib/settings/list'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Row from './Row.svelte'

  let { setting }: { setting: Setting } = $props()

  const draft = new SettingDraft(() => setting)
  const control = $derived(setting.control)
  const limits = $derived(settings.capabilities?.limits[setting.key])
  const fixed = $derived(!!settings.config && !!setting.fixed?.(settings.config))
  let shown = $state(false) // a key, in readable letters

  const save = () => void draft.save()
  const choose = (text: string) => {
    draft.type(text)
    save()
  }
  const typing = {
    oninput: (event: Event & { currentTarget: HTMLInputElement }) => draft.type(event.currentTarget.value),
    onblur: save,
    onkeydown: (event: KeyboardEvent) => event.key === 'Enter' && save(),
  }
  onDestroy(save)
</script>

<Row {setting} {draft}>
  {#snippet children(attributes)}
    {#if control.type === 'number'}
      <span class="line">
        <input
          {...attributes}
          class="number"
          type="number"
          min={limits?.min}
          max={limits?.max}
          step={control.step ?? 1}
          placeholder={control.placeholder}
          value={draft.text}
          {...typing}
        />
        {#if control.unit}<span class="sub">{control.unit}</span>{/if}
      </span>
    {:else if control.type === 'choice'}
      <select {...attributes} value={draft.text} onchange={event => choose(event.currentTarget.value)}>
        {#each draft.options as option (option.value)}<option value={String(option.value)}>{option.text}</option>{/each}
      </select>
    {:else if control.type === 'switch'}
      <span class="line">
        <input
          {...attributes}
          type="checkbox"
          checked={draft.text === 'true'}
          onchange={event => choose(String(event.currentTarget.checked))}
        />
        <span>{draft.text === 'true' ? 'On' : 'Off'}</span>
      </span>
    {:else if control.type === 'password'}
      <span class="line">
        <input {...attributes} type={shown ? 'text' : 'password'} autocomplete="off" spellcheck="false" value={draft.text} {...typing} />
        <Button kind="link" aria-pressed={shown} onclick={() => (shown = !shown)}>{shown ? 'Hide' : 'Show'}</Button>
      </span>
    {:else if control.type === 'text'}
      <input
        {...attributes}
        type="text"
        spellcheck="false"
        readonly={fixed}
        placeholder={control.placeholder}
        value={draft.text}
        {...typing}
      />
    {/if}
  {/snippet}
</Row>

<style>
  .line {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .number {
    max-width: 130px;
  }
  input[type='checkbox'] {
    width: 20px;
    height: 20px;
    margin: 0;
    accent-color: var(--blue);
  }
</style>
