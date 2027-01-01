<!-- Who reads the book, and in which language it is. -->
<script lang="ts">
  import { send } from '../../lib/api/client'
  import type { Language } from '../../lib/api/types'
  import { scriptSeconds } from '../../lib/logic/estimates'
  import { roughly } from '../../lib/logic/numbers'
  import { waits } from '../../lib/logic/work'
  import { facts } from '../../lib/state/facts.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { project } from '../../lib/state/project.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { reader, type Mode } from '../../lib/state/reader.svelte'
  import { route } from '../../lib/state/route.svelte'
  import { changed } from '../../lib/state/schedule'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'

  const narration = $derived(project.status?.narration)
  const job = $derived(jobs.shown ?? jobs.active[0] ?? null)
  const scripted = $derived(facts().scripted)
  const time = $derived(roughly(scriptSeconds(project.book?.characters ?? 0)))
  const cards = $derived<{ mode: Mode; title: string; text: string; time: string }[]>([
    {
      mode: 'multi',
      title: 'A voice for every character',
      text: 'The text model finds who says each line, and every speaker gets a voice.',
      time: project.book ? `Script takes ${time}` : '',
    },
    {
      mode: 'single',
      title: 'One narrator',
      text: 'The whole text in one voice. Good for memoirs and non-fiction.',
      time: 'Script is ready at once',
    },
  ])

  async function convert() {
    const question = {
      title: 'Change to a voice for every character?',
      text: 'The lines and recordings stay. The voice you have now becomes the voice of Narrator. A backup is saved first.',
      yes: 'Change',
    }
    if (!(await questions.ask(question))) return
    try {
      await send('POST', '/api/project/narration', { mode: 'multi' })
    } catch (error) {
      return notices.failed(error)
    }
    reader.mode = 'multi'
    changed()
    await project.refresh().catch(() => {}) // the poll asks again
  }

  async function language(event: Event & { currentTarget: HTMLSelectElement }) {
    const select = event.currentTarget
    const value = select.value as Language
    const saved = await settings.save({ language: value }, { title: `Change the language to ${value}?`, yes: 'Change' })
    if (!saved && settings.config) select.value = settings.config.language
  }
</script>

<Card class="who-reads">
  <h2>Who reads the book</h2>
  <div class="choices">
    {#each cards as card (card.mode)}
      <label class={['choice', { on: reader.mode === card.mode }]}>
        <input type="radio" name="who" checked={reader.mode === card.mode} onchange={() => (reader.mode = card.mode)} />
        <span class="words">
          <span class="title">{card.title}</span>
          <span class="sub">{card.text}</span>
          <span class="time">{card.time}</span>
        </span>
      </label>
    {/each}
  </div>
  {#if reader.mode === 'single'}
    <div class="narrator">
      <div>
        <label for="narrator-name">Name of the narrator</label>
        <input id="narrator-name" type="text" value={reader.name} oninput={e => (reader.name = e.currentTarget.value)} />
      </div>
      <div>
        <label for="narrator-how">How the text is spoken</label>
        <input id="narrator-how" type="text" value={reader.how} oninput={e => (reader.how = e.currentTarget.value)} />
      </div>
    </div>
  {/if}
  {#if scripted && narration && reader.mode !== narration.mode}
    <div class="again">
      <span>Make the script again to change this.</span>
      <Button onclick={() => route.go('script')}>Go to Script</Button>
    </div>
  {/if}
</Card>

{#if scripted && narration?.mode === 'single'}
  <Card class="convert">
    <div class="words">
      <h2>Change this book to a voice for every character</h2>
      <span class="sub">The lines and recordings stay. The speaker check then finds who says each line.</span>
    </div>
    <Button disabled={!!job} title={job ? waits(job) : undefined} onclick={convert}>Change</Button>
  </Card>
{/if}

<Card class="language">
  <label for="language">Language of the book</label>
  <select id="language" value={settings.config?.language} onchange={language}>
    {#each settings.capabilities?.languages ?? [] as name (name)}<option value={name}>{name}</option>{/each}
  </select>
</Card>

<style>
  :global(.who-reads) {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 20px;
  }
  .choices,
  .narrator {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
  }
  .choice {
    display: flex;
    gap: 14px;
    align-items: flex-start;
    padding: 16px;
    border: 1px solid var(--line);
    border-radius: 10px;
    cursor: pointer;
  }
  .on {
    border-color: var(--blue);
    background: var(--tint);
  }
  .choice input {
    width: 20px;
    height: 20px;
    margin: 0;
    flex: none;
    accent-color: var(--blue);
  }
  .choice .words {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .title {
    font-size: 16px;
    font-weight: 600;
  }
  .time {
    font-size: 14px;
    font-weight: 500;
  }
  .narrator label,
  :global(.language) label {
    display: block;
    margin-bottom: 6px;
    font-size: 14px;
    font-weight: 600;
  }
  input[type='text'],
  select {
    width: 100%;
    box-sizing: border-box;
    min-height: 44px;
    padding: 10px 12px;
    border: 1px solid #8794a5;
    border-radius: 8px;
    background: #fff;
    color: var(--ink);
    font-size: 15px;
  }
  .again {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  :global(.convert) {
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 20px;
  }
  :global(.convert) .words {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  :global(.language) {
    padding: 20px;
  }
  select {
    max-width: 320px;
  }
</style>
