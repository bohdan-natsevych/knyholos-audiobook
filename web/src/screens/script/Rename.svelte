<!-- A new name for a speaker; the name of another speaker gives that one the lines. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { ApiError, send } from '../../lib/api/client'
  import { displayName, labelFor } from '../../lib/logic/names'
  import { count } from '../../lib/logic/numbers'
  import { lines } from '../../lib/state/lines.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { changed } from '../../lib/state/schedule'
  import Button from '../../lib/ui/Button.svelte'

  let { label, onrenamed, oncancel }: { label: string; onrenamed: (label: string) => void; oncancel: () => void } = $props()

  let typed = $state(untrack(() => displayName(label)))
  let busy = $state(false)

  const select = (field: HTMLInputElement) => field.select()

  const target = $derived(typed.trim() ? labelFor(typed, lines.labels) : '')
  const other = $derived(target !== label && lines.labels.includes(target))
  const mine = $derived(lines.all.filter(line => line.speaker === label))
  const note = $derived.by(() => {
    if (!other) return ''
    const theirs = lines.all.filter(line => line.speaker === target).length
    const recorded = mine.filter(line => line.status === 'done').length
    const again = recorded ? ` ${count(recorded, 'recorded line is', 'recorded lines are')} recorded again.` : ''
    return `${displayName(target)} will have ${count(theirs + mine.length, 'line')}.${again}`
  })
  const off = $derived(!target || target === label || busy)

  async function submit(event: SubmitEvent) {
    event.preventDefault()
    if (off) return
    const [from, to, given, moved] = [label, target, other, mine.length]
    busy = true
    try {
      const uids = mine.map(line => line.uid)
      await lines.changing(() => send('POST', '/api/speakers/relabel', { old: from, new: to, uids }))
    } catch (error) {
      notices.failed(error)
      if (error instanceof ApiError && error.body.line_gone) await lines.refresh().catch(() => {})
      return
    } finally {
      busy = false
    }
    changed()
    const text = given
      ? `${count(moved, 'line')} of ${displayName(from)} ${moved === 1 ? 'is' : 'are'} given to ${displayName(to)}.`
      : `${displayName(from)} is called ${displayName(to)} now.`
    notices.show({ text, tone: 'ok', buttons: [], seconds: 8 })
    onrenamed(to)
  }
</script>

<!-- Escape leaves the field. -->
<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<form onsubmit={submit} onkeydown={event => event.key === 'Escape' && oncancel()}>
  <label for="new-name">New name</label>
  <div class="row">
    <!-- svelte-ignore a11y_autofocus -->
    <input id="new-name" type="text" list="speaker-names" autofocus bind:value={typed} {@attach select} />
    <datalist id="speaker-names">
      {#each lines.labels as name (name)}<option value={displayName(name)}></option>{/each}
    </datalist>
    <Button kind="primary" type="submit" disabled={off}>
      {other ? `Give ${count(mine.length, 'line')} to ${displayName(target)}` : 'Rename'}
    </Button>
    <Button onclick={oncancel}>Cancel</Button>
  </div>
  <span class="note">{note}</span>
</form>

<style>
  form {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 4px 0 6px;
  }
  label {
    font-size: 14px;
    font-weight: 600;
  }
  .row {
    display: flex;
    gap: 8px;
  }
  input {
    flex: 1;
    min-width: 0;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
  }
  .note {
    font-size: 13px;
    color: var(--sub);
  }
</style>
