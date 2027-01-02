<!-- What the file says about the book: its cover and names. Only M4B holds more than the title. -->
<script lang="ts">
  import { send } from '../../lib/api/client'
  import { details } from '../../lib/state/details.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'

  const value = $derived(details.value)
  let picture = $state(0) // another one after each change of the cover
  let shown = $state(false)

  async function change(request: () => Promise<unknown>) {
    try {
      await request()
    } catch (error) {
      notices.failed(error)
      return
    }
    shown = false
    picture++
  }

  function upload(event: Event & { currentTarget: HTMLInputElement }) {
    const file = event.currentTarget.files?.[0]
    event.currentTarget.value = ''
    if (!file) return
    const form = new FormData()
    form.append('file', file)
    void change(() => send('POST', '/api/m4b_cover', form))
  }

  const remove = () => void change(() => send('DELETE', '/api/m4b_cover'))
</script>

{#if value}
  <Card class="details">
    {#if details.kind === 'm4b'}
      <div class="cover">
        <span class="label">Cover</span>
        <div class="box">
          <img
            src="/api/m4b_cover?{picture}"
            alt="Cover"
            class={{ gone: !shown }}
            onload={() => (shown = true)}
            onerror={() => (shown = false)}
          />
        </div>
        <div class="links">
          <label class="choose">
            {shown ? 'Change' : 'Choose a picture'}
            <input type="file" accept="image/*" onchange={upload} />
          </label>
          {#if shown}<Button kind="link" onclick={remove}>Remove</Button>{/if}
        </div>
      </div>
    {/if}
    <div class="fields">
      <div class={{ wide: details.kind !== 'm4b' }}>
        <label for="details-title">Title</label>
        <input id="details-title" type="text" value={value.title} oninput={e => details.change({ title: e.currentTarget.value })} />
      </div>
      {#if details.kind === 'm4b'}
        <div>
          <label for="details-author">Author</label>
          <input id="details-author" type="text" value={value.author} oninput={e => details.change({ author: e.currentTarget.value })} />
        </div>
        <div>
          <label for="details-narrator">Narrator</label>
          <input
            id="details-narrator"
            type="text"
            placeholder="Optional"
            value={value.narrator}
            oninput={e => details.change({ narrator: e.currentTarget.value })}
          />
        </div>
        <div>
          <label for="details-year">Year</label>
          <input
            id="details-year"
            type="text"
            placeholder="Optional"
            value={value.year}
            oninput={e => details.change({ year: e.currentTarget.value })}
          />
        </div>
        <div class="wide">
          <label for="details-description">Description</label>
          <textarea
            id="details-description"
            rows="2"
            placeholder="Optional"
            value={value.description}
            oninput={e => details.change({ description: e.currentTarget.value })}
          ></textarea>
        </div>
        <label class="tick wide">
          <input type="checkbox" checked={value.chapter_per_line} onchange={e => details.change({ chapter_per_line: e.currentTarget.checked })} />
          A chapter for every line instead of the chapters of the book
        </label>
      {/if}
    </div>
  </Card>
{/if}

<style>
  :global(.details) {
    display: flex;
    gap: 24px;
    padding: 20px;
  }
  .cover {
    width: 200px;
    flex: none;
  }
  .label,
  .fields label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  .box {
    width: 200px;
    height: 200px;
    overflow: hidden;
    border-radius: 8px;
    background: var(--tint);
  }
  img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .gone {
    visibility: hidden;
  }
  .links {
    display: flex;
    gap: 14px;
    margin-top: 6px;
  }
  .choose {
    position: relative;
    color: var(--blue);
    font-size: 14px;
    text-decoration: underline;
    cursor: pointer;
  }
  /* The input takes the clicks and the focus of its words. */
  .choose input {
    position: absolute;
    inset: 0;
    opacity: 0;
    cursor: pointer;
  }
  .choose:focus-within {
    outline: 3px solid #7c9bf2;
    outline-offset: 2px;
  }
  .fields {
    flex: 1;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); /* one column in a small window */
    align-content: start;
    gap: 16px;
  }
  .wide {
    grid-column: 1 / -1;
  }
  .fields input[type='text'],
  textarea {
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    font-size: 15px;
  }
  textarea {
    resize: vertical;
  }
  .fields .tick {
    display: flex;
    align-items: center;
    gap: 10px;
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
</style>
