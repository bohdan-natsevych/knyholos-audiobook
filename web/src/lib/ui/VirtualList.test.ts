import { fireEvent, render, screen } from '@testing-library/svelte'
import { createRawSnippet } from 'svelte'
import { afterAll, beforeAll, expect, it, vi } from 'vitest'
import VirtualList from './VirtualList.svelte'

beforeAll(() => Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 600 }))
afterAll(() => delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight)

const row = createRawSnippet((item: () => string) => ({ render: () => `<span>${item()}</span>` }))
const items = Array.from({ length: 5000 }, (_, i) => `row ${i}`)

it('draws only what is in view', async () => {
  const user = vi.fn()
  render(VirtualList<string>, { items, key: (item: string) => item, estimate: 60, label: 'Rows', row, onuserscroll: user })
  const drawn = () => screen.getAllByRole('listitem')
  expect(drawn().length).toBeLessThan(60)
  expect([drawn()[0]!.textContent, drawn()[0]!.getAttribute('aria-setsize'), drawn()[0]!.getAttribute('aria-posinset')]).toEqual(['row 0', '5000', '1'])
  const box = screen.getByRole('region', { name: 'Rows' })
  box.scrollTop = 60000
  await fireEvent.scroll(box)
  expect(drawn()[0]!.textContent).toBe('row 990')
  expect(drawn().length).toBeLessThan(60)
  expect(user).not.toHaveBeenCalled() // its own scrolling
  await fireEvent.wheel(box)
  await fireEvent.keyDown(box, { key: 'PageDown' })
  await fireEvent.keyDown(box, { key: 'a' })
  expect(user).toHaveBeenCalledTimes(2)
})

it('does not glide to a row when the person wants less motion', async () => {
  const scroll = vi.fn()
  HTMLElement.prototype.scrollTo = scroll
  const { component } = render(VirtualList<string>, { items, key: (item: string) => item, estimate: 60, label: 'Rows', row })
  const how = async (reduce: boolean) => {
    vi.stubGlobal('matchMedia', () => ({ matches: reduce }))
    scroll.mockClear()
    await component.show('row 8', 'start', true)
    return scroll.mock.calls[0]![0].behavior
  }
  expect([await how(false), await how(true)]).toEqual(['smooth', 'auto'])
  delete (HTMLElement.prototype as { scrollTo?: unknown }).scrollTo
  vi.unstubAllGlobals()
})

it('keeps the rows in view where they are when rows above them go', async () => {
  const { rerender } = render(VirtualList<string>, { items, key: (item: string) => item, estimate: 60, label: 'Rows', row, keepPlace: true })
  const box = screen.getByRole('region', { name: 'Rows' })
  box.scrollTop = 60030
  await fireEvent.scroll(box)
  await rerender({ items: items.slice(10) })
  expect(box.scrollTop).toBe(59430)
  await rerender({ items: items.slice(10).filter(item => item !== 'row 1000') }) // the first row in view went
  expect(box.scrollTop).toBe(59370) // the one behind it stays at its place
})
