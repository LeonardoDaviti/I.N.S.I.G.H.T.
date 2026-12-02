// Showcase (0284) prototype: News only, read from the static export (/data/news.json, served by the Worker from R2).
// Self-contained on purpose: importing the app's FeedItem would pull in useSeen (reading data) and the /api client.
import { useEffect, useState } from 'react'

export interface PublicNewsRow {
  id: string
  title: string
  excerpt?: string
  url: string
  source_display_name: string
  published_at: string
  media_thumb?: string | null
  story?: string | null // Mark X story id: the story page, once exported
}

export interface PublicNews {
  version: number
  at: string
  rows: PublicNewsRow[]
}

export function PublicApp() {
  const [news, setNews] = useState<PublicNews | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    fetch(`${import.meta.env.BASE_URL}data/news.json`)
      .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
      .then(setNews, () => setFailed(true))
  }, [])

  return (
    <main className="mx-auto max-w-2xl px-4 py-6">
      <h1 className="mb-4 text-xl font-semibold">INSIGHT News</h1>
      {failed && <p>News could not be loaded.</p>}
      {!news && !failed && <p>Loading…</p>}
      <ul className="space-y-5">
        {news?.rows.map((row) => (
          <li key={row.id} className="flex gap-3">
            {row.media_thumb && (
              <img src={row.media_thumb} alt="" loading="lazy" referrerPolicy="no-referrer"
                className="h-16 w-24 shrink-0 rounded object-cover"
                onError={(e) => { e.currentTarget.style.display = 'none' }} />
            )}
            <div>
              <a href={row.url} target="_blank" rel="noopener noreferrer" className="font-medium hover:underline">{row.title}</a>
              <div className="text-sm opacity-70">{row.source_display_name} · {new Date(row.published_at).toLocaleDateString()}</div>
              {row.excerpt && <p className="mt-1 text-sm">{row.excerpt}</p>}
            </div>
          </li>
        ))}
      </ul>
    </main>
  )
}
