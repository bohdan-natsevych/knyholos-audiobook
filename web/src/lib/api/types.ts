// The replies of the API that the page reads, with their fields as the API names them (app/app.py).

export type Screen = 'book' | 'script' | 'voices' | 'recording' | 'audiobook' | 'settings' | 'saved-voices'
export type Kind =
  | 'script' | 'review' | 'persona' | 'voices' | 'render' | 'check_clips' | 'merge' | 'audacity_export' | 'm4b_export'
  | 'line' | 'clip_check' | 'lora_training'
export type Action = 'script' | 'review' | 'describe' | 'create' | 'record' | 'line'
export type ModelId = 'text' | 'voice' | 'speech' | 'inside'
export type Language = 'Russian' | 'English'

// GET /api/jobs
export interface Progress {
  step: string
  done: number
  total: number
  book?: [number, number] | null
}
export interface JobModels {
  needs: ModelId[]
  closes: ModelId[]
  opens: ModelId[]
  why: string
  state: 'closing' | 'opening' | 'ready' | 'failed' // failed: they could not be there, so the work did not begin
}
export interface Job {
  id: string
  kind: Kind
  scope: string
  title: string
  state: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  error: string | null
  outputs: Record<string, unknown>
  progress: Progress | null
  models: JobModels | null
  started_at: number | null
  finished_at: number | null
  quiet_seconds: number
}
export interface JobsReply {
  active: Job[]
  ended: Partial<Record<Kind, Job>>
}

// A request that starts a job.
export interface StartReply {
  status: string
  job_id: string
  backup?: string | null
}

// GET /api/models
export interface ModelRow {
  id: ModelId
  name: string
  uses: string
  where: 'knyholos' | 'self' | 'online'
  state: 'closed' | 'opening' | 'open' | 'closing' | 'online' | 'not_answering'
  gb: number | null
  program: string | null
  address: string | null
  in_use: boolean
  can_close: boolean
  problem: string | null
}
export interface Plan {
  needs: ModelId[]
  closes: ModelId[]
  opens: ModelId[]
  why: string
  problem?: string
}
export interface Memory {
  used_gb: number
  total_gb: number
}
export interface ModelsReply {
  can_open: boolean
  card: (Memory & { name: string }) | null
  ram: Memory | null
  disk_free_gb: number
  models: ModelRow[]
  plans: Record<Action, Plan>
}

// GET /api/activity
export interface LogEntry {
  n: number
  time: string
  who: string
  text: string
}
export interface ActivityReply {
  last: number
  entries: LogEntry[]
}

// GET /api/chunks
export interface LineCheck {
  state: 'pending' | 'checking' | 'passed' | 'failed' | 'uncertain' | 'unverified' | 'exempt'
  take: string | null
  reason: string | null
  heard: string | null
  accepted: { take: string; at: string; note: string; state: string } | null
  confirmed?: [string, string][] // [identifier, what was heard in its place] that the verdict rests on
}
export interface Line {
  uid: string
  id: number
  speaker: string
  text: string
  instruct: string
  status: 'pending' | 'generating' | 'done' | 'error'
  audio_path: string | null
  clip_version?: string | null
  error?: string | null
  pause_after?: number | null
  scene_break_after?: boolean
  heading?: boolean
  fallback?: boolean
  speaker_ok?: boolean
  has_word: boolean
  check_blocks: boolean
  spoken?: string // what is said, where that is not the text
  queued?: boolean // "generating", but its turn has not come
  check?: LineCheck | null
}
export interface LinesChange {
  since: string
  order: string[] | null
  rows: Line[]
}

// GET /api/config
export interface Config {
  language: Language
  llm: { base_url: string; api_key: string; model_name: string }
  tts: Record<string, unknown>
  generation: { character_guide_section_chars: number; [name: string]: unknown }
  prompts: Record<string, string>
  models: Record<'text' | 'voice' | 'speech', string>
  files?: { audiobook_folder: string }
  current_file: string | null
  source_id: string | null
  uploaded_sha256: string | null
}
export interface ConfigRefused {
  detail: string
  problems: string[]
  config: Omit<Config, 'current_file' | 'source_id' | 'uploaded_sha256'>
  current_file: string | null
  source_id: string | null
  uploaded_sha256: string | null
}
// POST /api/config/impact
export interface Impact {
  rendered_lines: number
  stale_lines: number
  route_errors: Record<string, string>
  loses_route: string[]
}
// GET /api/capabilities
export interface Capabilities {
  languages: Language[]
  clone_engines: string[]
  voice_types: string[]
  tts_modes: string[]
  preset_voices: string[]
  limits: Record<string, { min?: number; max?: number }> // of the numbers in the settings, by "section.name"
}

// GET /api/project/status
export interface Narration {
  mode: 'single' | 'multi'
  narrator: string
  relabelled?: string
  unreviewed?: boolean
}
export interface Stages {
  script_language: Language | null
  review: 'none' | 'partial' | 'done'
  edited: boolean
  other_book: boolean
  to_render: string[] | null
  clips: number
  unheard: number
}
export interface InterruptedOpen {
  revision: string | null
  backup: string | null
  upload: string | null
  started_at: string | null
}
export interface ProjectStatus {
  interrupted_open: InterruptedOpen | null
  lines: number | null
  retry_lines: number | null
  retry_skips: number | null
  retry_excluded: number | null
  waiting_answers: string | null
  narration: Narration | null
  stages: Stages | null
  earlier_run: string | null
  error: string | null
}

// GET /api/projects
export interface Revision {
  name: string
  damaged?: string // an unusable manifest: the other fields are missing then
  kind?: 'manual' | 'auto'
  reason?: string
  saved_at?: string
  source_name?: string | null
  lines?: number
  clips?: number
}

// POST /api/projects/{name}/open
export interface OpenReply {
  name: string
  skipped_outputs: string[]
  left_files: string[]
  config_damaged: boolean
  changed_clips: number
}

// GET /api/book
export interface Book {
  name: string
  source_id: string
  characters: number
  text: string
}

// GET /api/script/live
export interface LiveRow {
  speaker: string
  text: string
  instruct: string
}
export interface LiveScript {
  stage: 'guide' | 'lines' | null
  book: [number, number] | null
  guide: { done: number; total: number; characters: string[] }
  parts: { done: number; total: number }
  lines: { run: string; since: number; total: number; rows: LiveRow[] }
}

// GET /api/text_check
export interface Difference {
  id: string
  kind: 'missing' | 'moved' | 'extra' | 'repeated' | 'changed'
  other_book?: boolean
  book: [number, number] | null
  book_text: string
  line_text: string
  context: string
  context_range: [number, number]
  rows: number[]
  uids: string[]
  approved: boolean
  note: string
  can_put_back: boolean
}
export interface TextCheck {
  source_id: string
  checked_at: string
  discrepancies: Difference[]
  unresolved: number
  fallback_lines: number
  fallback_rows: string[]
}

// GET /api/speaker_checks
export interface SpeakerFlag {
  uid: string
  id: number
  index: number
  kind: 'narration_as_character' | 'speech_in_narration' | 'mixed_line' | 'attribution' | 'gender' | 'unknown_label'
  reason: string
  speaker: string | null
  parts: { speaker: string | null; text: string }[] | null
  paragraph_speakers: string[]
}
export interface SpeakerChecks {
  available: boolean
  flags: SpeakerFlag[]
}
// GET /api/script/review_changes
export interface ReviewChanges {
  speakers: Record<string, string>
}

// GET /api/voices
export interface VoiceDescription {
  description: string
  ref_text: string
  voice_traits?: string
  edited?: boolean
  by_model?: { description: string; ref_text: string } | null // what the model wrote
}
export interface VoiceConfig {
  type?: string
  alias_of?: string | null
  ref_audio?: string | null
  ref_text?: string | null
  voice?: string | null // of a ready-made voice
  character_style?: string | null
  description?: string | null
  ref_designer?: unknown // of a clip that was made from a description
  text_digest?: string | null
  not_same_as?: string[]
  [name: string]: unknown
}
export interface VoiceVersion {
  id: string
  ref_audio: string
  ref_text: string | null
  description: string | null
  made_at: string | null
  seconds: number | null
}
export interface CheckTake {
  audio: string
  match: number // 0 to 1
  seconds: number | null
  text: string // what the take was to say
  heard_text: string
  said: [string, string][] // [word, state] of `text`
  heard: [string, string][]
}
export interface VoiceRow {
  name: string
  config: VoiceConfig
  similar: string[]
  lines: number
  description: VoiceDescription | null
  text_changed: boolean
  seconds: number | null
  version: VoiceVersion | null
  sample_check: { takes: CheckTake[] } | null
  has_voice: boolean
  type_refused: string | null
  problems: string[]
  persona_pending: boolean
  route: Record<string, unknown> | null
}

// GET /api/exports
export interface ExportEntry {
  path: string
  complete: boolean
  created_at: string
  duration_s: number
  format: string
  size: number
  lines?: number // of the book that the file holds
  total?: number // lines with a word that the book had
  file_name: string
  saved_as: string | null
  folder_problem: string | null
  current: boolean
  outdated: string | null
}
export type ExportKind = 'mp3' | 'm4b' | 'audacity'
// GET and PUT /api/project/details
export interface Details {
  title: string
  author: string
  narrator: string
  year: string
  description: string
  chapter_per_line: boolean
}
export interface ExportsReply {
  final: Partial<Record<ExportKind, ExportEntry>>
  preview: Partial<Record<ExportKind, ExportEntry>>
  folder: string | null
  can_open_folder: boolean
}

// GET /api/voice_design/list and GET /api/clone_voices/list
export interface LibraryEntry {
  id: string
  name: string
  filename: string
  description?: string | null
  sample_text?: string | null
  language?: string | null
  persona?: string // of a voice that persona generation made, with the book that it was made for
  source_id?: string
  seconds?: number | null // of recordings
}
