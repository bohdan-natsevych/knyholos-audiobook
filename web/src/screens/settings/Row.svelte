<!-- A setting: its words, its control, and how the last save of it went. -->
<script lang="ts">
  import type { Snippet } from 'svelte'
  import type { Setting } from '../../lib/settings/list'
  import type { SettingDraft } from '../../lib/settings/draft.svelte'

  let {
    setting,
    draft,
    below = false,
    wide = false,
    beside,
    children,
  }: {
    setting: Setting
    draft: SettingDraft
    below?: boolean // the control stands under the words
    wide?: boolean // the control needs more room
    beside?: Snippet // right of the words
    children: Snippet<[{ id: string; 'aria-describedby': string; 'aria-invalid': true | undefined }]>
  } = $props()

  const id = $derived(setting.key.replaceAll('.', '-'))
</script>

<div class={['row', { below, wide }]}>
  <div class="words">
    <div>
      <label for={id}>{setting.label}</label>
      <span class="taken" role="status">{draft.justSaved ? 'Saved' : ''}</span>
      {#if setting.help}<span class="sub" id="{id}-help">{setting.help}</span>{/if}
    </div>
    {@render beside?.()}
  </div>
  <div class="control">
    {@render children({ id, 'aria-describedby': `${id}-help ${id}-reason`, 'aria-invalid': draft.reason ? true : undefined })}
    <p class="reason" id="{id}-reason">{draft.reason ?? ''}</p>
  </div>
</div>

<style>
  .row {
    display: flex;
    align-items: center;
    gap: 24px;
    padding: 14px 0;
    border-top: 1px solid var(--line);
  }
  .words {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: flex-end;
    gap: 16px;
  }
  .words > div {
    flex: 1;
  }
  label {
    font-weight: 600;
  }
  .sub {
    display: block;
  }
  .taken {
    margin-left: 8px;
    color: var(--ok);
    font-size: 14px;
    font-weight: 600;
  }
  .control {
    width: 360px;
    flex: none;
  }
  .wide .words {
    min-width: 200px;
  }
  .wide .control {
    width: 520px;
    flex: 0 1 auto;
  }
  .below {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }
  .below .control {
    width: auto;
  }
  .reason {
    margin: 6px 0 0;
    color: #8a1c12;
    font-size: 14px;
    overflow-wrap: anywhere;
  }
  .reason:empty {
    display: none;
  }
  .control :global(input:not([type='checkbox'])),
  .control :global(select),
  .control :global(textarea) {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    background: #fff;
    color: inherit;
    font-size: 15px;
  }
  .control :global([aria-invalid]) {
    border-color: #8a1c12;
  }
  .control :global(input:read-only) {
    background: var(--bg);
    color: var(--sub);
  }
</style>
