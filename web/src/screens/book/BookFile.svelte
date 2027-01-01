<!-- The loaded book, and the place that takes another one. -->
<script lang="ts">
  import { send } from '../../lib/api/client'
  import { num } from '../../lib/logic/numbers'
  import { loadQuestion } from '../../lib/logic/scriptQuestions'
  import { waits } from '../../lib/logic/work'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { changed } from '../../lib/state/schedule'
  import { settings } from '../../lib/state/settings.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'

  const book = $derived(project.book)
  const job = $derived(jobs.shown ?? jobs.active[0] ?? null)
  let uploading = $state('')

  const hex = (bytes: ArrayBuffer) => [...new Uint8Array(bytes)].map(b => b.toString(16).padStart(2, '0')).join('')

  async function loaded(file: File): Promise<boolean> {
    const digest = settings.config?.uploaded_sha256
    // Without crypto.subtle (a page that is not local and not HTTPS) the app takes the same book again.
    if (!book || !digest || !crypto.subtle) return false
    return hex(await crypto.subtle.digest('SHA-256', await file.arrayBuffer())) === digest
  }

  async function choose(file: File | undefined) {
    if (!file || job || uploading) return
    try {
      if (await loaded(file)) {
        notices.show({ text: `${book!.name} is loaded already.`, tone: 'plain', buttons: [], seconds: 8 })
        return
      }
      if (book && !(await questions.ask(loadQuestion(file.name, book.name, !!project.status?.lines)))) return
      uploading = file.name
      const data = new FormData()
      data.append('file', file)
      await send('POST', '/api/upload', data)
      jobs.dismiss() // it was about the book before
      changed()
      await project.refresh().catch(() => {}) // the poll asks again
      await settings.refresh().catch(() => {})
    } catch (error) {
      notices.failed(error)
    } finally {
      uploading = ''
    }
  }

  function picked(event: Event & { currentTarget: HTMLInputElement }) {
    const input = event.currentTarget
    const file = input.files?.[0]
    // The same file can be chosen again.
    input.value = ''
    void choose(file)
  }

  function dropped(event: DragEvent) {
    event.preventDefault()
    void choose(event.dataTransfer?.files[0])
  }
</script>

<Card class="book-file">
  {#if book}
    <div class="head">
      <div>
        <h2>{book.name}</h2>
        <div class="sub">{num(book.characters)} characters</div>
      </div>
      <span class="ok"><span class="disc"><Icon name="check" size={16} /></span>Loaded</span>
    </div>
  {/if}
  <label
    class={['drop', { off: !!job }]}
    title={job ? waits(job) : undefined}
    ondragover={event => event.preventDefault()}
    ondrop={dropped}
  >
    {#if uploading}
      <span class="strong">Loading {uploading}</span>
    {:else}
      <span class="strong">{book ? 'Choose another book, or drop it here' : 'Choose a book, or drop it here'}</span>
      <span class="sub">EPUB, TXT or Markdown</span>
      <input type="file" accept=".epub,.txt,.md" disabled={!!job} onchange={picked} />
    {/if}
  </label>
</Card>

<style>
  :global(.book-file) {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding: 20px;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .head > div {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  h2 {
    font-weight: 500;
  }
  .ok {
    display: inline-flex;
    align-items: center;
    gap: 12px;
    color: var(--ok);
    font-size: 14px;
    font-weight: 500;
  }
  .disc {
    width: 24px;
    height: 24px;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: 50%;
    background: var(--ok-bg);
  }
  .drop {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 4px;
    box-sizing: border-box;
    min-height: 100px;
    padding: 12px;
    border: 1.5px dashed #8794a5;
    border-radius: 10px;
    background: var(--bg);
    text-align: center;
    cursor: pointer;
  }
  .drop:focus-within {
    outline: 3px solid #7c9bf2;
    outline-offset: 2px;
  }
  .strong {
    font-weight: 600;
    color: var(--blue);
  }
  .off {
    cursor: default;
  }
  .off .strong {
    color: #5b6878;
  }
  /* The label opens the file dialog; the input stays for the keyboard and the screen reader. */
  input {
    position: absolute;
    width: 1px;
    height: 1px;
    opacity: 0;
  }
</style>
