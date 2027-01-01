import { fireEvent, render, screen } from '@testing-library/svelte'
import { beforeEach, expect, it } from 'vitest'
import { resetAll } from '../../test/app'
import { checks } from '../state/checks.svelte'
import { route } from '../state/route.svelte'
import Footer from './Footer.svelte'

beforeEach(resetAll)

const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))

it('goes through what has to be checked', async () => {
  const shown: string[] = []
  render(Footer)
  expect(screen.queryByText(/To check/)).toBeNull()
  const show = (id: string) => void shown.push(id)
  checks.set(['a', 'b', 'c'], show)
  await screen.findByText('To check: 3')
  await press('Next')
  await screen.findByText('To check: 1 of 3')
  await press('Next')
  checks.set(['a', 'c'], show) // b is decided
  await screen.findByText('To check: 2')
  await press('Next') // c, behind b
  await press('Next')
  await fireEvent.keyDown(window, { key: 'ArrowDown', altKey: true })
  await fireEvent.keyDown(window, { key: 'ArrowUp', altKey: true })
  await press('Previous')
  expect(shown).toEqual(['a', 'b', 'c', 'a', 'c', 'a', 'c'])
})

it('goes back and on, and shows the log', async () => {
  route.go('script')
  render(Footer)
  expect((screen.getByRole('button', { name: 'Continue to Voices' }) as HTMLButtonElement).disabled).toBe(true)
  expect(screen.getByText('Voices opens when the script is ready.')).toBeDefined()
  await press('Show log')
  expect(screen.getByRole('button', { name: 'Hide log' }).getAttribute('aria-expanded')).toBe('true')
  await press('Back to Book')
  expect(route.screen).toBe('book')
})
