// Showcase (0284): read-only access to the static export (data/*.json next to the page). No /api, no writes.
import { useEffect, useState } from 'react'

const cache = new Map<string, Promise<unknown>>()

/** Fetches data/<path> once per page load; a failed fetch is forgotten so a later visit retries. */
export function load<T>(path: string): Promise<T> {
  let hit = cache.get(path)
  if (!hit) {
    hit = fetch(`${import.meta.env.BASE_URL}data/${path}`).then((r) => {
      if (!r.ok) throw new Error(r.status === 404 ? 'missing' : `HTTP ${r.status}`)
      // a missing file can come back as the app's own index.html (the host's single-page fallback): missing too
      if (!(r.headers.get('Content-Type') || '').includes('json')) throw new Error('missing')
      return r.json()
    })
    hit.catch(() => cache.delete(path))
    cache.set(path, hit)
  }
  return hit as Promise<T>
}

const id = (s: string) => encodeURIComponent(s)

export const dataPath = {
  manifest: () => 'manifest.json',
  news: () => 'news.json',
  story: (story: string) => `stories/${id(story)}.json`,
  entity: (entity: string) => `entities/${id(entity)}.json`,
  tracks: () => 'tracks.json',
  issue: (track: string, week: string) => `tracks/${id(track)}/issues/${id(week)}.json`,
  table: (track: string, kind: string) => `tracks/${id(track)}/tables/${id(kind)}.json`,
}

export type Loaded<T> = { state: 'loading' } | { state: 'missing' } | { state: 'failed' } | { state: 'ready'; data: T }

export function useData<T>(path: string): Loaded<T> {
  const [result, setResult] = useState<{ path: string; loaded: Loaded<T> }>({ path, loaded: { state: 'loading' } })
  useEffect(() => {
    let live = true
    load<T>(path).then(
      (data) => live && setResult({ path, loaded: { state: 'ready', data } }),
      (e: Error) => live && setResult({ path, loaded: { state: e.message === 'missing' ? 'missing' : 'failed' } }),
    )
    return () => {
      live = false
    }
  }, [path])
  return result.path === path ? result.loaded : { state: 'loading' }
}
