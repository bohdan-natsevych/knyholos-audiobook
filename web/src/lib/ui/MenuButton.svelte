<!-- A button that opens a menu of what can be done. -->
<script lang="ts">
  import { tick } from 'svelte'
  import Button from './Button.svelte'
  import Icon, { type IconName } from './Icon.svelte'

  interface Item {
    title: string
    note: string
    disabled?: boolean
    press(): void
  }
  let {
    label,
    icon,
    items,
    disabled = false,
    title,
  }: { label: string; icon?: IconName; items: Item[]; disabled?: boolean; title?: string } = $props()

  let open = $state(false)
  let box = $state<HTMLElement>()

  const opener = () => box!.querySelector<HTMLButtonElement>('button')!
  const entries = () => [...box!.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')]

  async function show(at: number) {
    open = true
    await tick()
    entries().at(at)?.focus()
  }

  function close(back = false) {
    open = false
    if (back) opener().focus()
  }

  function onopener(event: KeyboardEvent) {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    event.preventDefault()
    void show(event.key === 'ArrowDown' ? 0 : -1)
  }

  function onmenu(event: KeyboardEvent) {
    if (event.key === 'Escape') {
      event.preventDefault()
      return close(true)
    }
    if (event.key === 'Tab') return close()
    const all = entries()
    const at = all.indexOf(event.target as HTMLButtonElement)
    const to =
      event.key === 'ArrowDown' ? at + 1 : event.key === 'ArrowUp' ? at - 1 : event.key === 'Home' ? 0 : event.key === 'End' ? all.length - 1 : null
    if (to === null) return
    event.preventDefault()
    all[(to + all.length) % all.length]!.focus()
  }

  function pick(item: Item) {
    close(true)
    item.press()
  }
</script>

<svelte:window onpointerdown={event => open && !box?.contains(event.target as Node) && close()} />

<div class="menu-button" bind:this={box}>
  <Button
    {icon}
    aria-haspopup="menu"
    aria-expanded={open}
    {disabled}
    {title}
    onkeydown={onopener}
    onclick={() => (open ? close() : void show(0))}
  >
    {label}<Icon name="down" size={16} />
  </Button>
  {#if open && !disabled}
    <div class="menu" role="menu" tabindex="-1" aria-label={label} onkeydown={onmenu}>
      {#each items as item (item.note)}
        <button type="button" role="menuitem" tabindex="-1" disabled={item.disabled} onclick={() => pick(item)}>
          <span class="name">{item.title}</span>
          <span class="note">{item.note}</span>
        </button>
      {/each}
    </div>
  {/if}
</div>

<style>
  .menu-button {
    position: relative;
  }
  .menu {
    position: absolute;
    top: calc(100% + 8px);
    right: 0;
    z-index: 5;
    width: 380px;
    display: flex;
    flex-direction: column;
    padding: 8px;
    border: 1px solid #aeb9c6;
    border-radius: 10px;
    background: #fff;
    box-shadow: 0 12px 32px rgb(23 32 43 / 0.22);
  }
  [role='menuitem'] {
    padding: 10px 12px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    color: var(--ink);
    text-align: left;
  }
  [role='menuitem']:disabled {
    color: #8794a5;
  }
  [role='menuitem']:disabled .note {
    color: inherit;
  }
  [role='menuitem']:hover:not(:disabled),
  [role='menuitem']:focus-visible {
    background: var(--bg);
  }
  .name {
    display: block;
    font-size: 15px;
    font-weight: 600;
  }
  .note {
    display: block;
    font-size: 13px;
    color: var(--sub);
  }
</style>
