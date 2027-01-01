import { fireEvent, render, screen } from '@testing-library/svelte'
import { beforeEach, expect, it, vi } from 'vitest'
import { live } from '../../lib/state/live.svelte'
import { project } from '../../lib/state/project.svelte'
import { resetAll } from '../../test/app'
import { book, live as liveReply } from '../../test/samples'
import BookText from './BookText.svelte'

beforeEach(resetAll)

const settle = () => new Promise(resolve => setTimeout(resolve, 100))

it('stays where the reader scrolled', async () => {
  const scroll = vi.fn()
  HTMLElement.prototype.scrollTo = scroll
  project.book = book()
  live.reply = liveReply({ stage: 'lines', book: [0, 6], parts: { done: 1, total: 4 } })
  render(BookText)
  await settle()
  expect(scroll).toHaveBeenCalled()
  expect(screen.getByText('25% done')).toBeDefined()
  expect(screen.queryByRole('button', { name: 'Back to the current place' })).toBeNull()

  await fireEvent.wheel(screen.getByRole('region', { name: 'The text of the book' }))
  scroll.mockClear()
  live.reply = liveReply({ stage: 'lines', book: [14, 24], parts: { done: 2, total: 4 } })
  await settle()
  expect(scroll).not.toHaveBeenCalled()
  expect(screen.getByText('Три  четыре.', { normalizer: s => s }).closest('p')!.dataset.now).toBe('yes')
  await fireEvent.click(screen.getByRole('button', { name: 'Back to the current place' }))
  await settle()
  expect(scroll).toHaveBeenCalled()
  delete (HTMLElement.prototype as { scrollTo?: unknown }).scrollTo
})

it('follows each run from its start, also after the book was scrolled before', async () => {
  const scroll = vi.fn()
  HTMLElement.prototype.scrollTo = scroll
  project.book = book()
  live.reply = liveReply()
  render(BookText)
  const text = screen.getByRole('region', { name: 'The text of the book' })
  await fireEvent.wheel(text)
  live.reply = liveReply({ stage: 'guide' })
  await settle()
  await fireEvent.wheel(text)
  live.reply = liveReply({ stage: 'lines', book: [0, 6], parts: { done: 1, total: 4 } })
  await settle()
  expect(scroll).toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: 'Back to the current place' })).toBeNull()

  await fireEvent.wheel(text) // stays there in this run only
  live.reply = liveReply({ parts: { done: 1, total: 4 } })
  await settle()
  scroll.mockClear()
  live.reply = liveReply({ stage: 'lines', book: [14, 24], parts: { done: 2, total: 4 } })
  await settle()
  expect(scroll).toHaveBeenCalled()
  delete (HTMLElement.prototype as { scrollTo?: unknown }).scrollTo
})

it('marks a passage of several paragraphs as one block', async () => {
  project.book = book()
  live.reply = liveReply({ stage: 'lines', book: [0, 24], parts: { done: 1, total: 4 } })
  render(BookText)
  await settle()
  const marked = [...document.querySelectorAll('[data-now=yes]')]
  expect(marked.length).toBeGreaterThan(1)
  expect(marked.map(p => [p.classList.contains('from'), p.classList.contains('to')])).toEqual(
    marked.map((_, i) => [i === 0, i === marked.length - 1]),
  )
})

it('says that the whole book is read first', () => {
  project.book = book()
  live.reply = liveReply({ stage: 'guide' })
  render(BookText)
  expect(screen.getByText('Reading the whole book')).toBeDefined()
})
