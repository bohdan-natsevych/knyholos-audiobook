import { describe, expect, it } from 'vitest'
import { againQuestion, deleteQuestion, loadQuestion, openQuestion, reviewQuestion } from './scriptQuestions'

describe('the questions', () => {
  it('says what a new script replaces', () => {
    expect(againQuestion({ lines: 1199, recorded: 36, note: 'Starts the text model' })).toEqual({
      title: 'Make the script again?',
      text: 'The 1,199 lines and your changes to them are replaced, and 36 recorded lines have to be recorded again. The voices stay. A backup is saved first.',
      yes: 'Make it again',
      tell: 'Starts the text model',
    })
    expect(againQuestion({ lines: 1199, recorded: 0, note: '' }).text).toBe(
      'The 1,199 lines and your changes to them are replaced. The voices stay. A backup is saved first.',
    )
  })

  const review = (edited: boolean, recorded: number) =>
    reviewQuestion({ lines: 1199, edited, recorded, note: 'Starts the text model', seconds: 1800 })

  it('tells what a check of the speakers replaces', () => {
    const start = 'The text model reads the lines again and corrects wrong speakers.'
    expect(review(false, 0).text).toBe(`${start} A backup is saved first.`)
    expect(review(true, 36).text).toBe(
      `${start} Your changes to the lines are replaced. 36 recorded lines have to be recorded again. A backup is saved first.`,
    )
    expect(review(false, 0)).toMatchObject({ title: 'Check the speakers?', yes: 'Check', tell: 'Starts the text model, about 30 minutes' })
    expect(review(false, 0).fields).toEqual([
      { name: 'around', label: 'Read the lines around each line', kind: 'tick', value: true },
      { name: 'window', label: 'Lines before and after', kind: 'number', value: 4, min: 1, max: 12 },
    ])
  })

  it('asks about another book, and about a saved version', () => {
    expect(loadQuestion('example2.epub', 'example1.txt', true)).toEqual({
      title: 'Load another book?',
      text: 'example2.epub replaces example1.txt with its script, voices, recordings and audiobook files. Saved voices stay. A backup is saved first.',
      yes: 'Load it',
    })
    expect(loadQuestion('b.txt', 'a.txt', false).text).toBe('b.txt replaces a.txt.')
    expect(openQuestion('Before the voices were made')).toEqual({
      title: 'Open “Before the voices were made”?',
      text: 'It replaces the book, script, voices, recordings and settings you have now. A backup is saved first.',
      yes: 'Open it',
    })
    expect(deleteQuestion('x')).toEqual({ title: 'Delete “x”?', text: 'This cannot be undone.', yes: 'Delete' })
  })
})
