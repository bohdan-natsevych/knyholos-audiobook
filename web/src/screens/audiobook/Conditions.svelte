<!-- What the final file needs, and the preview that needs none of it. -->
<script lang="ts">
  import type { Condition } from '../../lib/logic/finals'
  import { SCREEN_NAMES } from '../../lib/logic/steps'
  import { route } from '../../lib/state/route.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'

  let {
    conditions,
    previewText,
    previewHint,
    previewOff,
    onpreview,
  }: {
    conditions: Condition[]
    previewText: string
    previewHint: string
    previewOff: boolean
    onpreview(): void
  } = $props()
</script>

<Card class="conditions" aria-label="Before the final file">
  <h2>Before the final file</h2>
  <ul>
    {#each conditions as condition (condition.text)}
      <li class={{ no: !condition.ok }}>
        <span class="mark"><Icon name={condition.ok ? 'check' : 'warn'} /></span>
        <div>
          <span>{condition.text}</span>
          {#if !condition.ok && condition.screen}
            {const screen = $derived(condition.screen)}
            <Button kind="link" onclick={() => route.go(screen, condition.section)}>
              {condition.section === 'check' ? 'Show them' : `Go to ${SCREEN_NAMES[screen]}`}
            </Button>
          {/if}
        </div>
      </li>
    {/each}
  </ul>
  <div class="preview">
    <Button disabled={previewOff} onclick={onpreview}>{previewText}</Button>
    <span class="sub">{previewHint}</span>
  </div>
</Card>

<style>
  :global(.conditions) {
    width: 340px;
    flex: none;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 20px;
  }
  ul {
    display: flex;
    flex-direction: column;
    gap: 14px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  li {
    display: flex;
    gap: 12px;
  }
  li div {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
  }
  .mark {
    width: 24px;
    height: 24px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: 50%;
    background: var(--ok-bg);
    color: var(--ok);
  }
  .no .mark {
    background: transparent;
    color: var(--warn);
  }
  .preview {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 14px;
    border-top: 1px solid var(--line);
  }
</style>
