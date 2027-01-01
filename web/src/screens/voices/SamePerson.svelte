<!-- A speaker who may be another speaker of the script under another name. -->
<script lang="ts">
  import { displayName } from '../../lib/logic/names'
  import { samePersonQuestion } from '../../lib/logic/voiceQuestions'
  import type { Row } from '../../lib/logic/voiceRows'
  import { questions } from '../../lib/state/questions.svelte'
  import { voices } from '../../lib/state/voices.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Icon from '../../lib/ui/Icon.svelte'

  let { row, other }: { row: Row; other: string } = $props()

  async function same() {
    const [label, target] = [row.label, other]
    if (row.recorded && !(await questions.ask(samePersonQuestion(row.name, displayName(target), row.recorded)))) return
    await voices.save({ [label]: { alias_of: target } })
  }

  const apart = () => voices.save({ [row.label]: { not_same_as: [...(row.voice.config.not_same_as ?? []), other] } })
</script>

<div class="ask">
  <Icon name="warn" />
  <span>May be the same person as {displayName(other)}.</span>
  <Button onclick={() => void same()}>Same person</Button>
  <Button onclick={() => void apart()}>Different person</Button>
</div>

<style>
  .ask {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 12px;
    margin-top: 10px;
    padding: 8px 8px 8px 12px;
    border-radius: 8px;
    background: #fff1d6;
    color: #6e3c00;
    font-size: 14px;
  }
  span {
    flex: 1 1 260px;
  }
</style>
