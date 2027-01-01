<!-- One thing that a line is asked about, with its answers. -->
<script lang="ts">
  import type { Line } from '../../lib/api/types'
  import { wording, type Check } from '../../lib/logic/scriptChecks'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { scriptChecks } from '../../lib/state/scriptChecks.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Icon from '../../lib/ui/Icon.svelte'

  let { check, line }: { check: Check; line: Line } = $props()

  const asked = $derived(wording(check, line))
  // The model can be asked again only while lines wait for their speakers.
  const answers = $derived(asked.answers.filter(a => a.does !== 'ask_again' || !!project.status?.retry_lines))
  let busy = $state(false)

  async function answer(a: (typeof answers)[number]) {
    busy = true
    await scriptChecks.answer(check, a)
    busy = false
  }
</script>

<div class="question">
  <Icon name="warn" />
  <div class="words">
    <p>{asked.text}</p>
    {#if asked.quote}<p class="book-type quote">{asked.quote}</p>{/if}
    <div class="answers">
      {#each answers as a (a.text)}
        <Button disabled={busy || (a.does === 'ask_again' && !!jobs.shown)} onclick={() => answer(a)}>{a.text}</Button>
      {/each}
    </div>
  </div>
</div>

<style>
  .question {
    display: flex;
    gap: 10px;
    margin-top: 10px;
    padding: 10px 12px;
    border-radius: 8px;
    background: #fff1d6;
    color: #6e3c00;
  }
  .words {
    flex: 1;
    min-width: 0;
  }
  p {
    margin: 0;
  }
  .quote {
    color: var(--ink);
    overflow-wrap: anywhere;
  }
  .answers {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 8px;
  }
</style>
