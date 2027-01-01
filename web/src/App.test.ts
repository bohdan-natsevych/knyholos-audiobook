import { render, screen } from '@testing-library/svelte'
import { expect, it } from 'vitest'
import App from './App.svelte'

it('has the steps', () => {
  render(App)
  expect(screen.getByRole('navigation', { name: 'Steps' })).toBeDefined()
})
