<script lang="ts">
  import { facts } from '../../lib/state/facts.svelte'
  import { project } from '../../lib/state/project.svelte'
  import Made from './Made.svelte'
  import Making from './Making.svelte'
</script>

<!-- Nothing until the project is known: else one form of the screen would flash before the other. -->
{#if project.status}
  {#if facts().scripted}<Made />{:else}<Making />{/if}
{/if}
