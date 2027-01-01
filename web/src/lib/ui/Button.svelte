<script lang="ts">
  import type { Snippet } from 'svelte'
  import type { HTMLButtonAttributes } from 'svelte/elements'
  import Icon, { type IconName } from './Icon.svelte'

  let {
    kind = 'second',
    icon,
    children,
    ...attributes
  }: HTMLButtonAttributes & { kind?: 'primary' | 'second' | 'link'; icon?: IconName; children: Snippet } = $props()
</script>

<button type="button" {...attributes} class={[kind, attributes.class]}>
  {#if icon}<Icon name={icon} />{/if}{@render children()}
</button>

<style>
  button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 16px;
    box-sizing: border-box;
    border-radius: 8px;
    font-size: 15px;
    white-space: nowrap;
  }
  .primary {
    padding: 0 20px;
    border: 0;
    background: var(--blue);
    color: #fff;
    font-weight: 600;
  }
  .second {
    border: 1px solid #aeb9c6;
    background: #fff;
    color: var(--ink);
    font-weight: 500;
  }
  .link {
    min-height: 0;
    gap: 6px;
    padding: 4px 0;
    border: 0;
    background: transparent;
    color: var(--blue);
    font-size: 14px;
    text-decoration: underline;
  }
  button:disabled {
    border-color: var(--line);
    background: #e3e8ee;
    color: #5b6878;
  }
  .link:disabled {
    background: transparent;
  }
</style>
