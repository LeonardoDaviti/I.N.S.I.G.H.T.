// Showcase (0284): News, in the global order, sections → rows.
import { dataPath, useData } from './publicData'
import { fmtDate, to } from './router'
import type { News, NewsRow, Tracks } from './types'
import { Await, H2, Link, Meta, Out, PostList, Thumb } from './ui'

function Row({ row }: { row: NewsRow }) {
  const others = row.posts ?? []
  return (
    <li className="flex gap-3 border-b border-line py-4 last:border-b-0">
      <div className="min-w-0 flex-1">
        <h3 className="text-heading text-fg">
          {row.story ? (
            <Link href={to.story(row.story)} className="hover:underline">{row.title}</Link>
          ) : (
            <Out url={row.url} className="hover:underline">{row.title}</Out>
          )}
        </h3>
        <Meta
          className="mt-0.5"
          parts={[row.source, fmtDate(row.published_at), !!row.voices && row.voices > 1 && `${row.voices} voices`]}
        />
        {row.excerpt && <p className="mt-1 break-words text-body text-fg-2">{row.excerpt}</p>}
        {row.story && (
          <Out url={row.url} className="mt-1 inline-block text-small text-fg-3 underline hover:text-fg">original</Out>
        )}
        {others.length > 0 && (
          <details className="mt-2">
            <summary className="cursor-pointer text-small text-fg-3 hover:text-fg">
              {others.length} more {others.length === 1 ? 'post' : 'posts'}
            </summary>
            <div className="mt-2 border-l border-line pl-3">
              <PostList posts={others} />
            </div>
          </details>
        )}
      </div>
      <Thumb src={row.thumb} className="mt-1 h-16 w-24 shrink-0 rounded object-cover sm:h-20 sm:w-32" />
    </li>
  )
}

function TrackLinks() {
  const tracks = useData<Tracks>(dataPath.tracks())
  if (tracks.state !== 'ready' || !tracks.data.tracks.length) return null
  return (
    <>
      <H2>Tracks</H2>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-body">
        {tracks.data.tracks.map((t) => (
          <li key={t.id}><Link href={to.track(t.id)} className="text-fg underline">{t.name}</Link></li>
        ))}
      </ul>
    </>
  )
}

export function NewsPage() {
  const news = useData<News>(dataPath.news())
  return (
    <Await loaded={news} what="News">
      {(data) => {
        const byId = new Map(data.rows.map((r) => [r.id, r]))
        return (
          <>
            <h1 className="sr-only">News</h1>
            {data.sections.map((s) => {
              const rows = s.rows.map((id) => byId.get(id)).filter((r): r is NewsRow => !!r)
              if (!rows.length) return null
              return (
                <section key={s.title}>
                  <H2>{s.title}</H2>
                  <ul>{rows.map((r) => <Row key={r.id} row={r} />)}</ul>
                </section>
              )
            })}
            <TrackLinks />
            <p className="mt-8 text-micro text-fg-3">Updated {fmtDate(data.built_at)}</p>
          </>
        )
      }}
    </Await>
  )
}
