<!-- Under the description: make the voice, or compare a new version with the current one. -->
<script lang="ts">
  import { count } from '../../../lib/logic/numbers'
  import { clipUrl } from '../../../lib/logic/clips'
  import { changeQuestion, keepQuestion } from '../../../lib/logic/voiceQuestions'
  import { presetName, trackOf, works, type Row } from '../../../lib/logic/voiceRows'
  import { planNote, waits } from '../../../lib/logic/work'
  import { jobs } from '../../../lib/state/jobs.svelte'
  import { models } from '../../../lib/state/models.svelte'
  import { notices } from '../../../lib/state/notices.svelte'
  import { questions } from '../../../lib/state/questions.svelte'
  import { voiceDraft } from '../../../lib/state/voiceDraft.svelte'
  import { voices } from '../../../lib/state/voices.svelte'
  import Button from '../../../lib/ui/Button.svelte'
  import Take from './Take.svelte'

  let { row, onclose, onrefused }: { row: Row; onclose(): void; onrefused(detail: string): void } = $props()

  const exists = $derived(row.source !== 'same' && works(row))
  const making = $derived(voices.making(row.label))
  const wait = $derived(jobs.shown ? waits(jobs.shown) : undefined)
  const note = $derived(wait ?? planNote(models.planOf('create'), models.reply?.models ?? []))
  const off = $derived(!voiceDraft.filled || !!jobs.shown)
  const version = $derived(row.voice.version)
  const versionTrack = $derived.by(() => {
    const src = version && clipUrl(version.ref_audio)
    return version && src
      ? { key: `version:${row.label}`, src, length: version.seconds ?? 0, clip: version.ref_audio }
      : null
  })
  const keepable = $derived(row.source !== 'same' && row.voice.config.type === 'clone' && !!row.voice.config.ref_audio)

  const cost = $derived.by(() => {
    const lines = count(row.recorded, `recorded line of ${row.name} is`, `recorded lines of ${row.name} are`)
    return `If you use it, ${lines} recorded again at the next start of Recording.`
  })

  // A ready-made voice has no sample to hear.
  const ready = $derived(row.voice.config.type === 'custom' && row.voice.config.voice
    ? `Ready-made voice, ${presetName(row.voice.config.voice)}`
    : undefined)

  async function create() {
    if (!(await voiceDraft.flush())) return
    const { label, name, recorded } = row
    // A voice that is replaced, not one that gets a version beside it: its recorded lines are recorded again.
    if (!exists && row.voice.has_voice && recorded && !(await questions.ask(changeQuestion([name], recorded)))) return
    if (row.voice.config.alias_of && !(await voices.save({ [label]: { alias_of: null } }, onrefused))) return
    await voices.create([label])
  }

  async function useNew() {
    await voiceDraft.flush()
    const { name, recorded } = row
    if (!(await voices.useVersion(row.label))) return
    const again = recorded ? ` ${count(recorded, 'recorded line waits', 'recorded lines wait')} to be recorded again.` : ''
    notices.show({ text: `${name} has the new voice.${again}`, tone: 'plain', buttons: [], seconds: 8 })
  }

  async function keepOld() {
    await voiceDraft.flush()
    await voices.dropVersion(row.label)
  }

  async function keep() {
    await voiceDraft.flush()
    const label = row.label
    const answers = await questions.ask(keepQuestion(row.name))
    const name = String(answers?.name ?? '').trim()
    if (!name || !(await voices.keep(label, name))) return
    notices.show({ text: `${name} is in Saved voices now.`, tone: 'ok', buttons: [], seconds: 8 })
  }
</script>

<div class="pin">
  {#if !exists}
    <p>No audio yet</p>
    {#if making}
      <div class="busy" role="status">Creating this voice. See the progress at the top.</div>
    {:else}
      <div class="buttons">
        <Button class="grow" disabled={off} title={wait} onclick={() => void create()}>Create only this voice</Button>
        <Button kind="primary" onclick={onclose}>Done</Button>
      </div>
      <span class="small">{note}</span>
    {/if}
  {:else}
    <Take track={trackOf(row)} name="the current voice of {row.name}" title="Current voice" note={ready}>
      {#if version}<Button onclick={() => void keepOld()}>Keep this one</Button>{/if}
    </Take>
    {#if version}
      <Take track={versionTrack} name="the new version of {row.name}" title="New version">
        <Button kind="primary" onclick={() => void useNew()}>Use this one</Button>
      </Take>
      {#if row.recorded}<span class="small">{cost}</span>{/if}
    {/if}
    {#if making}
      <div class="busy" role="status">Making a new version. See the progress at the top.</div>
    {:else}
      <Button icon="redo" disabled={off} title={wait} onclick={() => void create()}>Make a new version</Button>
      <span class="small">{note}</span>
      {#if keepable}<Button kind="link" class="keep" onclick={() => void keep()}>Keep this voice for other books</Button>{/if}
    {/if}
  {/if}
</div>

<style>
  .pin {
    flex: none;
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 12px 24px;
    border-top: 1px solid var(--line);
  }
  p {
    margin: 0;
    font-size: 14px;
  }
  .buttons {
    display: flex;
    gap: 8px;
  }
  .buttons :global(.grow) {
    flex: 1;
  }
  .small {
    font-size: 13px;
    color: var(--sub);
  }
  .busy {
    min-height: 44px;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: 8px;
    background: var(--mark);
    font-size: 14px;
  }
  .pin :global(.keep) {
    align-self: flex-start;
  }
</style>
