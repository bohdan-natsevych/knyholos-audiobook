// How long the work of the text model takes, in seconds.

export const scriptSeconds = (characters: number): number => (characters / 3150) * 60
export const reviewSeconds = (lines: number): number => (lines / 40) * 60
