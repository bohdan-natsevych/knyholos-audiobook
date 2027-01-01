<!-- A screen that waits for an earlier step. -->
<script lang="ts">
  import type { Screen } from '../api/types'
  import { route } from '../state/route.svelte'
  import Button from '../ui/Button.svelte'

  let { title, text, screen, button }: { title: string; text: string; screen: Screen; button: string } = $props()
</script>

<div class="needs">
  <h1>{title}</h1>
  <p>{text}</p>
  <Button kind="primary" onclick={() => route.go(screen)}>{button}</Button>
</div>

<style>
  .needs {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 8px;
    padding: 32px;
    text-align: center;
  }
  h1 {
    margin: 0;
  }
  p {
    margin: 0 0 12px;
    color: var(--sub);
  }
</style>
