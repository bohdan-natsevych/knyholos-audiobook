<!-- The editor of a line. It works on lines.drafts, so that nothing typed is lost when the row leaves the view. -->
<script lang="ts">
  import { onMount } from 'svelte'
  import type { Line } from '../api/types'
  import { lines, pauseText, type Draft } from '../state/lines.svelte'
  import Button from '../ui/Button.svelte'

  interface More {
    text: string
    press(): void
    disabled?: boolean
    title?: string
  }
  let { line, more }: { line: Line; more?: More } = $props()

  const draft = $derived(lines.drafts.get(line.uid))
  let form = $state<HTMLFormElement>()
  let words = $state<HTMLTextAreaElement>()

  onMount(() => {
    if (lines.toType !== line.uid) return
    lines.toType = null
    words?.focus()
  })

  const put = (change: Partial<Draft>) => draft && lines.drafts.set(line.uid, { ...draft, ...change })
  const typed = (d: Draft) => d.text !== d.base.text || d.instruct !== d.base.instruct || d.pause !== pauseText(d.base)
  const close = () => lines.drafts.delete(line.uid)

  // False when the line was not saved.
  async function save(): Promise<boolean> {
    if (!draft) return true
    if (!form?.checkValidity()) {
      form?.reportValidity?.()
      return false
    }
    const change = {
      ...(draft.text !== draft.base.text && { text: draft.text }),
      ...(draft.instruct !== draft.base.instruct && { instruct: draft.instruct }),
      ...(draft.pause !== pauseText(draft.base) && { pause_after: draft.pause === '' ? null : Number(draft.pause) }),
    }
    if (Object.keys(change).length && !(await lines.save(line.uid, change))) return false
    close()
    return true
  }

  async function addBelow() {
    const uid = await lines.insertAfter(line.uid)
    if (uid) lines.edit(uid)
  }

  function keys(event: KeyboardEvent) {
    if (event.key === 'Enter' && event.ctrlKey) void save()
    else if (event.key === 'Escape' && draft && !typed(draft)) close()
  }
</script>

{#if draft}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <form bind:this={form} novalidate onsubmit={event => (event.preventDefault(), void save())} onkeydown={keys}>
    <div class="wide">
      <label for="text-{line.uid}">Text</label>
      <textarea
        bind:this={words}
        id="text-{line.uid}"
        class="book-type"
        rows="3"
        value={draft.text}
        oninput={e => put({ text: e.currentTarget.value })}
      ></textarea>
    </div>
    <div>
      <label for="how-{line.uid}">How it is spoken</label>
      <input id="how-{line.uid}" type="text" value={draft.instruct} oninput={e => put({ instruct: e.currentTarget.value })} />
    </div>
    <div>
      <label for="pause-{line.uid}">Pause after, ms</label>
      <input
        id="pause-{line.uid}"
        type="number"
        min="0"
        max="60000"
        step="1"
        placeholder="Default"
        value={draft.pause}
        oninput={e => put({ pause: e.currentTarget.value })}
      />
    </div>
    <div class="buttons wide">
      <Button icon="plus" onclick={addBelow}>Add a line below</Button>
      <Button icon="trash" onclick={() => lines.remove(line.uid)}>Delete</Button>
      <span class="space"></span>
      <Button onclick={close}>Cancel</Button>
      <Button type="submit">Save</Button>
      {#if more}
        <Button kind="primary" disabled={more.disabled} title={more.title} onclick={async () => (await save()) && more.press()}>
          {more.text}
        </Button>
      {/if}
    </div>
  </form>
{/if}

<style>
  form {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 190px;
    gap: 12px;
    margin-top: 12px;
  }
  .wide {
    grid-column: 1 / -1;
  }
  label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  input,
  textarea {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
  }
  textarea {
    font-size: 16px;
    resize: vertical;
  }
  .buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .space {
    margin-left: auto;
  }
</style>
