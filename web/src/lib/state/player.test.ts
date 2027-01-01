import { beforeEach, expect, it, vi } from 'vitest'
import { resetAll } from '../../test/app'
import { media } from '../../test/setup'
import { heard } from './heard.svelte'
import { notices } from './notices.svelte'
import { clipUrl, player, type Track } from './player.svelte'

beforeEach(resetAll)

const track = (key: string, change: Partial<Track> = {}): Track => ({ key, src: `/${key}.wav`, length: 10, ...change })

// The sound of the page is at `at` seconds.
function reached(at: number) {
  media.sound!.currentTime = at
  media.sound!.dispatchEvent(new Event('timeupdate'))
}

it('plays one sound at a time', () => {
  expect(media.sound).toBeNull() // no sound before the first press
  player.toggle(track('a'))
  const sound = media.sound!
  expect([player.key, player.playing, sound.paused]).toEqual(['a', true, false])
  reached(3)
  expect(player.at).toBe(3)

  player.toggle(track('b'))
  expect([player.key, player.playing, player.at, sound.currentTime]).toEqual(['b', true, 0, 0])
  expect(media.sound).toBe(sound) // one for the whole page

  reached(2)
  player.toggle(track('b'))
  expect([player.playing, sound.paused, player.at]).toEqual([false, true, 2])
  player.toggle(track('b'))
  expect([player.playing, sound.paused, player.at, sound.currentTime]).toEqual([true, false, 2, 2])
})

it('takes another file under the same key from its start', () => {
  player.toggle(track('a'))
  reached(3)
  player.toggle(track('a', { src: '/new.wav' }))
  expect([player.src, player.playing, player.at]).toEqual(['/new.wav', true, 0])
})

it('says the length of the file once it is known', () => {
  player.toggle(track('a', { length: undefined }))
  expect(player.length).toBe(0)
  ;(media.sound as unknown as { duration: number }).duration = 12.5
  media.sound!.dispatchEvent(new Event('durationchange'))
  expect(player.length).toBe(12.5)
})

it('says when a clip cannot be played', () => {
  player.toggle(track('a'))
  media.sound!.dispatchEvent(new Event('error'))
  media.sound!.dispatchEvent(new Event('error'))
  expect(notices.list.map(n => [n.text, n.tone])).toEqual([
    ['This recording cannot be played: the file is missing or damaged.', 'bad'],
  ])
  expect([player.playing, player.key]).toEqual([false, null])
})

it('remembers a clip that was heard to its end', () => {
  const ended = vi.fn()
  player.toggle(track('a', { clip: 'designed_voices/a.wav' }))
  reached(5)
  player.pause()
  expect(heard.has('designed_voices/a.wav')).toBe(false)
  player.toggle(track('a', { clip: 'designed_voices/a.wav' }))
  reached(9)
  expect(heard.has('designed_voices/a.wav')).toBe(true) // 90% of it

  player.toggle(track('b', { clip: 'designed_voices/b.wav', ended }))
  media.sound!.dispatchEvent(new Event('ended'))
  expect([heard.has('designed_voices/b.wav'), player.playing, player.at, player.key]).toEqual([true, false, 0, 'b'])
  expect(ended).toHaveBeenCalledTimes(1)
})

it('keeps the clips that were heard in the browser, the last 2,000', async () => {
  for (let n = 0; n < 2001; n++) heard.add(`c${n}`)
  heard.add('c2000')
  expect([heard.has('c0'), heard.has('c1'), heard.has('c2000')]).toEqual([false, true, true])
  const kept = JSON.parse(localStorage.getItem('knyholos.heard')!)
  expect([kept.length, kept[0], kept.at(-1)]).toEqual([2000, 'c1', 'c2000'])
})

it('reads what was heard before, and nothing of a damaged note', async () => {
  const { reset } = await import('./heard.svelte')
  localStorage.setItem('knyholos.heard', '["x.wav"]')
  reset()
  expect((await import('./heard.svelte')).heard.has('x.wav')).toBe(true)
  localStorage.setItem('knyholos.heard', '{not a list')
  reset()
  expect((await import('./heard.svelte')).heard.has('x.wav')).toBe(false)
})

it('goes on where the slider is put, and stops the sound of a clip that is gone', () => {
  player.toggle(track('a'))
  player.seek('a', 4)
  expect([player.at, media.sound!.currentTime]).toEqual([4, 4])
  player.seek('b', 7) // not the sound that is on
  expect([player.at, media.sound!.currentTime]).toEqual([4, 4])
  player.forget('b')
  expect(player.playing).toBe(true)
  player.forget('a')
  expect([player.playing, player.key, player.src, media.sound!.paused]).toEqual([false, null, null, true])
})

it('makes addresses of clips', () => {
  expect(clipUrl('designed_voices/КЕННЕТ #1.wav')).toBe('/designed_voices/%D0%9A%D0%95%D0%9D%D0%9D%D0%95%D0%A2%20%231.wav')
  expect(clipUrl('clone_voices\\what? 100%.wav')).toBe('/clone_voices/what%3F%20100%25.wav')
  expect(clipUrl('C:\\voices\\a.wav')).toBeNull()
  expect(clipUrl('/home/me/a.wav')).toBeNull()
  expect(clipUrl('\\\\server\\share\\a.wav')).toBeNull()
})
