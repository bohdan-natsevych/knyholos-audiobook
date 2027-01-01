import { describe, expect, it } from 'vitest'
import { acceptUncheckedQuestion, allAgainQuestion, speakerAgainQuestion } from './recordQuestions'

const speakers = [{ label: 'КЕННЕТ', recorded: 9 }, { label: 'NARRATOR', recorded: 1 }]

describe('the questions of the Recording screen', () => {
  it('records one speaker again', () => {
    const question = speakerAgainQuestion(speakers, 'The speech model is open already')
    expect([question.title, question.text, question.tell]).toEqual(['Record one speaker again', 'Choose the speaker.', 'The speech model is open already'])
    expect(question.fields![0]).toMatchObject({
      kind: 'choice', label: 'Speaker', value: 'КЕННЕТ',
      options: [{ value: 'КЕННЕТ', text: 'Кеннет, 9 recorded lines' }, { value: 'NARRATOR', text: 'Narrator, 1 recorded line' }],
    })
    const yes = question.yes as (values: Record<string, unknown>) => string
    expect([yes({ speaker: 'КЕННЕТ' }), yes({ speaker: 'NARRATOR' })]).toEqual(['Record 9 lines again', 'Record 1 line again'])
  })

  it('records everything again', () =>
    expect(allAgainQuestion(36, 'x')).toMatchObject({
      title: 'Record everything again?', text: 'All 36 recorded lines are recorded again.', yes: 'Record again', tell: 'x',
    }))

  it('accepts recordings without a check', () =>
    expect(acceptUncheckedQuestion(12)).toMatchObject({
      title: 'Accept 12 recordings without a check?',
      text: 'They were recorded while the checks were off and go into the audiobook as they are.',
      yes: 'Accept 12',
      fields: [{ name: 'note', label: 'Note', kind: 'text', placeholder: 'Why they are fine', required: true }],
    }))
})
