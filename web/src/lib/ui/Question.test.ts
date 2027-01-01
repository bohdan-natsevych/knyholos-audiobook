import { fireEvent, render, screen } from '@testing-library/svelte'
import { beforeEach, expect, it } from 'vitest'
import { questions, reset } from '../state/questions.svelte'
import Question from './Question.svelte'

beforeEach(reset)

const opener = () => {
  const button = document.createElement('button')
  document.body.append(button)
  button.focus()
  return button
}

it('asks, and gives back the focus', async () => {
  render(Question)
  const button = opener()
  const answer = questions.ask({ title: 'Delete it?', text: 'This cannot be undone.', yes: 'Delete', tell: 'Starts the text model' })
  const dialog = await screen.findByRole('dialog', { name: 'Delete it?' })
  expect(dialog.textContent).toContain('This cannot be undone.')
  expect(dialog.textContent).toContain('Starts the text model')
  await expect.poll(() => document.activeElement).toBe(screen.getByRole('button', { name: 'Cancel' }))
  await fireEvent.keyDown(dialog, { key: 'Escape' })
  expect(await answer).toBeNull()
  await expect.poll(() => document.activeElement).toBe(button)
  button.remove()
})

it('gives the values of its fields', async () => {
  render(Question)
  const answer = questions.ask({
    title: 'Check the speakers?', text: 't', yes: 'Check',
    fields: [
      { name: 'around', label: 'Look at the lines around', kind: 'tick', value: false },
      { name: 'lines', label: 'Lines', kind: 'number', value: 4, min: 1, max: 12, help: 'On each side' },
    ],
  })
  await fireEvent.click(await screen.findByRole('checkbox', { name: 'Look at the lines around' }))
  await fireEvent.click(screen.getByRole('button', { name: 'Check' }))
  expect(await answer).toEqual({ around: true, lines: 4 })
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('keeps the dialog while a number is out of its range', async () => {
  render(Question)
  let done = false
  void questions
    .ask({ title: 'q', text: 't', yes: 'Check', fields: [{ name: 'lines', label: 'Lines', kind: 'number', value: 4, max: 12 }] })
    .then(() => (done = true))
  const field = await screen.findByRole('spinbutton', { name: 'Lines' })
  await fireEvent.input(field, { target: { value: '99' } })
  await fireEvent.click(screen.getByRole('button', { name: 'Check' }))
  expect([done, screen.queryByRole('dialog') !== null]).toEqual([false, true])
})
