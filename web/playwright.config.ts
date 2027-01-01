import { defineConfig } from '@playwright/test'
import os from 'node:os'
import path from 'node:path'

// The tests of e2e/ run the built page against the app with fake model servers, in the Edge of this PC.
export default defineConfig({
  testDir: 'e2e',
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: 'list',
  outputDir: path.join(os.tmpdir(), 'knyholos-e2e'),
  use: { channel: 'msedge', headless: true, viewport: { width: 1180, height: 680 }, trace: 'retain-on-failure' },
})
