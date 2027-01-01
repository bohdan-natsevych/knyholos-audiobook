<!-- The saved versions of the project: save, open, delete; and the script as a file. -->
<script lang="ts">
  import { ApiError, send } from '../../lib/api/client'
  import type { Revision } from '../../lib/api/types'
  import { count, when } from '../../lib/logic/numbers'
  import { deleteQuestion, openQuestion } from '../../lib/logic/scriptQuestions'
  import { waits } from '../../lib/logic/work'
  import { facts } from '../../lib/state/facts.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { revisions } from '../../lib/state/revisions.svelte'
  import { changed } from '../../lib/state/schedule'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'

  const job = $derived(jobs.shown ?? jobs.active[0] ?? null)
  const wait = $derived(job ? waits(job) : undefined)
  let name = $state('')
  let busy = $state(false)

  const title = (r: Revision) =>
    r.kind === 'auto' && r.reason ? r.reason.charAt(0).toUpperCase() + r.reason.slice(1) : r.name
  const note = (r: Revision) =>
    r.damaged ? 'Damaged' : `${r.kind === 'auto' ? 'Backup' : 'Saved by you'}, ${when(r.saved_at!)}`

  // One change at a time, and the list again after it.
  async function run(change: () => Promise<unknown>) {
    busy = true
    try {
      await change()
    } catch (error) {
      notices.failed(error)
    } finally {
      await revisions.refresh().catch(() => {}) // the poll asks again
      busy = false
    }
  }

  const save = (event: SubmitEvent) => {
    event.preventDefault()
    const wanted = name.trim()
    if (!wanted || job || busy) return
    void run(async () => {
      const post = (overwrite: boolean) =>
        send<{ left_out: string[] }>('POST', '/api/projects/save', { name: wanted, overwrite })
      let saved
      try {
        saved = await post(false)
      } catch (error) {
        if (!(error instanceof ApiError && error.body.name_taken)) throw error
        const old = revisions.list.find(r => r.name.toLowerCase() === wanted.toLowerCase())?.saved_at
        const text = `The version ${old ? `of ${when(old)}` : 'with this name'} is replaced.`
        if (!(await questions.ask({ title: `Replace “${wanted}”?`, text, yes: 'Replace' }))) return
        saved = await post(true)
      }
      name = ''
      if (saved.left_out.length) {
        const files = count(saved.left_out.length, 'damaged file', 'damaged files')
        notices.show({ text: `Saved without ${files}: ${saved.left_out.join(', ')}.`, tone: 'plain', buttons: [] })
      }
    })
  }

  async function open(revision: Revision) {
    if (!(await questions.ask(openQuestion(title(revision))))) return
    await run(() => project.open(revision.name))
  }

  async function remove(revision: Revision) {
    if (!(await questions.ask(deleteQuestion(title(revision))))) return
    await run(async () => {
      await send('DELETE', `/api/projects/${encodeURIComponent(revision.name)}`)
      changed()
    })
  }
</script>

<Card class="saved" aria-label="Saved versions">
  <h2>Saved versions</h2>
  <form onsubmit={save}>
    <input type="text" aria-label="Name of the version" placeholder="Name of the version" bind:value={name} />
    <Button type="submit" disabled={!!job || busy || !name.trim()} title={wait}>Save</Button>
  </form>
  <ul>
    {#each revisions.list as revision (revision.name)}
      <li>
        <span class="words">
          <span class="name">{title(revision)}</span>
          <span class="when">{note(revision)}</span>
        </span>
        {#if !revision.damaged}
          <Button disabled={!!job || busy} title={wait} onclick={() => open(revision)}>Open</Button>
        {/if}
        <button
          type="button"
          class="delete"
          aria-label="Delete this version"
          disabled={!!job || busy}
          title={wait ?? 'Delete this version'}
          onclick={() => remove(revision)}><Icon name="trash" /></button>
      </li>
    {/each}
  </ul>
  <span class="when">The last 10 backups are kept.</span>
  <div class="download">
    <a
      href={facts().lines ? '/api/script/export' : undefined}
      aria-disabled={facts().lines ? undefined : 'true'}
      download><Icon name="save" />Download the script</a>
  </div>
</Card>

<style>
  :global(.saved) {
    width: 400px;
    flex: none;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 20px;
  }
  form {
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
  ul {
    margin: 0;
    padding: 0;
    list-style: none;
  }
  li {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 10px 0;
    border-top: 1px solid var(--line);
  }
  .words {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .words > span {
    display: block;
  }
  .name {
    font-weight: 500;
  }
  .when {
    font-size: 13px;
    color: var(--sub);
  }
  .delete {
    width: 40px;
    height: 40px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--ink);
  }
  .delete:disabled {
    color: #98a4b3;
  }
  .download {
    padding-top: 14px;
    border-top: 1px solid var(--line);
  }
  a {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 16px;
    box-sizing: border-box;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
    color: var(--ink);
    font-weight: 500;
    text-decoration: none;
  }
  a[aria-disabled] {
    border-color: var(--line);
    background: #e3e8ee;
    color: #5b6878;
  }
</style>
