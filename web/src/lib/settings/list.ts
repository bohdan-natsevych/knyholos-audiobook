// Every setting of the app: where it stands, its words and its control. Its limits come from the app
// (`limits` of GET /api/capabilities).
import type { Config } from '../api/types'

export interface Option {
  value: string | boolean
  text: string
}
export type Control =
  | { type: 'number'; unit?: string; placeholder?: string; empty?: null; step?: number } // `empty`: what no number is saved as
  | { type: 'text' | 'password' | 'long' | 'prompt' | 'folder'; placeholder?: string; rows?: number }
  | { type: 'choice'; options: Option[] | 'languages' | 'clone_engines' }
  | { type: 'switch' }
export interface Setting {
  key: string
  label: string
  asked?: string // its name in a question, where the label alone does not say what changes
  help?: string
  control: Control
  fixed?(c: Config): boolean // shown, but not to be changed now
}
export interface Group {
  title: string
  about?: string
  settings: Setting[]
}
export interface Section {
  id: string
  title: string
  groups: Group[]
}

// The names of what the app offers. An engine that it adds needs one here.
export const ENGINES: Record<string, string> = { drama3: 'Drama 3', qwen: 'Qwen3-TTS, inside Knyholos' }

const WHERE: Option[] = [
  { value: 'knyholos', text: 'This PC, Knyholos opens it' }, // offered only where it can (values.ts)
  { value: 'self', text: 'This PC, I open it myself' },
]
const text = (placeholder?: string): Control => ({ type: 'text', placeholder })
const number = (unit?: string): Control => ({ type: 'number', unit })

export const SECTIONS: Section[] = [
  {
    id: 'models',
    title: 'Models',
    groups: [
      {
        title: 'Text model',
        about: 'Script, speaker check, descriptions of voices',
        settings: [
          {
            key: 'models.text',
            label: 'Where it runs',
            control: { type: 'choice', options: [...WHERE, { value: 'online', text: 'Online service' }] },
          },
          {
            key: 'llm.base_url',
            label: 'Address',
            help: 'Any server with the OpenAI interface, such as llama.cpp, LM Studio or Ollama.',
            control: text(),
            fixed: c => c.models.text === 'knyholos',
          },
          { key: 'llm.api_key', label: 'Key', help: 'Online services give you one.', control: { type: 'password' } },
          { key: 'llm.model_name', label: 'Model', control: text() },
        ],
      },
      {
        title: 'Voice model',
        about: 'New voices and their versions, saved voices',
        settings: [
          { key: 'models.voice', label: 'Where it runs', control: { type: 'choice', options: WHERE } },
          {
            key: 'tts.voice_design_engine',
            label: 'Program',
            help: 'The server is much faster.',
            control: {
              type: 'choice',
              options: [
                { value: 'audiocpp', text: 'Its own server, audio.cpp' },
                { value: 'pytorch', text: 'Inside Knyholos, PyTorch' },
              ],
            },
          },
          {
            key: 'tts.voice_design_url',
            label: 'Address',
            help: 'Only for the server.',
            control: text(),
            fixed: c => c.models.voice === 'knyholos',
          },
          { key: 'tts.voice_design_model', label: 'Model', control: text() },
        ],
      },
      {
        title: 'Speech model',
        about: 'Recording',
        settings: [
          { key: 'models.speech', label: 'Where it runs', control: { type: 'choice', options: WHERE } },
          {
            key: 'tts.clone_engine',
            label: 'Engine',
            asked: 'the speech engine',
            help: 'Drama 3 records one line at a time on its own server. Another engine records the finished lines again.',
            control: { type: 'choice', options: 'clone_engines' },
          },
          {
            key: 'tts.drama3_url',
            label: 'Address',
            help: 'Only for Drama 3.',
            control: text(),
            fixed: c => c.models.speech === 'knyholos',
          },
          { key: 'tts.drama3_model', label: 'Model', asked: 'the speech model', help: 'Only for Drama 3.', control: text() },
        ],
      },
      {
        title: 'Graphics card',
        about: 'For models that run inside Knyholos',
        settings: [
          {
            key: 'tts.device',
            label: 'Card',
            asked: 'the graphics card',
            control: {
              type: 'choice',
              options: [
                { value: 'auto', text: 'Automatic, the first NVIDIA card' },
                { value: 'cuda:0', text: 'NVIDIA card 0' },
                { value: 'cuda:1', text: 'NVIDIA card 1' },
              ],
            },
          },
        ],
      },
    ],
  },
  {
    id: 'files',
    title: 'Files',
    groups: [
      {
        title: 'Finished files',
        settings: [
          {
            key: 'files.audiobook_folder',
            label: 'Folder for audiobooks and previews',
            help: 'Every finished file is put here under the title of the book.',
            control: { type: 'folder' },
          },
        ],
      },
    ],
  },
  {
    id: 'script',
    title: 'Script',
    groups: [
      {
        title: 'Book',
        settings: [
          {
            key: 'language',
            label: 'Language',
            asked: 'the language',
            help: 'For the script, the voices, the speech and the checks.',
            control: { type: 'choice', options: 'languages' },
          },
        ],
      },
      {
        title: 'Making the script',
        settings: [
          {
            key: 'generation.chunk_size',
            label: 'Text per request',
            help: 'Less is more exact, more gives the model more of the story.',
            control: number('characters'),
          },
          {
            key: 'generation.character_guide_section_chars',
            label: 'List of characters: text per request',
            help: 'The model first reads the book in pieces of this size and lists who is who. 0 makes no list.',
            control: number('characters'),
          },
          {
            key: 'generation.max_tokens',
            label: 'Longest answer',
            help: 'Raise it if answers are cut off.',
            control: number('tokens'),
          },
        ],
      },
      {
        title: 'Checking the speakers',
        settings: [
          {
            key: 'generation.review_batch_size',
            label: 'Lines per request',
            help: '1 to 200. Lower it if answers are cut off.',
            control: number('lines'),
          },
          {
            key: 'generation.review_parallel',
            label: 'Requests at the same time',
            help: '1 to 8. The server of the text model must allow as many.',
            control: number(),
          },
          {
            key: 'generation.merge_narrators',
            label: 'Join narrator lines',
            help: 'Neighbouring narrator lines with the same direction become one.',
            control: { type: 'switch' },
          },
        ],
      },
      {
        title: 'How the text model answers',
        settings: [
          {
            key: 'generation.temperature',
            label: 'Temperature',
            help: '0 to 2. 0 gives the same answer every time.',
            control: { type: 'number', step: 0.1 },
          },
          {
            key: 'generation.top_p',
            label: 'Top P',
            help: '0 to 1. Chooses among the most likely words up to this share.',
            control: { type: 'number', step: 0.05 },
          },
          {
            key: 'generation.top_k',
            label: 'Top K',
            help: '0 to 200. Chooses among this many words. 0 is off.',
            control: number(),
          },
          {
            key: 'generation.min_p',
            label: 'Min P',
            help: '0 to 1. Leaves out words less likely than this. 0 is off.',
            control: { type: 'number', step: 0.05 },
          },
          {
            key: 'generation.presence_penalty',
            label: 'Presence penalty',
            help: '-2 to 2. More means fewer repeated topics.',
            control: { type: 'number', step: 0.1 },
          },
          {
            key: 'generation.banned_tokens',
            label: 'Banned words',
            help: 'Separated by commas.',
            control: text('e.g. <think>, <reasoning>'),
          },
        ],
      },
    ],
  },
  {
    id: 'voices',
    title: 'Voices',
    groups: [
      {
        title: 'Descriptions',
        settings: [
          {
            key: 'generation.persona_from_all_lines',
            label: 'Made from',
            help: 'All lines give more exact voices and take longer.',
            control: {
              type: 'choice',
              options: [
                { value: true, text: 'All lines of the book' },
                { value: false, text: 'A few lines of each speaker' },
              ],
            },
          },
          { key: 'generation.persona_batch_size', label: 'Lines per request', help: '1 to 200.', control: number('lines') },
          {
            key: 'generation.narrator_voice_description',
            label: 'Voice of the narrator',
            help: 'Used in place of a description by the model. Name gender, age and pitch.',
            control: {
              type: 'long',
              rows: 4,
              placeholder:
                'e.g. Male, 35 years old, low-pitched deep baritone voice, calm and steady, clear articulation, professional audiobook narrator, even pace.',
            },
          },
        ],
      },
      {
        title: 'Samples',
        settings: [
          {
            key: 'generation.persona_voice_takes',
            label: 'Tries for each voice',
            help: '1 to 10. The try that says its text most exactly is kept.',
            control: number(),
          },
        ],
      },
    ],
  },
  {
    id: 'recording',
    title: 'Recording',
    groups: [
      {
        title: 'Speech',
        settings: [
          {
            key: 'tts.clone_instruct_mode',
            label: 'How lines are spoken',
            asked: 'how lines are spoken',
            help: 'Another choice records the finished lines again.',
            control: {
              type: 'choice',
              options: [
                { value: 'line_only', text: 'By the direction of the line' },
                { value: 'line_and_traits', text: 'By the direction and the traits of the voice' },
                { value: 'reference_only', text: 'Like the sample, without directions' },
              ],
            },
          },
          {
            key: 'tts.max_chunk_chars',
            label: 'Longest line',
            help: '50 to 2000. Longer lines are split at the end of a sentence when the script is made.',
            control: number('characters'),
          },
          {
            key: 'tts.drama3_max_input_chars',
            label: 'Longest line for Drama 3',
            help: '50 to 2000, with the direction. Longer lines fail more often.',
            control: number('characters'),
          },
          {
            key: 'tts.max_new_tokens',
            label: 'Longest recording of a line',
            help: '256 to 8192, about 12.5 for a second. A longer line fails and is not cut off. Only for Qwen.',
            control: number('tokens'),
          },
          {
            key: 'tts.batch_seed',
            label: 'Seed',
            help: 'The same number gives the same reading. For voices without a number of their own.',
            control: { type: 'number', placeholder: 'Random', empty: null },
          },
          {
            key: 'tts.parallel_workers',
            label: 'Requests at the same time',
            help: 'Drama 3 and models inside Knyholos still record one by one.',
            control: number(),
          },
        ],
      },
      {
        title: 'Qwen inside Knyholos',
        settings: [
          {
            key: 'tts.batch_group_by_type',
            label: 'Record voice by voice',
            help: 'Faster, but not in the order of the book. Drama 3 uses it too.',
            control: { type: 'switch' },
          },
          {
            key: 'tts.sub_batch_enabled',
            label: 'Group lines of similar length',
            help: 'Wastes less memory.',
            control: { type: 'switch' },
          },
          { key: 'tts.sub_batch_min_size', label: 'Smallest group', control: number('lines') },
          {
            key: 'tts.sub_batch_ratio',
            label: 'Longest to shortest line in a group',
            control: { type: 'number', unit: 'times', step: 0.5 },
          },
          {
            key: 'tts.sub_batch_max_items',
            label: 'Most lines in a group',
            help: 'Lower it when lines fail for lack of GPU memory. 0 takes as many as fit, 16 at most.',
            control: number('lines'),
          },
          {
            key: 'tts.compile_codec',
            label: 'Faster decoder',
            help: '3 to 4 times faster after a slow first line. Not on Windows.',
            control: { type: 'switch' },
          },
        ],
      },
    ],
  },
  {
    id: 'checks',
    title: 'Checks and pauses',
    groups: [
      {
        title: 'Checks',
        settings: [
          {
            key: 'tts.check_clips',
            label: 'Listen to every recording',
            help: 'Speech recognition checks that each line is read to its end, and with Drama 3 every word of it. Runs on the processor, not on the graphics card.',
            control: { type: 'switch' },
          },
          {
            key: 'tts.check_retry_passes',
            label: 'Times to record a failed line again',
            help: '0 to 3. The last time in two halves.',
            control: number(),
          },
        ],
      },
      {
        title: 'Pauses',
        settings: [
          { key: 'tts.pause_between_speakers_ms', label: 'Between different speakers', control: number('ms') },
          { key: 'tts.pause_same_speaker_ms', label: 'When the same speaker goes on', control: number('ms') },
          {
            key: 'tts.pause_scene_break_ms',
            label: 'At a scene break',
            help: 'At marks such as *** in the book.',
            control: number('ms'),
          },
        ],
      },
    ],
  },
  {
    id: 'prompts',
    title: 'Prompts',
    groups: [
      {
        title: 'Script',
        settings: [
          {
            key: 'prompts.system_prompt',
            label: 'Instructions',
            help: 'How the book is turned into lines.',
            control: { type: 'prompt', rows: 14 },
          },
          {
            key: 'prompts.user_prompt',
            label: 'Request',
            help: 'For each request. {context} is what came before, {chunk} the next piece of the book.',
            control: { type: 'prompt', rows: 7 },
          },
        ],
      },
      {
        title: 'Speaker check',
        settings: [
          {
            key: 'prompts.review_system_prompt',
            label: 'Instructions',
            help: 'Which mistakes are corrected and how.',
            control: { type: 'prompt', rows: 14 },
          },
          {
            key: 'prompts.review_user_prompt',
            label: 'Request',
            help: 'For each request. {context} is what stands around, {batch} the lines.',
            control: { type: 'prompt', rows: 7 },
          },
        ],
      },
      {
        title: 'Descriptions of voices',
        settings: [
          { key: 'prompts.persona_system_prompt', label: 'Instructions', control: { type: 'prompt', rows: 2 } },
          {
            key: 'prompts.persona_user_prompt',
            label: 'Request from a few lines',
            help: '{speaker} is the name, {narrator_context} the text around, {sample_lines} the lines.',
            control: { type: 'prompt', rows: 12 },
          },
          {
            key: 'prompts.persona_advanced_prompt',
            label: 'Request from all lines',
            help: '{character_ref} is what was found in the book.',
            control: { type: 'prompt', rows: 12 },
          },
        ],
      },
    ],
  },
]
