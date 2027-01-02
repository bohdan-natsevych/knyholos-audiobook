<!-- The finished files and previews, and the folder that they are put into. -->
<script lang="ts">
  import { untrack } from 'svelte'
  import { send } from '../../lib/api/client'
  import { clipUrl } from '../../lib/logic/clips'
  import { FILE_OF, fileSize, fileTime } from '../../lib/logic/finals'
  import { count, num, when } from '../../lib/logic/numbers'
  import { files } from '../../lib/state/files.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { player } from '../../lib/state/player.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Icon from '../../lib/ui/Icon.svelte'
  import PlayButton from '../../lib/voices/PlayButton.svelte'

  const folder = $derived(files.reply?.folder ?? null)
  // The kinds whose export runs now: their copies are not noted yet.
  const making = $derived(jobs.active.map(job => FILE_OF[job.kind]))

  const FOLDER = 'Folder for audiobooks and previews'

  async function changeFolder() {
    const answers = await questions.ask({
      title: 'Change the folder',
      text: '',
      yes: 'Change',
      fields: [{ name: 'folder', label: FOLDER, kind: 'text', value: folder ?? '' }],
    })
    const chosen = String(answers?.folder ?? '').trim()
    if (!chosen || chosen === folder) return
    const asked = { title: `Change the folder to ${chosen}?`, yes: 'Change' }
    if (await settings.save({ files: { audiobook_folder: chosen } }, asked)) await files.refresh().catch(() => {})
  }

  async function openFolder() {
    try {
      await send('POST', '/api/files/open_folder')
    } catch (error) {
      notices.failed(error)
    }
  }

  // The sound of a file that is gone stops.
  $effect(() => {
    const listed = files.list.map(file => clipUrl(file.entry.path))
    untrack(() => {
      if (player.key?.startsWith('export:') && !listed.includes(player.src)) player.forget(player.key)
    })
  })
</script>

<Card class="files" aria-label="Your files">
  <div class="head">
    <h2>Your files</h2>
    {#if folder}
      <span class="sub">{folder}</span>
      <Button kind="link" onclick={changeFolder}>Change</Button>
    {/if}
    <span class="space"></span>
    {#if files.reply?.can_open_folder}<Button icon="folder" onclick={openFolder}>Open folder</Button>{/if}
  </div>
  {#each files.list as { role, kind, entry } (role + kind)}
    <div class="file" data-file>
      {#if kind === 'audacity'}
        <span class="no-play"></span>
      {:else}
        <PlayButton track={{ key: `export:${role}:${kind}`, src: clipUrl(entry.path)! }} name={entry.file_name} tone="tint" />
      {/if}
      <div class="what">
        <div class="name">{entry.file_name}</div>
        <div class="sub">{when(entry.created_at)}, {fileTime(entry.duration_s)}, {fileSize(entry.size)}</div>
        {#if entry.folder_problem}
          <div class="problem">There is no copy in the folder: {entry.folder_problem}</div>
        {:else if !entry.saved_as && !making.includes(kind)}
          <div class="problem">The copy in the folder is gone.</div>
        {/if}
      </div>
      <span class="role">{role === 'final' ? 'Final' : 'Preview'}</span>
      <div class="state">
        <span class={{ good: entry.current, old: !entry.current }}>{entry.current ? 'Up to date' : entry.outdated}</span>
        {#if role === 'preview' && entry.lines !== undefined}
          <span class="sub">{num(entry.lines)} of {count(entry.total ?? 0, 'line')}</span>
        {/if}
      </div>
      <a class="download" href="/api/exports/{role}/{kind}/download" download><Icon name="save" />Download</a>
    </div>
  {/each}
</Card>

<style>
  :global(.files) {
    overflow: hidden;
    flex: none;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px 20px;
  }
  .space {
    margin-left: auto;
  }
  .file {
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 12px 20px;
    border-top: 1px solid var(--line);
  }
  .no-play {
    width: 44px;
    flex: none;
  }
  .what {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .name {
    font-weight: 600;
  }
  .problem {
    font-size: 13px;
    color: var(--warn);
  }
  .role {
    width: 70px;
    flex: none;
    font-size: 14px;
  }
  .state {
    width: 230px;
    flex: none;
    display: flex;
    flex-direction: column;
    font-size: 14px;
    font-weight: 500;
  }
  .good {
    color: var(--ok);
  }
  .old {
    color: var(--warn);
  }
  .download {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 16px;
    border: 1px solid #aeb9c6;
    border-radius: 8px;
    color: var(--ink);
    font-size: 15px;
    font-weight: 500;
    text-decoration: none;
    white-space: nowrap;
  }
</style>
