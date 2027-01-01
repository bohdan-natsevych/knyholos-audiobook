import { describe, expect, it } from 'vitest'
import { reset, route } from './route.svelte'

describe('the route', () => {
  it('reads the hash and writes it', () => {
    location.hash = '#/settings/models'
    reset()
    expect([route.screen, route.section]).toEqual(['settings', 'models'])
    route.go('voices')
    expect([location.hash, route.screen, route.section]).toEqual(['#/voices', 'voices', ''])
  })

  it('shows the book for a hash that names no screen', () => {
    location.hash = '#/nothing'
    reset()
    expect(route.screen).toBe('book')
  })

  it('follows the hash that the browser changes', () => {
    reset()
    location.hash = '#/saved-voices'
    window.dispatchEvent(new HashChangeEvent('hashchange'))
    expect(route.screen).toBe('saved-voices')
  })
})
