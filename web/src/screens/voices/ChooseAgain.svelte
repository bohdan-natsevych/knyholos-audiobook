<!-- The bar while voices are ticked to be made again. -->
<script lang="ts">
  import { count } from '../../lib/logic/numbers'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'

  let {
    chosen,
    note,
    wait,
    onall,
    onnone,
    oncancel,
    onmake,
  }: {
    chosen: number
    note: string
    wait?: string // why nothing can be made now
    onall(): void
    onnone(): void
    oncancel(): void
    onmake(): void
  } = $props()
</script>

<Card class="choose-again" aria-label="Choosing voices">
  <span class="count">{count(chosen, 'voice chosen', 'voices chosen')}</span>
  <Button kind="link" onclick={onall}>All</Button>
  <Button kind="link" onclick={onnone}>None</Button>
  <span class="note">{wait ?? note}</span>
  <div class="buttons">
    <Button onclick={oncancel}>Cancel</Button>
    <Button kind="primary" disabled={!chosen || !!wait} title={wait} onclick={onmake}>Make {count(chosen, 'new version')}</Button>
  </div>
</Card>

<style>
  :global(.choose-again) {
    display: flex;
    flex-wrap: wrap; /* beside the panel in a small window */
    align-items: center;
    gap: 12px;
    padding: 12px 16px;
  }
  .count {
    font-weight: 600;
  }
  .note {
    flex: 1;
    text-align: right;
    font-size: 14px;
    color: var(--sub);
  }
  .buttons {
    display: flex;
    gap: 12px;
    margin-left: auto;
  }
</style>
