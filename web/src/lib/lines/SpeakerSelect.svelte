<!-- Who speaks a line. A choice is saved at once. -->
<script lang="ts">
  import type { Line } from '../api/types'
  import { displayName, inkOf, labelFor } from '../logic/names'
  import { lines } from '../state/lines.svelte'
  import { questions } from '../state/questions.svelte'

  let { line, disabled = false, title }: { line: Line; disabled?: boolean; title?: string } = $props()

  const ANOTHER = '\u0000' // no label can be this
  const labels = $derived(lines.speakers.map(s => s.label))
  const offered = $derived(line.speaker && !labels.includes(line.speaker) ? [line.speaker, ...labels] : labels)

  async function choose(event: Event & { currentTarget: HTMLSelectElement }) {
    const select = event.currentTarget
    let label = select.value
    if (label === ANOTHER) {
      select.value = line.speaker
      const answers = await questions.ask({
        title: 'Another name',
        text: '',
        yes: 'Change',
        fields: [{ name: 'name', label: 'Name', kind: 'text', value: '' }],
      })
      const typed = String(answers?.name ?? '').trim()
      if (!typed) return
      label = labelFor(typed, lines.labels)
    }
    if (label === line.speaker) return
    if (!(await lines.save(line.uid, { speaker: label }))) select.value = line.speaker
  }
</script>

<select
  aria-label="Speaker of line {lines.numberOf(line.uid)}"
  style:color={inkOf(line.speaker, lines.labels)}
  value={line.speaker}
  onchange={choose}
  {disabled}
  {title}
>
  {#each offered as label (label)}<option value={label}>{displayName(label)}</option>{/each}
  <option value={ANOTHER}>Another name...</option>
</select>

<style>
  select {
    width: 100%;
    min-height: 36px;
    padding: 0 6px;
    border: 1px solid transparent;
    border-radius: 6px;
    background: var(--bg);
    font-size: 14px;
    font-weight: 600;
  }
</style>
