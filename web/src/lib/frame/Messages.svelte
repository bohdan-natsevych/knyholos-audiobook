<!-- What needs an action, above the screen. -->
<script lang="ts">
  import { count } from '../logic/numbers'
  import { progressNote, screenOf, waits } from '../logic/work'
  import { SCREEN_NAMES } from '../logic/steps'
  import { problemOf, problemText, settingOf } from '../settings/values'
  import { connection } from '../state/connection.svelte'
  import { jobs } from '../state/jobs.svelte'
  import { notices } from '../state/notices.svelte'
  import { project } from '../state/project.svelte'
  import { route } from '../state/route.svelte'
  import { scriptChecks } from '../state/scriptChecks.svelte'
  import { settings } from '../state/settings.svelte'
  import Notice, { type Action } from '../ui/Notice.svelte'

  const status = $derived(project.status)
  const interrupted = $derived(status?.interrupted_open)
  const earlier = $derived(status?.earlier_run ? jobs.active.find(j => ['script', 'review', 'persona'].includes(j.kind)) : undefined)
  const problems = $derived(settings.problems)

  const clock = (iso: string | null) =>
    iso ? new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : ''

  const versions: Action = { text: 'Show saved versions', press: () => route.go('book') }

  const interruption = $derived.by((): { text: string; buttons: Action[] } | null => {
    if (!interrupted) return null
    const { revision, backup, upload, started_at } = interrupted
    const openBackup: Action[] = backup
      ? [{ text: `Open the backup of ${clock(started_at)}`, press: () => void project.open(backup) }]
      : []
    if (upload)
      return { text: `Loading ${upload} was interrupted. Open the backup, then load the book again.`, buttons: openBackup }
    if (!revision) return { text: 'Opening a version was interrupted. Open a version to go on.', buttons: [versions] }
    return {
      text: `Opening “${revision}” was interrupted. Open a version to go on.`,
      buttons: [{ text: 'Open it again', press: () => void project.open(revision) }, ...(backup !== revision ? openBackup : [])],
    }
  })

</script>

<div class="messages">
  {#if connection.lost}<Notice text="Knyholos does not answer. Start it again, and this page goes on." />{/if}
  {#if interruption}
    <Notice text={interruption.text} buttons={interruption.buttons} />
  {:else if status}
    {#if earlier}
      {const progress = $derived(earlier.progress ? `: ${progressNote(earlier)}.` : '.')}
      <Notice
        text="{earlier.title} still runs from the last start of Knyholos{progress}"
        buttons={[
          { text: `Go to ${SCREEN_NAMES[screenOf(earlier.kind)]}`, press: () => route.go(screenOf(earlier.kind)) },
          { text: 'Stop', press: () => void jobs.stop(earlier), disabled: jobs.stopping.has(earlier.id) },
        ]}
      />
    {/if}
    {#if problems.length}
      <Notice
        text="{count(problems.length, 'setting')} cannot be used: {problems.map(problemText).join(', ')}."
        buttons={[{ text: 'Open Settings', press: () => route.go('settings', settingOf(problemOf(problems[0]!).key)?.section) }]}
      />
    {/if}
    {#if status.error}<Notice text={status.error} buttons={[versions]} />{/if}
    {#if status.waiting_answers}
      <Notice
        text="The answers for the missing speakers are not in the lines yet."
        buttons={[{ text: 'Put them in', press: () => void scriptChecks.askAgain(), disabled: !!jobs.shown, title: jobs.shown ? waits(jobs.shown) : undefined }]}
      />
    {/if}
  {/if}
  {#each notices.list as notice (notice.id)}
    <Notice text={notice.text} tone={notice.tone} buttons={notice.buttons} onclose={() => notices.close(notice.id)} />
  {/each}
</div>

<style>
  .messages {
    flex: none;
  }
  .messages > :global(*) {
    margin: 10px 32px 0;
  }
</style>
