// Showcase (0284): the public build's pages, read from the static export (data/*.json).
// Self-contained on purpose: the app's FeedItem (useSeen, the media proxy), routes and /api clients are never imported.
import { useEffect } from 'react'
import { EntityPage } from './EntityPage'
import { NewsPage } from './NewsPage'
import { match, usePath, type Route } from './router'
import { StoryPage } from './StoryPage'
import { TablePage, TrackPage, WeekPage } from './TrackPages'
import { NotFound, Shell } from './ui'

const GITHUB = 'https://github.com/LeonardoDaviti/I.N.S.I.G.H.T.'

function AboutPage() {
  return (
    <article className="max-w-reading text-body text-fg">
      <h1 className="text-title">About</h1>
      <p className="mt-4">
        <strong>INSIGHT Showcase (beta).</strong> A view-only copy of one person's INSIGHT: a self-hosted reader that
        groups news from about 500 sources into stories, entities and tracks. Headlines, short excerpts and links to the
        originals; every article belongs to its publisher. Open source:{' '}
        <a href={GITHUB} target="_blank" rel="noopener noreferrer" className="underline">github.com/LeonardoDaviti/I.N.S.I.G.H.T.</a>{' '}
        We count page views (Cloudflare Web Analytics, no cookies) and which links are opened, and keep what you send
        through the feedback form; nothing else, nothing personal. To have a page removed, write to{' '}
        <strong>(contact to come)</strong>.
      </p>
    </article>
  )
}

function Page({ route }: { route: Route }) {
  switch (route.page) {
    case 'news': return <NewsPage />
    case 'story': return <StoryPage id={route.id} />
    case 'entity': return <EntityPage id={route.id} />
    case 'track': return <TrackPage id={route.id} />
    case 'week': return <WeekPage id={route.id} week={route.week} />
    case 'table': return <TablePage id={route.id} kind={route.kind} />
    case 'about': return <AboutPage />
    default: return <NotFound />
  }
}

const TITLES: Record<Route['page'], string> = {
  news: 'News', story: 'Story', entity: 'Entity', track: 'Track', week: 'Week', table: 'Table', about: 'About', notfound: 'Not found',
}

export function PublicApp() {
  const path = usePath()
  const route = match(path)
  useEffect(() => {
    document.title = `${TITLES[route.page]} · INSIGHT Showcase`
  }, [route.page])
  return (
    <Shell>
      <Page key={path} route={route} />
    </Shell>
  )
}
