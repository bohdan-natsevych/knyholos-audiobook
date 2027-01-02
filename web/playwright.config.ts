import { defineConfig } from '@playwright/test'
import os from 'node:os'
import path from 'node:path'

// The tests of e2e/ run the built page against the app with fake model servers: on Windows in the installed Edge, elsewhere
// in Chromium, that of Playwright or the program that CHROMIUM names.
const browser =
  process.platform === 'win32' ? { channel: 'msedge' } : { launchOptions: { executablePath: process.env.CHROMIUM || undefined } }

export default defineConfig({
  testDir: 'e2e',
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: 'list',
  outputDir: path.join(os.tmpdir(), 'knyholos-e2e'),
  use: { ...browser, headless: true, viewport: { width: 1180, height: 680 }, trace: 'retain-on-failure' },
})
