// What the page uses and jsdom does not have.
const dialog = HTMLDialogElement.prototype
if (!dialog.showModal) {
  dialog.showModal = function (this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  dialog.close = function (this: HTMLDialogElement) {
    this.removeAttribute('open')
    this.dispatchEvent(new Event('close'))
  }
}

globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
}

window.matchMedia ??= (query: string) =>
  ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent: () => false,
  })

// A sound that plays nothing: `currentTime` and `duration` can be set, and a test sends the events. `media.sound` is the
// one that was played last.
export const media: { sound: HTMLMediaElement | null } = { sound: null }

const states = new WeakMap<HTMLMediaElement, { paused: boolean; at: number; duration: number }>()
function state(sound: HTMLMediaElement) {
  let own = states.get(sound)
  if (!own) states.set(sound, (own = { paused: true, at: 0, duration: NaN }))
  return own
}
Object.defineProperties(HTMLMediaElement.prototype, {
  paused: { configurable: true, get(this: HTMLMediaElement) { return state(this).paused } },
  currentTime: {
    configurable: true,
    get(this: HTMLMediaElement) { return state(this).at },
    set(this: HTMLMediaElement, at: number) { state(this).at = at },
  },
  duration: {
    configurable: true,
    get(this: HTMLMediaElement) { return state(this).duration },
    set(this: HTMLMediaElement, duration: number) { state(this).duration = duration },
  },
})
HTMLMediaElement.prototype.play = function (this: HTMLMediaElement) {
  state(this).paused = false
  media.sound = this
  return Promise.resolve()
}
HTMLMediaElement.prototype.pause = function (this: HTMLMediaElement) {
  state(this).paused = true
}
HTMLMediaElement.prototype.load = function () {}
