// How long the work of the text model takes, in seconds.

export const scriptSeconds = (characters: number): number => (characters / 3150) * 60
export const reviewSeconds = (lines: number): number => (lines / 40) * 60

export const describeSeconds = (speakers: number): number => speakers * 65
export const createSeconds = (voices: number): number => voices * 13
