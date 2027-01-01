// The screen that the hash of the address names.
import type { Screen } from '../api/types'

const SCREENS: Screen[] = ['book', 'script', 'voices', 'recording', 'audiobook', 'saved-voices', 'settings']

class Route {
  screen = $state<Screen>('book')
  section = $state('')

  read(): void {
    const [, screen = '', section = ''] = location.hash.split('/')
    this.screen = SCREENS.includes(screen as Screen) ? (screen as Screen) : 'book'
    this.section = section
  }

  go(screen: Screen, section = ''): void {
    location.hash = section ? `#/${screen}/${section}` : `#/${screen}`
    this.read()
  }
}

export let route = new Route()
route.read()
window.addEventListener('hashchange', () => route.read())

export function reset(): void {
  route = new Route()
  route.read()
}
