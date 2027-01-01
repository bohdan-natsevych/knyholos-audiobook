<!-- "More": recording and checking again, and accepting what was never checked. -->
<script lang="ts">
  import { send } from '../../lib/api/client'
  import { checkOf, isRecorded, stateOf } from '../../lib/logic/lineState'
  import { acceptUncheckedQuestion, allAgainQuestion, speakerAgainQuestion } from '../../lib/logic/recordQuestions'
  import { planNote } from '../../lib/logic/work'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { lines } from '../../lib/state/lines.svelte'
  import { models } from '../../lib/state/models.svelte'
  import { notices } from '../../lib/state/notices.svelte'
  import { questions } from '../../lib/state/questions.svelte'
  import { changed } from '../../lib/state/schedule'
  import MenuButton from '../../lib/ui/MenuButton.svelte'

  let {
    blocked,
    wait,
    onrecord,
  }: {
    blocked: boolean // something stands in the way of a recording
    wait: string | undefined // why no work can start now
    onrecord(uids: () => string[]): void
  } = $props()

  const recorded = $derived(lines.all.filter(isRecorded))
  const speakers = $derived(
    lines.speakers
      .map(s => ({ label: s.label, recorded: recorded.filter(line => line.speaker === s.label).length }))
      .filter(s => s.recorded),
  )
  const unchecked = $derived(recorded.filter(line => stateOf(line) === 'not_checked'))
  const note = () => planNote(models.planOf('record'), models.reply?.models ?? [])

  async function oneSpeaker() {
    const answers = await questions.ask(speakerAgainQuestion(speakers, note()))
    if (answers) onrecord(() => recorded.filter(line => line.speaker === answers.speaker).map(line => line.uid))
  }

  async function everything() {
    if (await questions.ask(allAgainQuestion(recorded.length, note()))) onrecord(() => recorded.map(line => line.uid))
  }

  async function acceptUnchecked() {
    // The takes that the question counts.
    const takes = Object.fromEntries(
      unchecked.map(line => [line.uid, { take: line.clip_version, state: checkOf(line)?.state ?? 'unverified' }]),
    )
    const answers = await questions.ask(acceptUncheckedQuestion(unchecked.length))
    if (!answers) return
    try {
      await lines.changing(() => send('POST', '/api/chunks/accept', { takes, note: String(answers.note).trim() }))
    } catch (error) {
      notices.failed(error)
      await lines.refresh().catch(() => {}) // the poll asks again
      return
    }
    changed()
  }

  const items = $derived([
    {
      title: 'Record one speaker again',
      note: 'Every line of a speaker you choose',
      disabled: blocked || !speakers.length,
      press: () => void oneSpeaker(),
    },
    {
      title: 'Record everything again',
      note: 'All recorded lines',
      disabled: blocked || !recorded.length,
      press: () => void everything(),
    },
    {
      title: 'Check all recordings again',
      note: 'Listens to every recorded line',
      disabled: !recorded.length,
      press: () => void jobs.start('/api/check_clips', { again: true }),
    },
    {
      title: 'Accept recordings without a check',
      note: 'Recorded while the checks were off',
      disabled: !unchecked.length,
      press: () => void acceptUnchecked(),
    },
  ])
</script>

<MenuButton label="More" {items} disabled={!!wait} title={wait} />
