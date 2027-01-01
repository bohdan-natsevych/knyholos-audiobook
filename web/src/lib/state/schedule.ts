// The one schedule of the page's requests. Each store adds its poll; App starts it.
import { Poller } from './poller'

export const schedule = new Poller()

// How many jobs are active. The jobs store sets it; the waits of the polls read it.
export const work = { active: 0 }

// A job began or ended, the window has focus, or the page changed something.
export const changed = (): void => schedule.now('project', 'settings', 'lines', 'voices', 'files')

window.addEventListener('focus', changed)
