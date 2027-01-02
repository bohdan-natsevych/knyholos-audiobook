<!-- What the check of the recording found, and what can be done about it. -->
<script lang="ts">
  import { send } from '../../lib/api/client'
  import type { Line } from '../../lib/api/types'
  import { CHECKS_OFF, DIFFERS, PAGE_NOTE, reasonText, sentence } from '../../lib/logic/checkTexts'
  import { checkOf, stateOf } from '../../lib/logic/lineState'
  import { count } from '../../lib/logic/numbers'
  import { checkReviews } from '../../lib/state/checkReviews.svelte'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { changed } from '../../lib/state/schedule'
  import { settings } from '../../lib/state/settings.svelte'
  import Button from '../../lib/ui/Button.svelte'
  import Icon from '../../lib/ui/Icon.svelte'

  let { line, recordWait, onrecord }: { line: Line; recordWait: string | undefined; onrecord(): void } = $props()

  const state = $derived(stateOf(line))
  const check = $derived(checkOf(line))
  const review = $derived(state === 'check' ? checkReviews.of(line) : null)
  const note = $derived(check?.accepted?.note ?? '')
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
  const unheard = $derived(
    !check || check.reason === CHECKS_OFF
      ? 'Recorded while the checks were off.'
      : sentence(check.reason ?? 'the clip was never checked'),
  )

  // A request that changes what a check says. A refusal is shown, and the lines are asked for again.
  async function act(request: () => Promise<unknown>): Promise<boolean> {
    try {
      await lines.changing(request)
    } catch (error) {
      notices.failed(error)
      checkReviews.forget(line.uid)
      await lines.refresh().catch(() => {}) // the poll asks again
      return false
    }
    changed()
    return true
  }

  const path = (what: string) => `/api/chunks/${line.uid}/${what}`

  // The take and the verdict that the user saw.
  const accept = () =>
    act(() =>
      send('POST', '/api/chunks/accept', {
        takes: { [line.uid]: { take: line.clip_version, state: check?.state ?? 'unverified' } },
        note: PAGE_NOTE,
      }),
    )
  const takeBack = () => act(() => send('DELETE', path('accept'), { take: line.clip_version }))
  const withdraw = (identifier: string, heard: string) =>
    act(() => send('DELETE', path('confirm_hearing'), { take: line.clip_version, identifier, heard }))

  async function confirm() {
    const found = review!.confirmable!
    let passed: string[] = []
    const done = await act(async () => {
      const body = { take: line.clip_version, ...found }
      passed = (await send<{ passed: string[] }>('POST', path('confirm_hearing'), body)).passed
    })
    if (done)
      notices.show({ text: `${count(passed.length, 'line passes', 'lines pass')} the check now.`, tone: 'ok', buttons: [], seconds: 8 })
  }

  // The checks that wait are one job, as in the app: a cancel ends them all. What was heard is kept.
  const listening = $derived(jobs.active.find(job => job.kind === 'clip_check'))
  async function cancelChecks() {
    await jobs.refresh().catch(() => {}) // it can have begun or ended since
    if (listening) await jobs.stop(listening)
    await lines.refresh().catch(() => {})
  }

  async function checkNow() {
    if (!(await jobs.start('/api/check_clips', { uids: [line.uid] }))) await lines.refresh().catch(() => {})
  }
</script>

{#snippet words(found: [string, string][])}
  <span class="book-type" {lang}>
    {#each found as [word, how], i (i)}<span class={{ differs: DIFFERS.has(how) }}>{word}</span>{' '}{/each}
  </span>
{/snippet}

{#snippet again()}
  <Button icon="redo" disabled={!!recordWait} title={recordWait} onclick={onrecord}>Record again</Button>
{/snippet}

{#if state === 'check'}
  {#if review}
    <div class="words">
      <span class="label">In the line</span>{@render words(review.line)}
      <span class="label">Heard</span>{@render words(review.heard)}
    </div>
  {/if}
  <div class="alert">
    <Icon name="warn" />
    <span class="why">
      {reasonText(check!)}
      {#if review?.confirmable}{review.confirmable.identifier} was heard as «{review.confirmable.heard}».{/if}
    </span>
    {@render again()}
    {#if review?.can_accept}<Button onclick={accept}>It is fine</Button>{/if}
    {#if review?.confirmable}<Button onclick={confirm}>Right in the whole book</Button>{/if}
  </div>
{:else if state === 'error'}
  <div class="alert">
    <Icon name="warn" />
    <span class="why">{line.error}</span>
    {@render again()}
  </div>
{:else if state === 'outdated'}
  <div class="plain">
    <span>The text, the speaker or the voice was changed. It is recorded again with the rest.</span>
    <Button disabled={!!recordWait} title={recordWait} onclick={onrecord}>Record now</Button>
  </div>
{:else if state === 'checking'}
  <div class="plain">
    <span>The recording is being listened to.</span>
    <Button disabled={!!listening && jobs.stopping.has(listening.id)} onclick={cancelChecks}>Cancel the check</Button>
  </div>
{:else if state === 'not_checked'}
  <div class="plain">
    <span>{unheard}</span>
    <Button disabled={!!recordWait} title={recordWait} onclick={checkNow}>Check it</Button>
    <Button onclick={accept}>Accept</Button>
  </div>
{:else if state === 'accepted'}
  <div class="plain">
    <span>You said it is fine.</span>
    {#if note && note !== PAGE_NOTE}<span class="sub">{note}</span>{/if}
    <Button kind="link" onclick={takeBack}>Take it back</Button>
  </div>
{:else if state === 'passed'}
  {#each check?.confirmed ?? [] as [identifier, heard] (identifier + heard)}
    <div class="plain">
      <span>You confirmed how {identifier} is read.</span>
      <Button kind="link" onclick={() => withdraw(identifier, heard)}>Take it back</Button>
    </div>
  {/each}
{/if}

<style>
  .words {
    display: grid;
    grid-template-columns: 76px minmax(0, 1fr);
    gap: 4px 12px;
    margin-top: 8px;
    font-size: 14px;
  }
  .words .book-type {
    font-size: 14px;
  }
  .label {
    color: var(--sub);
  }
  .differs {
    border-radius: 3px;
    background: var(--differs);
  }
  .alert,
  .plain {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 12px;
    margin-top: 8px;
    font-size: 14px;
  }
  .alert {
    padding: 8px 12px;
    border-radius: 8px;
    background: #fff1d6;
    color: #6e3c00;
  }
  .why {
    flex: 1 1 220px;
  }
  .plain {
    color: var(--sub);
  }
</style>
