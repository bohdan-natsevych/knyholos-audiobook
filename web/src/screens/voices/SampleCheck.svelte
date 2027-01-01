<!-- A sample that the check heard differently than it says. -->
<script lang="ts">
  import type { Row } from '../../lib/logic/voiceRows'
  import { voices } from '../../lib/state/voices.svelte'
  import { voicesView } from '../../lib/state/voicesView.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import Words from '../../lib/voices/Words.svelte'

  let { row }: { row: Row } = $props()

  const take = $derived(row.voice.sample_check?.takes[0])
</script>

{#if take}
  <div class="check">
    <div class="why">
      <Icon name="warn" />
      <span>The check heard this sample differently: {Math.round(take.match * 100)}% match.</span>
    </div>
    <div class="heard">
      <div class="small">Heard</div>
      <Words words={take.heard} />
    </div>
    <div class="buttons">
      <Button onclick={() => voicesView.open(row, { fix: true })}>Fix</Button>
      <Button onclick={() => void voices.settle(row.label, 0, 'script')}>It is fine</Button>
    </div>
  </div>
{/if}

<style>
  .check {
    display: flex;
    flex-direction: column;
    gap: 8px;
    margin-top: 10px;
    padding: 10px 12px;
    border-radius: 8px;
    background: #fff1d6;
    color: #6e3c00;
    font-size: 14px;
  }
  .why {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .heard {
    color: var(--ink);
  }
  .small {
    font-size: 13px;
    color: var(--sub);
  }
  .buttons {
    display: flex;
    gap: 8px;
  }
</style>
