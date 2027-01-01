// Replies of the API for tests, each complete; `change` replaces fields.
import type {
  Book, Config, Job, JobsReply, Line, LiveScript, ModelRow, ModelsReply, Plan, ProjectStatus, Stages, VoiceRow,
} from '../lib/api/types'

export const line = (change: Partial<Line> = {}): Line => ({
  uid: 'u1', id: 0, speaker: 'NARRATOR', text: 'Один два.', instruct: 'Calm.', status: 'pending', audio_path: null,
  has_word: true, check_blocks: false, ...change,
})

export const job = (change: Partial<Job> = {}): Job => ({
  id: 'j1', kind: 'script', scope: 'project', title: 'Making the script', state: 'running', error: null, outputs: {},
  progress: null, models: null, started_at: 1_000_000, finished_at: null, quiet_seconds: 0, ...change,
})

export const jobs = (change: Partial<JobsReply> = {}): JobsReply => ({ active: [], ended: {}, ...change })

export const model = (change: Partial<ModelRow> = {}): ModelRow => ({
  id: 'text', name: 'Text model', uses: 'Script, speaker check, descriptions of voices', where: 'knyholos',
  state: 'closed', gb: 10.4, program: 'llama.cpp, qwen4-35b-a3b', address: 'http://127.0.0.1:8080/v1', in_use: false,
  can_close: false, problem: null, ...change,
})

export const plan = (change: Partial<Plan> = {}): Plan => ({ needs: ['text'], closes: [], opens: ['text'], why: '', ...change })

export const models = (change: Partial<ModelsReply> = {}): ModelsReply => ({
  can_open: true,
  card: { name: 'RTX 3060', used_gb: 0.7, total_gb: 12 },
  ram: { used_gb: 19, total_gb: 64 },
  disk_free_gb: 412,
  models: [
    model(),
    model({ id: 'voice', name: 'Voice model', gb: 5.6 }),
    model({ id: 'speech', name: 'Speech model', gb: 11.8 }),
  ],
  plans: {
    script: plan(), review: plan(), describe: plan(),
    create: plan({ needs: ['voice'], opens: ['voice'] }),
    record: plan({ needs: ['speech'], opens: ['speech'] }),
    line: plan({ needs: ['speech'], opens: ['speech'] }),
  },
  ...change,
})

export const stages = (change: Partial<Stages> = {}): Stages => ({
  script_language: 'Russian', review: 'none', edited: false, other_book: false, to_render: [], clips: 0, unheard: 0,
  ...change,
})

export const status = (change: Partial<ProjectStatus> = {}): ProjectStatus => ({
  interrupted_open: null, lines: 3, retry_lines: 0, retry_skips: 0, retry_excluded: 0, waiting_answers: null,
  narration: { mode: 'multi', narrator: 'NARRATOR' }, stages: stages(), earlier_run: null, error: null, ...change,
})

export const book = (change: Partial<Book> = {}): Book => ({
  name: 'example1.txt', source_id: 'abc', characters: 104175, text: 'Глава 1\n\nОдин два.\n\nТри  четыре.\n', ...change,
})

export const config = (change: Partial<Config> = {}): Config => ({
  language: 'Russian',
  llm: { base_url: 'http://127.0.0.1:8080/v1', api_key: 'local', model_name: 'qwen4-35b-a3b' },
  tts: {},
  generation: { character_guide_section_chars: 110000 },
  prompts: {},
  models: { text: 'knyholos', voice: 'knyholos', speech: 'knyholos' },
  current_file: 'example1.txt',
  source_id: 'abc',
  uploaded_sha256: null,
  ...change,
})

export const voice = (change: Partial<VoiceRow> = {}): VoiceRow => ({
  name: 'NARRATOR', config: { type: 'custom' }, similar: [], lines: 1, description: null, text_changed: false,
  seconds: null, version: null, sample_check: null, has_voice: false, type_refused: null, problems: [],
  persona_pending: true, route: null, ...change,
})

export const live = (change: Partial<LiveScript> = {}): LiveScript => ({
  stage: null,
  book: null,
  guide: { done: 0, total: 0, characters: [] },
  parts: { done: 0, total: 0 },
  lines: { run: '', since: 0, total: 0, rows: [] },
  ...change,
})
