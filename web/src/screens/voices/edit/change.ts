// What a source of the panel would save as the voice; null while something is missing.
export interface Change {
  settings: Record<string, unknown> // of POST /api/save_voice_config
  after?(): Promise<unknown> // once the voice is saved
}
