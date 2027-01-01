// A word of a compared text differs when it is not the same; a token without letters or digits has no state.
export const differs = (state: string | undefined): boolean => !!state && state !== 'same'
