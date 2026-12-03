// Showcase (0284): a track (its weeks and tables), one week's issue, and one table.
import { dataPath, useData } from './publicData'
import { fmtDate, to } from './router'
import type { Issue, Table, ThingPost, Track, Tracks } from './types'
import { Await, H2, Link, NotFound, Out, Thumb } from './ui'

/** A field name as a reader would say it, for issue fields (the contract gives them no label). */
const human = (name: string) => (name.charAt(0).toUpperCase() + name.slice(1)).replace(/_/g, ' ')

function useTrack(id: string): { tracks?: Track[]; track?: Track; state: 'loading' | 'failed' | 'ready' } {
  const tracks = useData<Tracks>(dataPath.tracks())
  if (tracks.state === 'loading') return { state: 'loading' }
  if (tracks.state !== 'ready') return { state: 'failed' }
  return { state: 'ready', tracks: tracks.data.tracks, track: tracks.data.tracks.find((t) => t.id === id) }
}

function Crumb({ track }: { track?: Track }) {
  if (!track) return null
  return <Link href={to.track(track.id)} className="text-small text-fg-3 underline hover:text-fg">{track.name}</Link>
}

function Fields({ fields }: { fields?: Record<string, string> }) {
  const entries = Object.entries(fields ?? {})
  if (!entries.length) return null
  return (
    <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-small">
      {entries.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-fg-3">{human(k)}</dt>
          <dd className="break-words text-fg-2">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

function ThingPosts({ posts }: { posts?: ThingPost[] }) {
  if (!posts?.length) return null
  return (
    <ul className="mt-1 space-y-0.5 text-small">
      {posts.map((p, i) => (
        <li key={`${p.url}-${i}`}>
          <Out url={p.url} className="text-fg-2 underline hover:text-fg">{p.title}</Out>
          {p.at && <span className="ml-2 text-fg-3">{fmtDate(p.at)}</span>}
        </li>
      ))}
    </ul>
  )
}

export function TrackPage({ id }: { id: string }) {
  const { state, tracks, track } = useTrack(id)
  if (state === 'loading') return <p className="text-body text-fg-3">Loading…</p>
  if (state === 'failed') return <p className="text-body text-fg-2">The tracks could not be loaded. Try again in a moment.</p>
  if (!track) return <NotFound what="track" />
  const parent = tracks?.find((t) => t.id === track.parent)
  const subs = tracks?.filter((t) => t.parent === track.id) ?? []
  return (
    <article>
      <Crumb track={parent} />
      <h1 className="text-title text-fg">{track.name}</h1>
      {track.description && <p className="mt-2 text-body text-fg-2">{track.description}</p>}

      {!!track.weeks?.length && (
        <>
          <H2>Weekly issues</H2>
          <ul className="space-y-1 text-body">
            {track.weeks.map((w) => (
              <li key={w}><Link href={to.week(track.id, w)} className="text-fg underline">Week of {fmtDate(w)}</Link></li>
            ))}
          </ul>
        </>
      )}

      {!!track.tables?.length && (
        <>
          <H2>Tables</H2>
          <ul className="space-y-1 text-body">
            {track.tables.map((t) => (
              <li key={t.kind}>
                <Link href={to.table(track.id, t.kind)} className="text-fg underline">{t.label || human(t.kind)}</Link>
                <span className="ml-2 text-small text-fg-3">{t.count.toLocaleString('en')}</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {subs.length > 0 && (
        <>
          <H2>Sub-tracks</H2>
          <ul className="space-y-1 text-body">
            {subs.map((t) => <li key={t.id}><Link href={to.track(t.id)} className="text-fg underline">{t.name}</Link></li>)}
          </ul>
        </>
      )}
    </article>
  )
}

export function WeekPage({ id, week }: { id: string; week: string }) {
  const { track } = useTrack(id)
  const issue = useData<Issue>(dataPath.issue(id, week))
  return (
    <Await loaded={issue} what="week issue">
      {(is) => (
        <article>
          <Crumb track={track} />
          <h1 className="text-title text-fg">Week of {fmtDate(is.week.start)}</h1>
          <p className="mt-1 text-small text-fg-3">{fmtDate(is.week.start)} – {fmtDate(is.week.end)}</p>

          {!!is.points?.length && (
            <>
              <H2>This week</H2>
              <ul className="list-disc space-y-1 pl-5 text-body text-fg">
                {is.points.map((p, i) => <li key={i}>{p.text}</li>)}
              </ul>
            </>
          )}

          {is.sections?.map((s, i) => (
            <section key={`${s.kind}-${i}`}>
              <H2>{s.header}</H2>
              {s.about && <p className="-mt-1 mb-2 text-small text-fg-3">{s.about}</p>}
              <ul className="space-y-3">
                {s.things?.map((t, j) => (
                  <li key={`${t.name}-${j}`}>
                    <div className="text-body font-medium text-fg">{t.name}</div>
                    <Fields fields={t.fields} />
                    <ThingPosts posts={t.posts} />
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </article>
      )}
    </Await>
  )
}

export function TablePage({ id, kind }: { id: string; kind: string }) {
  const { track } = useTrack(id)
  const table = useData<Table>(dataPath.table(id, kind))
  const label = track?.tables?.find((t) => t.kind === kind)?.label || human(kind)
  return (
    <Await loaded={table} what="table">
      {(tb) => (
        <article>
          <Crumb track={track} />
          <h1 className="text-title text-fg">{label}</h1>
          <p className="mt-1 text-small text-fg-3">
            {tb.rows.length < tb.count ? `The newest ${tb.rows.length} of ${tb.count.toLocaleString('en')}` : `${tb.count.toLocaleString('en')} rows`}
          </p>
          <div className="mt-4 overflow-x-auto">
            <table className="w-full border-collapse text-left text-small">
              <thead>
                <tr className="border-b border-line-strong text-fg-3">
                  <th className="py-1.5 pr-3 font-medium">Name</th>
                  {tb.fields.map((f) => <th key={f.name} className="py-1.5 pr-3 font-medium">{f.label || human(f.name)}</th>)}
                  <th className="whitespace-nowrap py-1.5 pr-3 font-medium">Last seen</th>
                  <th className="py-1.5 font-medium">Posts</th>
                </tr>
              </thead>
              <tbody>
                {tb.rows.map((r, i) => (
                  <tr key={`${r.name}-${i}`} className="border-b border-line align-top">
                    <td className="py-2 pr-3 text-fg">
                      <div className="flex min-w-[8rem] items-start gap-2">
                        <Thumb src={r.image} className="h-8 w-8 shrink-0 rounded object-cover" />
                        <span className="font-medium">{r.name}</span>
                      </div>
                    </td>
                    {tb.fields.map((f) => <td key={f.name} className="py-2 pr-3 text-fg-2">{r.fields?.[f.name] ?? ''}</td>)}
                    <td className="whitespace-nowrap py-2 pr-3 text-fg-3">{fmtDate(r.last_at ?? r.first_at)}</td>
                    <td className="min-w-[10rem] py-2"><ThingPosts posts={r.posts} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </article>
      )}
    </Await>
  )
}
