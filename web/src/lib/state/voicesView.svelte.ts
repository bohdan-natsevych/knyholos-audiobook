// What the Voices screen shows: the list, one voice at a time, or the choice of the voices to make again; and the panel
// that edits one voice.
import type { Row } from '../logic/voiceRows'
import { voiceDraft } from './voiceDraft.svelte'

class VoicesView {
  mode = $state<'list' | 'one' | 'choose'>('list')
  edit = $state<string | null>(null) // the speaker of the panel
  fix = $state(false) // the panel shows the takes of a sample to check

  // `opening`: the sample of a speaker that nothing describes yet. What was typed for another speaker is saved first.
  async open(row: Row, { opening = '', fix = false } = {}): Promise<void> {
    if (voiceDraft.label !== row.label) {
      if (voiceDraft.unsaved) {
        await voiceDraft.flush()
        if (voiceDraft.unsaved) return // it stays on the screen until it is saved
      }
      voiceDraft.discard()
    }
    voiceDraft.open(row, opening)
    this.edit = row.label
    this.fix = fix
  }

  async close(): Promise<void> {
    if (voiceDraft.unsaved) {
      await voiceDraft.close()
      if (voiceDraft.label) return
    }
    voiceDraft.discard()
    this.edit = null
    this.fix = false
  }
}

export let voicesView = new VoicesView()

export function reset(): void {
  voicesView = new VoicesView()
}
