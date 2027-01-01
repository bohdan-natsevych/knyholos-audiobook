<!-- A message with the buttons that act on it. -->
<script lang="ts">
  import Button from './Button.svelte'
  import Icon from './Icon.svelte'

  export interface Action {
    text: string
    press(): void
    disabled?: boolean
    title?: string
  }
  let {
    text,
    tone = 'warn',
    buttons = [],
    onclose,
  }: { text: string; tone?: 'warn' | 'plain' | 'ok' | 'bad'; buttons?: Action[]; onclose?: () => void } = $props()
</script>

<div class="notice {tone}" role={tone === 'bad' ? 'alert' : undefined}>
  {#if tone !== 'ok'}<Icon name="warn" />{/if}
  <span class="text">{text}</span>
  {#each buttons as button (button.text)}
    <Button onclick={() => button.press()} disabled={button.disabled} title={button.title}>{button.text}</Button>
  {/each}
  {#if onclose}
    <button type="button" class="close" aria-label="Hide this message" onclick={onclose}><Icon name="close" /></button>
  {/if}
</div>

<style>
  .notice {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 12px;
    padding: 12px 12px 12px 16px;
    border-radius: 8px;
    background: #fff1d6;
    color: #6e3c00;
  }
  .ok {
    background: var(--ok-bg);
    color: #084c3e;
  }
  .bad {
    background: #fbe3e1;
    color: #8a1c12;
  }
  .text {
    flex: 1 1 260px;
  }
  .close {
    width: 40px;
    height: 40px;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: inherit;
  }
</style>
