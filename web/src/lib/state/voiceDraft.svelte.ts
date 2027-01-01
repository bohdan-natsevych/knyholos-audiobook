// The texts of the voice that the panel edits.
import type { Row, Source } from '../logic/voiceRows'

class VoiceDraft {
  label = $state<string | null>(null)
  source = $state<Source>('description')
  description = $state('')
  sample = $state('')

  open(row: Row, opening = ''): void {
    this.label = row.label
    this.source = row.source
    this.description = row.voice.description?.description ?? ''
    this.sample = row.voice.description?.ref_text ?? opening
  }

  close(): void {
    this.label = null
  }
}

export let voiceDraft = new VoiceDraft()

export function reset(): void {
  voiceDraft = new VoiceDraft()
}
