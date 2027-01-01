<script lang="ts">
  import type { Snippet } from 'svelte'
  import type { HTMLAttributes } from 'svelte/elements'

  let { children, ...attributes }: HTMLAttributes<HTMLElement> & { children: Snippet } = $props()
</script>

<section {...attributes} class={['card', attributes.class]}>{@render children()}</section>

<style>
  .card {
    background: #fff;
    border: 1px solid var(--line);
    border-radius: 10px;
  }
</style>
