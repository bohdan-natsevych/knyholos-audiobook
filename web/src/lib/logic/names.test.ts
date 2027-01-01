import { describe, expect, it } from 'vitest'
import { displayName, inkOf, labelFor } from './names'

describe('names', () => {
  it.each([
    ['NARRATOR', 'Narrator'],
    ['КЕННЕТ', 'Кеннет'],
    ['ЗАВЕР БЕВЛАС', 'Завер Бевлас'],
    ['БАЛЕННДИТ', 'Баленндит'],
    ['БАЛЕНН-ДИТ-ВАРЕС', 'Баленн-дит-Варес'],
    ['ХЕНВЕР-ГАФ-КЛАНУТ', 'Хенвер-гаф-Кланут'],
    ['Anna Pavlovna', 'Anna Pavlovna'],
    ['MR. BENNET', 'Mr. Bennet'],
  ])('%s is shown as %s', (label, shown) => expect(displayName(label)).toBe(shown))

  it.each([
    ['берг', ['КЕННЕТ', 'БЕРГ'], 'БЕРГ'],
    [' Берг ', ['КЕННЕТ', 'БЕРГ'], 'БЕРГ'],
    ['Анна', ['КЕННЕТ', 'БЕРГ'], 'АННА'],
    ['Анна', ['NARRATOR', 'Lev'], 'Анна'],
    ['anna', [], 'anna'],
  ])('the typed %s among %j is %s', (typed, labels, label) => expect(labelFor(typed, labels)).toBe(label))

  it('gives the narrator and the first three speakers their own colour', () => {
    const labels = ['A', 'NARRATOR', 'B', 'C', 'D']
    expect(labels.map(l => inkOf(l, labels))).toEqual(['var(--blue)', 'var(--sub)', '#8A4B00', '#7A2E8C', 'var(--ink)'])
    expect(inkOf('Z', labels)).toBe('var(--ink)')
  })
})
