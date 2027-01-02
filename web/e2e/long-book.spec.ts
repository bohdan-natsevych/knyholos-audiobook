// What the page costs with 5,000 lines: while they are recorded, and while nothing happens.
import type { CDPSession } from '@playwright/test'
import { expect, test } from './fixtures'

test.use({ trace: 'off' }) // it would use the processor time that is measured

interface Seen {
  longest: number // ms of one task
  drawn: number
  changed: number // of the screen; the sidebar shows the memory that is free
}

// The seconds of processor time that the browser has used.
async function processorTime(cdp: CDPSession): Promise<number> {
  const { processInfo } = await cdp.send('SystemInfo.getProcessInfo')
  return processInfo.reduce((sum, { cpuTime }) => sum + cpuTime, 0)
}

test('5,000 lines on Recording', async ({ page, app, browser }) => {
  await page.goto('about:blank') // a page that stays open would ask about a project that is gone
  await app.control('/project', { lines: 5000 })
  await page.addInitScript(() => {
    const seen = { longest: 0, drawn: 0, changed: 0 }
    Object.assign(window, { seen })
    new PerformanceObserver(list => {
      for (const { duration } of list.getEntries()) seen.longest = Math.max(seen.longest, duration)
    }).observe({ type: 'longtask', buffered: true })
    for (const type of ['paint', 'layout-shift'])
      new PerformanceObserver(list => (seen.drawn += list.getEntries().length)).observe({ type, buffered: true })
    new MutationObserver(list => (seen.changed += list.filter(({ target }) => target.parentElement?.closest('main')).length)).observe(
      document,
      { subtree: true, childList: true, characterData: true, attributes: true },
    )
  })
  const seen = () => page.evaluate(() => (window as unknown as { seen: Seen }).seen)
  const progress = page.getByRole('region', { name: 'Recording progress' })
  await page.goto(`${app.url}/#/recording`)
  await expect(progress).toContainText('0 of 5,000 lines recorded')

  await app.control('/delay', { drama3: 0.03 })
  await page.getByRole('button', { name: 'Start recording' }).click()
  await expect(progress).toContainText(/[1-9]\d\d? of 5,000 lines recorded/)
  await page.waitForTimeout(8000) // lines change all the time
  const { longest, changed } = await seen()
  expect(longest).toBeLessThan(200)
  expect(changed).toBeGreaterThan(0)

  await page.getByRole('button', { name: 'Pause recording' }).click()
  await expect(page.getByText('Paused. The recorded lines are kept.')).toBeVisible()
  await page.waitForTimeout(3000)
  const cdp = await browser.newBrowserCDPSession()
  const [before, time] = [await seen(), await processorTime(cdp)]
  await page.waitForTimeout(10_000)
  const used = (await processorTime(cdp)) - time
  const after = await seen()
  expect([after.drawn, after.changed]).toEqual([before.drawn, before.changed])
  expect(used / 10).toBeLessThan(0.02)
})
