<!-- The dialog of questions.current. -->
<script lang="ts">
  import { tick } from 'svelte'
  import { questions } from '../state/questions.svelte'
  import Button from './Button.svelte'

  const question = $derived(questions.current)
  let dialog = $state<HTMLDialogElement>()
  let form = $state<HTMLFormElement>()
  let values = $state<Record<string, string | number | boolean | null>>({})
  let opener: Element | null = null

  $effect(() => {
    const now = question
    if (!now) return
    values = Object.fromEntries((now.fields ?? []).map(field => [field.name, field.value]))
    opener = document.activeElement
    void tick().then(() => {
      if (!dialog || questions.current !== now) return
      if (!dialog.open) dialog.showModal()
      dialog.querySelector<HTMLButtonElement>('[data-cancel]')?.focus()
    })
    return () => {
      const back = opener
      void tick().then(() => {
        if (!questions.current && back instanceof HTMLElement) back.focus()
      })
    }
  })

  const cancel = (event?: Event) => {
    event?.preventDefault()
    questions.answer(null)
  }
  const submit = (event: Event) => {
    event.preventDefault()
    // A number out of its range keeps the dialog open.
    if (form?.checkValidity()) questions.answer($state.snapshot(values))
    else form?.reportValidity?.()
  }
</script>

{#if question}
  <dialog
    bind:this={dialog}
    aria-labelledby="question-title"
    oncancel={cancel}
    onkeydown={event => event.key === 'Escape' && cancel(event)}
  >
    <form bind:this={form} novalidate onsubmit={submit}>
      <h2 id="question-title">{question.title}</h2>
      {#if question.text}<p>{question.text}</p>{/if}
      {#each question.fields ?? [] as field (field.name)}
        {#if field.kind === 'tick'}
          <label class="tick">
            <input type="checkbox" checked={values[field.name] === true} onchange={e => (values[field.name] = e.currentTarget.checked)} />
            {field.label}
          </label>
        {:else}
          <div>
            <label for="field-{field.name}">{field.label}</label>
            {#if field.kind === 'choice'}
              <select id="field-{field.name}" bind:value={values[field.name]}>
                {#each field.options ?? [] as option (option.value)}<option value={option.value}>{option.text}</option>{/each}
              </select>
            {:else if field.kind === 'number'}
              <input id="field-{field.name}" type="number" min={field.min} max={field.max} required bind:value={values[field.name]} />
            {:else}
              <input
                id="field-{field.name}"
                type="text"
                required={field.required}
                pattern={field.required ? '.*\\S.*' : undefined}
                placeholder={field.placeholder}
                bind:value={values[field.name]}
              />
            {/if}
            {#if field.help}<span class="help">{field.help}</span>{/if}
          </div>
        {/if}
      {/each}
      <div class="buttons">
        <span class="tell">{question.tell ?? ''}</span>
        <Button data-cancel onclick={() => cancel()}>{question.no ?? 'Cancel'}</Button>
        <Button kind="primary" type="submit">
          {typeof question.yes === 'function' ? question.yes(values) : question.yes}
        </Button>
      </div>
    </form>
  </dialog>
{/if}

<style>
  dialog {
    width: 520px;
    max-width: calc(100vw - 48px);
    padding: 22px 24px;
    border: 1px solid var(--line);
    border-radius: 10px;
    color: inherit;
    box-shadow: 0 6px 20px rgb(23 32 43 / 0.1);
  }
  dialog::backdrop {
    background: rgb(23 32 43 / 0.35);
  }
  form {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  h2 {
    margin: 0;
    font-size: 19px;
    font-weight: 700;
  }
  p {
    margin: 0;
  }
  label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  label.tick {
    display: flex;
    gap: 10px;
    align-items: center;
    margin: 0;
    font-size: 15px;
    font-weight: 400;
  }
  .tick input {
    width: 20px;
    height: 20px;
    margin: 0;
    accent-color: var(--blue);
  }
  input[type='text'],
  input[type='number'],
  select {
    width: 100%;
    box-sizing: border-box;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
  }
  .help,
  .tell {
    font-size: 13px;
    color: var(--sub);
  }
  .buttons {
    display: flex;
    align-items: center;
    gap: 8px;
    padding-top: 6px;
  }
  .tell {
    flex: 1;
  }
</style>
