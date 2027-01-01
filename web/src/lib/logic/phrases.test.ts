import { expect, it } from 'vitest'
import { phraseAt, phrases } from './phrases'

it('cuts a sample into phrases', () => {
  expect(phrases('Да, да. Хорошо, это около трех миль от Терандиха. Ну!').map(p => p.text))
    .toEqual(['Да, да. Хорошо, это около трех миль от Терандиха. ', 'Ну!'])
  const list = phrases('Одно длинное предложение здесь. Второе длинное предложение.')
  expect([phraseAt(list, 0, 10), phraseAt(list, 9, 10), phraseAt(list, 10, 10)]).toEqual([0, 1, 1])
})

it('keeps every character of the text at its place', () => {
  const text = '…Да! Это около трех миль от Терандиха; и все — на сегодня'
  const list = phrases(text)
  expect(list.map(p => p.text).join('')).toBe(text)
  expect(list.map(p => text.slice(p.from, p.to))).toEqual(list.map(p => p.text))
})

it('cuts only between words', () => {
  const text = 'Он вернулся домой ровно в 10:30 утра, заплатив 1,5 рубля. «Вы всё ещё ждете меня здесь?» — спросил он. Да.'
  expect(phrases(text).map(p => p.text)).toEqual([
    'Он вернулся домой ровно в 10:30 утра, ', 'заплатив 1,5 рубля. «Вы всё ещё ждете меня здесь?» ', '— спросил он. Да.',
  ])
})

it('has no phrase for an empty text, and takes the first one while the length is not known', () => {
  expect(phrases('')).toEqual([])
  expect(phraseAt(phrases('Один.'), 3, 0)).toBe(0)
})
