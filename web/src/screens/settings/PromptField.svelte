<!-- A long text. A prompt can go back to the one that Knyholos comes with. -->
<script lang="ts">
  import { onDestroy } from 'svelte'
  import { SettingDraft } from '../../lib/settings/draft.svelte'
  import type { Setting } from '../../lib/settings/list'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Row from './Row.svelte'

  let { setting }: { setting: Setting } = $props()

  const draft = new SettingDraft(() => setting)
  const control = $derived(setting.control as { rows?: number; placeholder?: string })
  const plain = (text: string) => text.replaceAll('\r\n', '\n').trim()
  const original = $derived(settings.prompts[setting.key.split('.')[1]!])
  const own = $derived(original !== undefined && plain(draft.text) !== plain(original))

  const save = () => void draft.save()
  // An empty prompt is the one that Knyholos comes with.
  function back() {
    draft.type('')
    save()
  }
  onDestroy(save)
</script>

<Row {setting} {draft} below>
  {#snippet beside()}
    {#if setting.control.type === 'prompt' && own}<Button kind="link" onclick={back}>Back to the default</Button>{/if}
  {/snippet}
  {#snippet children(attributes)}
    <textarea
      {...attributes}
      rows={control.rows}
      placeholder={control.placeholder}
      value={draft.text}
      oninput={event => draft.type(event.currentTarget.value)}
      onblur={save}
    ></textarea>
  {/snippet}
</Row>

<style>
  textarea {
    display: block;
    font-size: 14px !important;
    line-height: 1.45;
    resize: vertical;
  }
</style>
