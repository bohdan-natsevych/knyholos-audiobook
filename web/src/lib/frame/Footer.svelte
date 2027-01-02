<!-- The way back and on, the log, and the items to check. -->
<script lang="ts">
  import { footerOf, SCREEN_NAMES } from '../logic/steps'
  import { checks } from '../state/checks.svelte'
  import { facts } from '../state/facts.svelte'
  import { footerButton } from '../state/footerButton.svelte'
  import { log } from '../state/log.svelte'
  import { route } from '../state/route.svelte'
  import Button from '../ui/Button.svelte'
  import Icon from '../ui/Icon.svelte'

  const foot = $derived(footerOf(route.screen, facts()))
  const own = $derived(footerButton.current)
  const position = $derived(checks.at ? `${checks.items.indexOf(checks.at) + 1} of ` : '')

  function keys(event: KeyboardEvent) {
    if (!event.altKey || !checks.items.length || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return
    event.preventDefault()
    if (event.key === 'ArrowUp') checks.previous()
    else checks.next()
  }
</script>

<svelte:window onkeydown={keys} />

<footer>
  {#if foot.back}
    {const back = $derived(foot.back)}
    <Button onclick={() => route.go(back)}>Back to {SCREEN_NAMES[back]}</Button>
  {/if}
  <Button class="log-button" icon="log" aria-expanded={log.open} onclick={() => (log.open = !log.open)}>
    {log.open ? 'Hide log' : 'Show log'}
  </Button>
  <span class="note">{own ? own.note : foot.note}</span>
  {#if checks.items.length}
    <div class="checks">
      <Icon name="warn" />
      <span>To check: {position}{checks.items.length}</span>
      <button type="button" title="Alt + Up" onclick={() => checks.previous()}><Icon name="left" size={16} />Previous</button>
      <button type="button" title="Alt + Down" onclick={() => checks.next()}>Next<Icon name="right" size={16} /></button>
    </div>
  {/if}
  {#if own}
    <Button kind="primary" disabled={own.disabled} onclick={() => own.press()}>{own.text}</Button>
  {:else if foot.next}
    {const next = $derived(foot.next)}
    <Button kind="primary" disabled={!foot.on} onclick={() => route.go(next)}>{foot.nextText}</Button>
  {/if}
</footer>

<style>
  footer {
    flex: none;
    container-type: inline-size;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px 32px;
    border-top: 1px solid var(--line);
    background: #fff;
  }
  footer :global(.log-button) {
    border-color: transparent;
    color: var(--blue);
  }
  .note {
    margin-left: auto;
    font-size: 14px;
    color: var(--sub);
    text-align: right;
  }
  .checks {
    display: flex;
    align-items: center;
    gap: 4px;
    white-space: nowrap;
    padding-left: 12px;
    border: 1px solid #e0b35c;
    border-radius: 8px;
    background: #fff1d6;
    color: #6e3c00;
    font-size: 14px;
    font-weight: 600;
  }
  .checks span {
    margin: 0 6px;
  }
  /* In a small window the items to check take the place of the note. */
  @container (max-width: 960px) {
    .note:has(~ .checks) {
      display: none;
    }
    .note ~ .checks {
      margin-left: auto;
    }
  }
  .checks button {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 42px;
    padding: 0 12px;
    border: 0;
    border-left: 1px solid #e0b35c;
    background: transparent;
    color: inherit;
    font-size: 14px;
    font-weight: 600;
  }
</style>
