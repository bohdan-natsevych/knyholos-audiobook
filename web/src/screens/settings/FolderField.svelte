<!-- The folder of the finished files. Without one of the user it is the one of the app. -->
<script lang="ts">
  import { onDestroy } from 'svelte'
  import { SettingDraft } from '../../lib/settings/draft.svelte'
  import type { Setting } from '../../lib/settings/list'
  import { files } from '../../lib/state/files.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Row from './Row.svelte'

  let { setting }: { setting: Setting } = $props()

  const draft = new SettingDraft(() => setting)
  let input = $state<HTMLInputElement>()
  let typing = $state(false)

  async function save() {
    typing = false
    await draft.save()
  }
  onDestroy(() => void draft.save())
</script>

<Row {setting} {draft} wide>
  {#snippet children(attributes)}
    <span class="line">
      <input
        {...attributes}
        bind:this={input}
        type="text"
        spellcheck="false"
        value={draft.text || (typing ? '' : (files.reply?.folder ?? ''))}
        oninput={event => {
          typing = true
          draft.type(event.currentTarget.value)
        }}
        onblur={save}
        onkeydown={event => event.key === 'Enter' && void save()}
      />
      <Button onclick={() => input?.select()}>Change</Button>
      {#if files.reply?.can_open_folder}<Button icon="folder" onclick={() => files.openFolder()}>Open folder</Button>{/if}
    </span>
  {/snippet}
</Row>

<style>
  .line {
    display: flex;
    gap: 8px;
  }
  input {
    min-width: 0;
    flex: 1;
  }
</style>
