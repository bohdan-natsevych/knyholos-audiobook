// The one schedule of the page's requests. Each store adds its poll; App starts it.
import type { Kind } from '../api/types'
import { Poller } from './poller'

export const schedule = new Poller()

// The kinds of the active jobs. The jobs store sets them; the polls read them.
export const work = { kinds: [] as Kind[] }

export const working = (...kinds: Kind[]): boolean => kinds.some(kind => work.kinds.includes(kind))

// A job began or ended, the window has focus, or the page changed something.
export const changed = (): void => schedule.now('project', 'settings', 'lines', 'live', 'voices', 'files', 'revisions')

window.addEventListener('focus', changed)
