import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import type { Plugin } from 'vite'

// The build holds a digest of its source, and the app's tests compare the two (PageBuildTests in
// app/test_pipeline_checks.py computes the same).
const FILES = ['index.html', 'package-lock.json', 'stamp.ts', 'svelte.config.js', 'vite.config.ts']

function sources(root: string): string[] {
  const inSrc = readdirSync(path.join(root, 'src'), { recursive: true, withFileTypes: true })
    .filter(entry => entry.isFile())
    .map(entry => path.relative(root, path.join(entry.parentPath, entry.name)).split(path.sep).join('/'))
    .filter(name => !name.startsWith('src/test/') && !name.endsWith('.test.ts'))
  return [...FILES, ...inSrc].sort()
}

function digest(root: string): string {
  const hash = createHash('sha256')
  for (const name of sources(root)) {
    // latin1 keeps every byte as it is, so that only the line ends are changed.
    const bytes = readFileSync(path.join(root, name)).toString('latin1').replaceAll('\r\n', '\n')
    hash.update(name, 'utf8').update('\0').update(bytes, 'latin1').update('\0')
  }
  return hash.digest('hex')
}

export function stamp(): Plugin {
  let root = ''
  let out = ''
  return {
    name: 'knyholos-source-stamp',
    apply: 'build',
    configResolved(config) {
      root = config.root
      out = path.resolve(config.root, config.build.outDir)
    },
    closeBundle() {
      writeFileSync(path.join(out, 'source.sha256'), digest(root) + '\n')
    },
  }
}
