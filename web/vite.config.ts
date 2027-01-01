import { svelte } from '@sveltejs/vite-plugin-svelte'
import { svelteTesting } from '@testing-library/svelte/vite'
import { defineConfig } from 'vitest/config'
import { stamp } from './stamp.ts'

// The app that `npm run dev` talks to.
const app = 'http://127.0.0.1:4200'

export default defineConfig({
  base: '/static/app/',
  plugins: [svelte(), svelteTesting(), stamp()],
  build: { outDir: '../app/static/app', emptyOutDir: true, sourcemap: false, target: 'es2023' },
  server: { proxy: Object.fromEntries(['/api', '/voicelines', '/designed_voices', '/clone_voices', '/exports'].map(path => [path, app])) },
  test: { environment: 'jsdom', setupFiles: 'src/test/setup.ts', include: ['src/**/*.test.ts'] },
})
