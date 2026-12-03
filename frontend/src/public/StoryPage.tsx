// Showcase (0284): one story: headline, the original, what it says, its posts, its things and its neighbours.
import { dataPath, useData } from './publicData'
import { fmtDate, to, words } from './router'
import type { Story, StoryLink } from './types'
import { Await, Bullets, H2, Link, Meta, Out, PostList } from './ui'

function Neighbours({ title, links }: { title: string; links?: StoryLink[] }) {
  if (!links?.length) return null
  return (
    <>
      <H2>{title}</H2>
      <ul className="space-y-1 text-body">
        {links.map((l) => (
          <li key={l.story}>
            <Link href={to.story(l.story)} className="text-fg hover:underline">{l.headline}</Link>
            {l.at && <span className="ml-2 text-small text-fg-3">{fmtDate(l.at)}</span>}
          </li>
        ))}
      </ul>
    </>
  )
}

export function StoryPage({ id }: { id: string }) {
  const story = useData<Story>(dataPath.story(id))
  return (
    <Await loaded={story} what="story">
      {(s) => (
        <article>
          <h1 className="text-title text-fg">{s.headline}</h1>
          <Meta className="mt-1" parts={[words(s.event_type), s.first_at && `first seen ${fmtDate(s.first_at)}`]} />

          {s.original && (
            <div className="mt-5 rounded border border-line bg-surface p-3">
              <div className="text-micro uppercase tracking-wide text-fg-3">Original</div>
              <Out url={s.original.url} className="mt-1 block text-heading text-fg hover:underline">{s.original.title}</Out>
              <Meta parts={[s.original.source, fmtDate(s.original.at)]} />
              {s.original.excerpt && <p className="mt-1 break-words text-body text-fg-2">{s.original.excerpt}</p>}
            </div>
          )}

          {!!s.facts?.length && (<><H2>Facts</H2><Bullets items={s.facts} /></>)}
          {!!s.claims?.length && (<><H2>Claims</H2><Bullets items={s.claims} /></>)}
          {!!s.opinions?.length && (<><H2>Opinions</H2><Bullets items={s.opinions} /></>)}

          {!!s.things?.length && (
            <>
              <H2>Things</H2>
              <ul className="flex flex-wrap gap-2">
                {s.things.map((t) => (
                  <li key={t.id}>
                    <Link href={to.entity(t.id)} className="inline-block rounded border border-line px-2 py-0.5 text-small text-fg hover:bg-raised">
                      {t.name}
                      {(t.role || t.type) && <span className="ml-1 text-fg-3">{t.role || t.type}</span>}
                    </Link>
                  </li>
                ))}
              </ul>
            </>
          )}

          <H2>Posts</H2>
          {s.posts?.length ? <PostList posts={s.posts} /> : <p className="text-body text-fg-3">No posts of this story are in the Showcase.</p>}

          <Neighbours title="Before" links={s.before} />
          <Neighbours title="After" links={s.after} />
        </article>
      )}
    </Await>
  )
}
