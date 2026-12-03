// Showcase (0284): one entity: who or what it is, its stories, mentions and timeline.
import { dataPath, useData } from './publicData'
import { fmtDate, to } from './router'
import type { Entity } from './types'
import { Await, H2, Link, Meta, Out, PostList } from './ui'

export function EntityPage({ id }: { id: string }) {
  const entity = useData<Entity>(dataPath.entity(id))
  return (
    <Await loaded={entity} what="entity">
      {(e) => (
        <article>
          <h1 className="text-title text-fg">{e.name}</h1>
          <div className="mt-1 text-small text-fg-3">
            {e.type}
            {e.maker && (
              <>
                {e.type && ' · '}by <Link href={to.entity(e.maker.id)} className="underline hover:text-fg">{e.maker.name}</Link>
              </>
            )}
          </div>
          {!!e.aliases?.length && <p className="mt-2 text-small text-fg-2">Also: {e.aliases.join(', ')}</p>}
          {!!e.addresses?.length && (
            <ul className="mt-1 space-y-0.5 text-small">
              {e.addresses.map((a) => (
                <li key={a} className="break-all"><Out url={a} className="text-fg-2 underline hover:text-fg">{a.replace(/^https?:\/\//, '')}</Out></li>
              ))}
            </ul>
          )}

          {!!e.brief?.length && (
            <>
              <H2>Brief</H2>
              <ul className="space-y-1.5 text-body text-fg">
                {e.brief.map((b, i) => (
                  <li key={i}>{b.text}{b.note && <span className="ml-1 text-small text-fg-3">({b.note})</span>}</li>
                ))}
              </ul>
            </>
          )}

          {!!e.stories?.length && (
            <>
              <H2>Stories</H2>
              <ul className="space-y-4">
                {e.stories.map((s) => (
                  <li key={s.story}>
                    <Link href={to.story(s.story)} className="text-heading text-fg hover:underline">{s.headline}</Link>
                    <Meta
                      parts={[
                        fmtDate(s.first_at),
                        !!s.voices && `${s.voices} ${s.voices === 1 ? 'voice' : 'voices'}`,
                        !!s.posts_total && `${s.posts_total} ${s.posts_total === 1 ? 'post' : 'posts'}`,
                      ]}
                    />
                    {!!s.posts?.length && <div className="mt-1.5 border-l border-line pl-3"><PostList posts={s.posts} /></div>}
                  </li>
                ))}
              </ul>
            </>
          )}

          {!!e.mentions?.length && (<><H2>Mentioned in</H2><PostList posts={e.mentions} /></>)}

          {!!e.timeline?.length && (
            <>
              <H2>Timeline</H2>
              <ol className="space-y-1 text-body">
                {e.timeline.map((t, i) => (
                  <li key={i} className="flex gap-3">
                    <span className="w-24 shrink-0 text-small text-fg-3">{fmtDate(t.at)}</span>
                    <span className="text-fg">{t.name}{t.kind && <span className="ml-1 text-small text-fg-3">{t.kind}</span>}</span>
                  </li>
                ))}
              </ol>
            </>
          )}
        </article>
      )}
    </Await>
  )
}
