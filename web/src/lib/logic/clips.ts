// The address of a clip of the project; null for a file elsewhere on this PC.
export function clipUrl(path: string): string | null {
  const normal = path.replaceAll('\\', '/')
  if (/^(\/|[A-Za-z]:)/.test(normal)) return null
  return '/' + normal.split('/').map(encodeURIComponent).join('/')
}
