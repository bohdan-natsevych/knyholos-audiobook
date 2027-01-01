<!-- The panel that edits exactly one voice. -->
<script lang="ts">
  import { count } from '../../../lib/logic/numbers'
  import type { Row } from '../../../lib/logic/voiceRows'
  import Icon from '../../../lib/ui/Icon.svelte'
  import FromDescription from './FromDescription.svelte'

  let { row, onclose }: { row: Row; onclose(): void } = $props()
</script>

<aside aria-label="Edit voice">
  <header>
    <div>
      <h2>{row.name}</h2>
      <div class="small">{count(row.lines, 'line')}</div>
    </div>
    <button type="button" class="close" aria-label="Close" onclick={onclose}><Icon name="close" /></button>
  </header>
  <div class="body">
    <FromDescription />
  </div>
</aside>

<style>
  aside {
    width: 440px;
    flex: none;
    min-height: 0;
    display: flex;
    flex-direction: column;
    border-left: 1px solid var(--line);
    background: #fff;
  }
  header {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px 24px 10px;
    border-bottom: 1px solid var(--line);
  }
  header > div {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  h2 {
    font-size: 19px;
    font-weight: 700;
  }
  .small {
    font-size: 13px;
    color: var(--sub);
  }
  .close {
    width: 44px;
    height: 44px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--ink);
  }
  .body {
    flex: 1;
    min-height: 0;
    overflow: auto;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 14px 24px;
  }
</style>
