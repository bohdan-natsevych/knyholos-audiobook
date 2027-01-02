// The exported files.
import { get, send } from '../api/client'
import type { ExportEntry, ExportKind, ExportsReply } from '../api/types'
import { notices } from './notices.svelte'
import { schedule, working } from './schedule'

export interface Listed {
  role: 'final' | 'preview'
  kind: ExportKind
  entry: ExportEntry
}

class Files {
  reply = $state.raw<ExportsReply | null>(null)

  // The newest first.
  list: Listed[] = $derived(
    (['final', 'preview'] as const)
      .flatMap(role =>
        Object.entries(this.reply?.[role] ?? {}).map(([kind, entry]) => ({ role, kind: kind as ExportKind, entry })),
      )
      .sort((a, b) => b.entry.created_at.localeCompare(a.entry.created_at)),
  )

  // The newest file of a kind made since `since` (seconds), null when the list does not have it yet.
  madeSince(kind: ExportKind, since: number | null): Listed | null {
    // The list has the time of the PC to the second.
    const from = ((since ?? 0) - 1) * 1000
    return this.list.find(file => file.kind === kind && new Date(file.entry.created_at).getTime() >= from) ?? null
  }

  async refresh(): Promise<void> {
    this.reply = await get<ExportsReply>('/api/exports')
  }

  async openFolder(): Promise<void> {
    try {
      await send('POST', '/api/files/open_folder')
    } catch (error) {
      notices.failed(error)
    }
  }
}

export let files = new Files()

export function reset(): void {
  files = new Files()
}

schedule.add({
  name: 'files',
  wait: () => (working('merge', 'm4b_export', 'audacity_export') ? 5000 : 60000),
  run: () => files.refresh(),
})
