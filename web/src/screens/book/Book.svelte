<!-- Choose the book and who reads it; the saved versions. -->
<script lang="ts">
  import { onMount } from 'svelte'
  import { project } from '../../lib/state/project.svelte'
  import { revisions } from '../../lib/state/revisions.svelte'
  import BookFile from './BookFile.svelte'
  import Reader from './Reader.svelte'
  import SavedVersions from './SavedVersions.svelte'

  onMount(() => void revisions.refresh().catch(() => {})) // the poll asks again
</script>

{#if project.status}
  <div class="book">
    <div>
      <h1>Book</h1>
      <p class="lead">Choose the book and who reads it.</p>
    </div>
    <div class="columns">
      <div class="main">
        <BookFile />
        <Reader />
      </div>
      <SavedVersions />
    </div>
  </div>
{/if}

<style>
  .book {
    display: flex;
    flex-direction: column;
    gap: 16px;
    padding: 24px 32px;
  }
  .columns {
    display: flex;
    gap: 24px;
    align-items: flex-start;
  }
  .main {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
</style>
