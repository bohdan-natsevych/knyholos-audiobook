import { fireEvent, render, screen } from '@testing-library/svelte'
import { tick } from 'svelte'
import { beforeEach, expect, it } from 'vitest'
import { resetAll } from '../../test/app'
import { media } from '../../test/setup'
import { player } from '../state/player.svelte'
import PlayButton from './PlayButton.svelte'
import Position from './Position.svelte'
import Sample from './Sample.svelte'
import Words from './Words.svelte'

beforeEach(resetAll)

const TEXT = 'Одно длинное предложение здесь. Второе длинное предложение.'
const track = { key: 'voice:A', src: '/a.wav', length: 10 }

async function reached(at: number) {
  media.sound!.currentTime = at
  media.sound!.dispatchEvent(new Event('timeupdate'))
  await tick()
}

const marked = (root: Element) => [...root.querySelectorAll('.now')].map(e => e.textContent).join('')

it('names its button after the voice and shows what the sound does', async () => {
  render(PlayButton, { track, name: 'Кеннет', size: 72 })
  await fireEvent.click(screen.getByRole('button', { name: 'Play Кеннет' }))
  expect(player.key).toBe('voice:A')
  await fireEvent.click(screen.getByRole('button', { name: 'Pause Кеннет' }))
  expect(player.playing).toBe(false)
  expect(screen.getByRole('button', { name: 'Play Кеннет' })).not.toBeNull()
})

it('cannot play without a clip', () => {
  render(PlayButton, { track: null, name: 'Кеннет' })
  expect((screen.getByRole('button', { name: 'Play Кеннет' }) as HTMLButtonElement).disabled).toBe(true)
})

it('marks the phrase that is read, only where it is played', async () => {
  const mine = render(Sample, { text: TEXT, trackKey: 'voice:A', length: 10 })
  const other = render(Sample, { text: TEXT, trackKey: 'voice:B', length: 10 })
  expect(mine.container.textContent).toContain(TEXT)
  expect(marked(mine.container)).toBe('')
  player.toggle(track)
  await reached(9)
  expect(marked(mine.container)).toBe('Второе длинное предложение.')
  expect(marked(other.container)).toBe('')
  expect(mine.container.querySelector('p')!.getAttribute('lang')).toBe('ru')
})

it('marks words that were heard differently, also in the phrase that is read', async () => {
  const words: [string, string][] = [
    ['Одно', 'same'], ['длинное', 'missing'], ['предложение', 'similar'], ['здесь.', 'same'],
    ['Второе', 'uncertain'], ['длинное', 'same'], ['предложение.', 'extra'],
  ]
  const { container } = render(Sample, { text: TEXT, trackKey: 'voice:A', length: 10, words })
  const differs = () => [...container.querySelectorAll('.differs')].map(e => [e.textContent, e.getAttribute('title')])
  expect(differs()).toEqual([
    ['длинное', 'Heard differently'], ['предложение', 'Heard differently'], ['Второе', 'Heard differently'],
    ['предложение.', 'Heard differently'],
  ])
  player.toggle(track)
  await reached(1)
  expect(marked(container)).toBe('Одно длинное предложение здесь. ')
  expect(container.querySelector('.now .differs')!.textContent).toBe('длинное')
  expect(container.textContent).toContain(TEXT)
})

it('marks the same words after a time and a closing quote', () => {
  const text = 'Он вернулся домой ровно в 10:30 утра. «Вы всё ещё ждете меня здесь?» — спросил он.'
  const words = text.split(' ').map((word): [string, string] => [word, ['утра.', 'спросил'].includes(word) ? 'missing' : 'same'])
  const { container } = render(Sample, { text, trackKey: 'voice:A', length: 10, words })
  expect([...container.querySelectorAll('.differs')].map(e => e.textContent)).toEqual(['утра.', 'спросил'])
})

it('lists words with those that differ marked', () => {
  const { container } = render(Words, {
    words: [['Он', 'same'], ['пошёл', 'missing'], ['—', ''], ['домой', 'before']],
  })
  expect(container.textContent).toBe('Он пошёл — домой')
  expect([...container.querySelectorAll('.differs')].map(e => e.textContent)).toEqual(['пошёл', 'домой'])
  expect(container.querySelector('.differs')!.getAttribute('title')).toBe('Heard differently')
})

it('shows where the sound is and moves in it', async () => {
  render(Position, { trackKey: 'voice:A', length: 12 })
  const range = screen.getByRole('slider', { name: 'Position in the sample' }) as HTMLInputElement
  expect([range.disabled, screen.getByText('0:00 / 0:12').textContent]).toEqual([true, '0:00 / 0:12'])
  player.toggle({ ...track, length: 12 })
  await reached(4)
  expect([range.disabled, range.value, range.max]).toEqual([false, '4', '12'])
  expect(screen.getByText('0:04 / 0:12')).not.toBeNull()
  await fireEvent.input(range, { target: { value: '8' } })
  expect(media.sound!.currentTime).toBe(8)
})
