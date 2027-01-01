import { expect, it } from 'vitest'
import * as ask from './voiceQuestions'

it('asks before a voice or a description is replaced', () => {
  expect(ask.samePersonQuestion('Андан', 'Ангав', 3)).toEqual(
    { title: 'Use the voice of Ангав for Андан?', text: '3 recorded lines are recorded again with it.', yes: 'Use it' })
  expect(ask.changeQuestion(['Кеннет'], 1)).toEqual(
    { title: 'Change the voice of Кеннет?', text: '1 recorded line is recorded again with it.', yes: 'Change' })
  expect(ask.designChangeQuestion(['Кеннет', 'Берг'], 7)).toEqual({
    title: 'Change the voice of Кеннет and Берг?', text: '7 recorded lines are recorded again with it. A backup is saved first.',
    yes: 'Change',
  })
  expect(ask.designChangeQuestion(['Кеннет'], 0).text).toBe('A backup is saved first.')
})

it('asks before all voices are made or described again', () => {
  expect(ask.makeAllQuestion(19, 'Closes the text model, starts the voice model')).toEqual({
    title: 'Make all 19 voices again?', text: 'Every voice gets a new version. You compare it with the current one and choose.',
    yes: 'Make 19 versions', tell: 'Closes the text model, starts the voice model',
  })
  expect(ask.makeAllQuestion(1, '').title).toBe('Make the voice again?')
  expect(ask.describeAgainQuestion(19, 'Starts the text model')).toEqual({
    title: 'Describe all voices again?',
    text: 'New descriptions replace the 19 you have, also those you edited. The voices stay until you make new versions. A backup is saved first.',
    yes: 'Describe again', tell: 'Starts the text model',
  })
  expect(ask.describeAgainQuestion(1, '').text).toBe(
    'A new description replaces the one you have, also if you edited it. The voices stay until you make new versions. A backup is saved first.')
})

it('asks for the name of a voice that is kept, and before a saved voice is deleted', () => {
  expect(ask.keepQuestion('Кеннет')).toEqual({
    title: 'Keep this voice for other books', text: '', yes: 'Keep it',
    fields: [{ name: 'name', label: 'Name', kind: 'text', value: 'Кеннет' }],
  })
  expect(ask.deleteSavedQuestion('Lady Narrator')).toEqual({
    title: 'Delete Lady Narrator?', text: 'Voices of this book that use it keep their sound. This cannot be undone.', yes: 'Delete',
  })
})
