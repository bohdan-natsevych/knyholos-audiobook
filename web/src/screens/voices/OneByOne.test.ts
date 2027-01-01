import { fireEvent, screen, within } from '@testing-library/svelte'
import { tick } from 'svelte'
import { beforeEach, describe, expect, it } from 'vitest'
import { heard } from '../../lib/state/heard.svelte'
import { resetAll } from '../../test/app'
import { voice } from '../../test/samples'
import { media } from '../../test/setup'
import { article, made, noVoice, posts, show } from '../../test/voices'

beforeEach(resetAll)

const rows = [
  made('АНГАВ', 5), made('БЕРГ', 4), made('ЦИВ', 3),
  voice({ name: 'АНДАН', lines: 1, has_voice: true, config: { alias_of: 'БЕРГ' } }),
]
const title = () => screen.getByRole('heading', { level: 1 }).textContent
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const oneByOne = async () => {
  const api = await show(rows)
  await press('Listen one by one')
  return api
}

describe('one voice after the other', () => {
  it('starts with the first that was not heard, and plays nothing by itself', async () => {
    heard.add('designed_voices/АНГАВ.wav')
    const api = await oneByOne()
    expect(title()).toBe('Берг')
    expect(screen.getByText('Voice 2 of 3, speaks 4 lines')).not.toBeNull()
    expect(screen.getByText('How the voice should sound')).not.toBeNull()
    expect(screen.getByRole('slider', { name: 'Position in the sample' })).not.toBeNull()
    expect(media.sound).toBeNull()
    const aside = screen.getByRole('complementary', { name: 'All voices' })
    const names = within(aside).getAllByRole('button', { pressed: false })
    expect(aside.textContent).toContain('Heard')
    expect(aside.textContent).not.toContain('Андан')
    expect(names.length).toBeGreaterThan(0)
    expect(posts(api)).toEqual([])
  })

  it('goes to the next voice that was not heard', async () => {
    await oneByOne()
    expect(title()).toBe('Ангав')
    await press('Play Ангав')
    await press('Sounds right, next voice')
    expect(heard.has('designed_voices/АНГАВ.wav')).toBe(true)
    expect(title()).toBe('Берг')
    expect(media.sound!.getAttribute('src')).toBe('/designed_voices/%D0%91%D0%95%D0%A0%D0%93.wav')
    expect(media.sound!.paused).toBe(false)
    heard.add('designed_voices/ЦИВ.wav')
    await press('Sounds right, next voice')
    await screen.findByText('All 3 voices are heard.')
    expect(article('Ангав')).not.toBeNull()
    await press('Hide this message')
    expect(screen.queryByText('All 3 voices are heard.')).toBeNull()
  })

  it('goes back to one that was left out', async () => {
    await oneByOne()
    await fireEvent.click(within(screen.getByRole('complementary', { name: 'All voices' })).getByRole('button', { name: /^Берг/ }))
    expect([title(), media.sound]).toEqual(['Берг', null])
    await press('Sounds right, next voice')
    expect(title()).toBe('Цив')
    await press('Sounds right, next voice')
    expect(title()).toBe('Ангав')
  })

  it('goes to the list, and to the panel of a voice', async () => {
    await oneByOne()
    await press('Show as list')
    expect(article('Берг')).not.toBeNull()
    await press('Listen one by one')
    await press('Edit this voice')
    await expect.poll(() => screen.queryByRole('complementary', { name: 'Edit voice' })).not.toBeNull()
    expect(screen.getByRole('complementary', { name: 'Edit voice' }).textContent).toContain('Ангав')
  })

  it('has only voices with a sound', async () => {
    const ready = voice({ name: 'ЦИВ', lines: 9, has_voice: true, config: { type: 'custom', voice: 'Ryan' } })
    await show([ready, made('БЕРГ', 4), noVoice('АНГАВ', 1, { has_voice: true, config: { type: 'custom', voice: 'Ryan' } })])
    await press('Listen one by one')
    await tick()
    expect([title(), screen.getByText('Voice 1 of 1, speaks 4 lines').textContent]).toEqual(['Берг', 'Voice 1 of 1, speaks 4 lines'])
  })
})
