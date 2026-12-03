// Showcase (0284): a tiny history router (react-router is not used: it would grow the public bundle for seven paths),
// plus the pages' href and date helpers. The <Link> component is in ui.tsx.
import { useEffect, useState } from 'react'

export const base = import.meta.env.BASE_URL.replace(/\/$/, '')

function currentPath(): string {
  const p = window.location.pathname
  return (base && p.startsWith(base) ? p.slice(base.length) : p) || '/'
}

export function navigate(path: string) {
  window.history.pushState(null, '', base + path)
  window.dispatchEvent(new PopStateEvent('popstate'))
  window.scrollTo(0, 0)
}

export function usePath(): string {
  const [path, setPath] = useState(currentPath)
  useEffect(() => {
    const on = () => setPath(currentPath())
    window.addEventListener('popstate', on)
    return () => window.removeEventListener('popstate', on)
  }, [])
  return path
}

export type Route =
  | { page: 'news' }
  | { page: 'story'; id: string }
  | { page: 'entity'; id: string }
  | { page: 'track'; id: string }
  | { page: 'week'; id: string; week: string }
  | { page: 'table'; id: string; kind: string }
  | { page: 'about' }
  | { page: 'notfound' }

export function match(path: string): Route {
  const parts = path.split('/').filter(Boolean).map((p) => {
    try {
      return decodeURIComponent(p)
    } catch {
      return p
    }
  })
  const [a, b, c, d] = parts
  if (parts.length === 0) return { page: 'news' }
  if (parts.length === 1 && a === 'about') return { page: 'about' }
  if (parts.length === 2 && a === 's') return { page: 'story', id: b }
  if (parts.length === 2 && a === 'e') return { page: 'entity', id: b }
  if (parts.length === 2 && a === 't') return { page: 'track', id: b }
  if (parts.length === 4 && a === 't' && c === 'w') return { page: 'week', id: b, week: d }
  if (parts.length === 4 && a === 't' && c === 'table') return { page: 'table', id: b, kind: d }
  return { page: 'notfound' }
}

const enc = encodeURIComponent

export const to = {
  news: () => '/',
  story: (id: string) => `/s/${enc(id)}`,
  entity: (id: string) => `/e/${enc(id)}`,
  track: (id: string) => `/t/${enc(id)}`,
  week: (id: string, week: string) => `/t/${enc(id)}/w/${enc(week)}`,
  table: (id: string, kind: string) => `/t/${enc(id)}/table/${enc(kind)}`,
  about: () => '/about',
}

const GO = import.meta.env.VITE_SHOWCASE_GO

/** An outbound href: through the Worker's click counter when the build turns it on. */
export function outHref(url: string): string {
  return GO ? `/go?u=${encodeURIComponent(url)}` : url
}

/** An outbound link's rel: through /go it keeps its Referer (the counter answers only the Showcase's own pages, and its
 * redirect sends no referrer on to the publisher); a direct link sends none. */
export function outRel(): string {
  return GO ? 'noopener' : 'noopener noreferrer'
}

export function fmtDate(iso?: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
}

/** An internal code as words: "model_release" -> "model release". */
export function words(code?: string): string | undefined {
  return code ? code.replace(/[_-]+/g, ' ') : code
}
