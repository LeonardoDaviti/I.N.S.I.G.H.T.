import { Suspense, lazy, useCallback, useEffect, useMemo, useState } from 'react';
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';

import type { FeedFilter, FeedView, ReaderView, UnreadCounts } from '../services/api';
import FeedList from '../components/reader/FeedList';
import FeedToolbar from '../components/reader/FeedToolbar';
import NewPostsPill from '../components/reader/NewPostsPill';
import ReaderNavRail from '../components/reader/ReaderNavRail';
import { LiveRegionProvider } from '../components/reader/LiveRegion';
import { FEED_FIXTURE_NAMES, isFeedFixtureName, type FeedFixtureName } from '../components/reader/fixtureNames';
import IngestionStatusNotice from '../components/ops/IngestionStatusNotice';
import { LoadingState } from '../components/states';
import DevDataSwitch from '../components/ops/DevDataSwitch';
import type { EmptyStateAction } from '../components/states';
import { feedKey, scopeUnreadCount, useUnreadCounts, type FeedFixture } from '../hooks/useFeed';
import { scopeLabel, useReaderDirectory } from '../hooks/useReaderDirectory';
import { scopeDelta, type UnreadChange } from '../hooks/useReaderMutations';
import { isFeedFilter, scopeFromRoute, scopeSettingsHref } from '../lib/feedContext';
import { formatCount, plural } from '../lib/format';
import TextLink from '../components/ui/TextLink';
import { formatRelativeTime } from '../lib/dates';
import { ingestionActivity } from '../lib/ingestionHealth';
import { searchHref } from '../lib/search';
import { loadAhead } from '../lib/loadAhead';
import { useMarkxState } from '../hooks/useMarkxOn';
import { isTopicTrack, useTrackCounts } from '../hooks/useTrackCounts';
import { StoriesStopped } from '../components/sources/NeedsAttention';

/**
 * How many posts arrived since the feed was loaded, from the scope's unread count. The baseline follows the
 * count down and is shifted by every change we applied to the cached count ourselves, so only real arrivals
 * raise the pill. Derived from the previous render, so rendering stays pure.
 */
function useNewPosts(current: number | null, resetKey: string, scope: string) {
  const [state, setState] = useState<{ key: string; baseline: number | null }>({ key: resetKey, baseline: current });
  let baseline = state.baseline;
  if (state.key !== resetKey) baseline = current;
  else if (current !== null && (baseline === null || current < baseline)) baseline = current;
  if (state.key !== resetKey || baseline !== state.baseline) setState({ key: resetKey, baseline });

  const count = current !== null && baseline !== null ? Math.max(0, current - baseline) : 0;
  const onUnreadDelta = useCallback((change: UnreadChange) => {
    const delta = scopeDelta(change, scope);
    if (!delta) return;
    setState((prev) => (prev.baseline === null ? prev : { ...prev, baseline: Math.max(0, prev.baseline + delta) }));
  }, [scope]);
  const reset = useCallback((value: number | null) => {
    setState((prev) => ({ ...prev, baseline: value }));
  }, []);
  return { count, onUnreadDelta, reset };
}

// News and Classics: their own chunks, loaded the first time they are shown (the reader's JS budget).
const NewsList = lazy(() => import('../components/reader/NewsList'));
const ClassicsList = lazy(() => import('../components/reader/ClassicsList'));
const SinceLooked = lazy(() => import('../components/reader/SinceLooked'));
const ScopeVoiceHeader = lazy(() => import('../components/voices/ScopeVoiceHeader'));
const TrackTopic = lazy(() => import('../components/tracks/TrackTopic'));

// What a reader opens next, loaded ahead once per page load: the post page first, then News and Classics.
const LOAD_AHEAD = [() => import('./PostDetailPage'), () => import('../components/reader/NewsList'), () => import('../components/reader/ClassicsList')];
let loadedAhead = false;

function isReaderView(value: string | null): value is ReaderView {
  return value === 'stream' || value === 'by_source' || value === 'news' || value === 'classics' || value === 'topic';
}

/** What Later costs: "Later · 6 posts · 52 min"; null when Later is empty. */
function laterSummary(counts: UnreadCounts | undefined): string | null {
  const later = counts?.later;
  if (!later?.count) return null;
  return ['Later', plural(later.count, 'post'), later.minutes ? `${formatCount(later.minutes)} min` : null].filter(Boolean).join(' · ');
}

/** Dev-only `?data=` fixtures, imported on demand (dropped from a production build); `pending` while loading. */
const loadFeedFixtures = import.meta.env.DEV ? () => import('../components/reader/fixtures') : null;

function useDevFeedFixture(name: FeedFixtureName | null): { fixture: FeedFixture | null; pending: boolean } {
  const [loaded, setLoaded] = useState<{ name: FeedFixtureName; fixture: FeedFixture } | null>(null);
  useEffect(() => {
    if (!name || !loadFeedFixtures || loaded?.name === name) return undefined;
    let live = true;
    void loadFeedFixtures().then((module) => {
      if (live) setLoaded({ name, fixture: module.feedFixture(name) });
    });
    return () => {
      live = false;
    };
  }, [loaded?.name, name]);
  const fixture = name && loaded?.name === name ? loaded.fixture : null;
  return { fixture, pending: Boolean(name && loadFeedFixtures) && !fixture };
}

/**
 * The reader home: `/` and `/read/:scopeKind/:scopeId?`, opening on the unread main feed. Scope, filter and view
 * are in the URL (the post flow persists locally). Owns the live region, the shortcut help and the new-posts pill.
 */
export default function ReaderPage() {
  const { scopeKind, scopeId } = useParams();
  const scope = scopeFromRoute(scopeKind, scopeId);
  if (!scope) return <Navigate to="/" replace />;
  return <Reader key={scope} scope={scope} />;
}

function Reader({ scope }: { scope: string }) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const rawFilter = params.get('filter');
  const filter: FeedFilter = isFeedFilter(rawFilter) ? rawFilter : 'unread';
  // One source has nothing to group by source; its News and Classics are its stories and the classics it cites.
  const oneSource = scope.startsWith('source:');
  const rawView = params.get('view');
  const oneTrack = scope.startsWith('folder:');
  const markxState = useMarkxState();
  const markxOn = markxState === true;
  const urlView: ReaderView | null = isReaderView(rawView) && !(oneSource && rawView === 'by_source')
    && !(rawView === 'topic' && !oneTrack) ? rawView : null;
  // A topic track (Mark X on) opens on Topic; Stream is one click away (`?view=stream`). Anything else opens on Stream.
  const topics = useTrackCounts(oneTrack);
  const topicTrack = oneTrack && markxOn && isTopicTrack(topics.data, scope.slice('folder:'.length));
  const defaultView: ReaderView = topicTrack ? 'topic' : 'stream';
  // A topic track's lists hold only its posts; `?all_sources=1` lists every post of its sources. The server agrees.
  const allSources = topicTrack && params.get('all_sources') === '1';
  const trackCount = topicTrack ? topics.data?.by_track[scope.slice('folder:'.length)] : undefined;
  // Not known yet (Mark X being asked, or the topics loading): the feed waits rather than flash Stream first.
  const viewPending = oneTrack && !urlView && (markxState === undefined || topics.pending);
  const readerView: ReaderView = urlView ?? defaultView;
  const ranked = readerView === 'news' || readerView === 'classics' || readerView === 'topic';
  const view: FeedView = readerView === 'by_source' ? 'by_source' : 'stream';
  const newsUnread = readerView === 'news' && params.get('news') === 'unread';
  const newsSince = readerView === 'news' && params.get('news') === 'since';
  const dataName = import.meta.env.DEV ? params.get('data') : null;
  const { fixture, pending: fixturePending } = useDevFeedFixture(isFeedFixtureName(dataName) ? dataName : null);
  const [navOpen, setNavOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);

  const counts = useUnreadCounts(fixture);
  const { folders, sourceNames, health } = useReaderDirectory();
  const activity = fixture ? null : ingestionActivity(health.data?.rows);
  const stopped = activity?.stopped ?? false;
  const [voiceName, setVoiceName] = useState<string | null>(null);
  const title = scope.startsWith('voice:') ? (voiceName ?? 'Voice') : scopeLabel(scope, folders.data, sourceNames);
  // A topic track's own items counted (the server's, refreshed with the unread counts), unless every post is listed.
  // 0308: a track's count is not known while Mark X or the topics are asked: the pill starts counting only then (the
  // folder's count first, then the track's own, read as new posts arriving: a false "N new posts" on open).
  const countPending = oneTrack && (markxState === undefined || topics.pending);
  const scopeCount = countPending ? null : trackCount && !allSources ? trackCount.unread : scopeUnreadCount(counts.data, scope);
  const updates = oneSource && Boolean(health.data?.rows.find((row) => `source:${row.source_id}` === scope)?.watch_changes);

  const currentKey = useMemo(() => feedKey(scope, filter, view, fixture?.name, allSources), [allSources, filter, fixture?.name, scope, view]);
  // The track's own count is not patched as posts are read (only refetched): the pill's baseline follows it down.
  const ownCount = Boolean(trackCount && !allSources);
  // Which count the pill reads is part of its key: a switch of counts starts a new baseline, never "new posts".
  const newPosts = useNewPosts(scopeCount, JSON.stringify([...currentKey, ownCount ? 'track' : 'scope']), scope);
  const onUnreadDelta = ownCount ? undefined : newPosts.onUnreadDelta;
  const waiting = trackCount && !allSources && (readerView === 'stream' || readerView === 'by_source') ? trackCount.waiting ?? 0 : 0;

  useEffect(() => {
    document.title = `${title} · INSIGHT`;
  }, [title]);

  useEffect(() => {
    if (loadedAhead) return undefined;
    const cache = queryClient.getQueryCache();
    const tryLoad = () => {
      loadedAhead = loadAhead({
        ready: queryClient.isFetching() === 0 && (ranked || cache.find({ queryKey: currentKey })?.state.status === 'success'),
        saveData: (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData === true,
        whenIdle: (run) => (window.requestIdleCallback ? window.requestIdleCallback(run, { timeout: 5000 }) : window.setTimeout(run, 2000)),
        loaders: LOAD_AHEAD,
      });
      return loadedAhead;
    };
    if (tryLoad()) return undefined;
    const unsubscribe = cache.subscribe(() => {
      if (!loadedAhead && tryLoad()) unsubscribe();
    });
    return unsubscribe;
  }, [currentKey, queryClient, ranked]);

  const setParam = useCallback((name: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value === null) next.delete(name);
    else next.set(name, value);
    setParams(next, { replace: true });
  }, [params, setParams]);

  const railSearch = useMemo(() => {
    const keep = new URLSearchParams();
    // Later and Kept are the Main feed's lists, not a way to read a track or source; History stays as All does.
    if (!ranked && (filter === 'all' || filter === 'history')) keep.set('filter', filter);
    if (urlView && urlView !== 'stream') keep.set('view', urlView);
    if (dataName) keep.set('data', dataName);
    const text = keep.toString();
    return text ? `?${text}` : '';
  }, [dataName, filter, ranked, urlView]);

  const showNewPosts = useCallback(() => {
    void queryClient.resetQueries({ queryKey: currentKey, exact: true });
    newPosts.reset(scopeCount);
    window.scrollTo({ top: 0 });
  }, [currentKey, newPosts, queryClient, scopeCount]);

  // Memoised: FeedList is memo()ised, so a counts refetch re-renders the toolbar and the rail, not every row.
  const showAll = useCallback(() => setParam('filter', 'all'), [setParam]);
  const empty = useMemo((): { title: string; description?: string; action?: EmptyStateAction } => {
    if (filter === 'unread' && stopped) {
      // An empty unread feed with nothing fetching is not "caught up" (the notice above says why).
      return { title: 'No new posts: ingestion has stopped', description: 'Nothing has been fetched for over a day, so nothing new can arrive.', action: { label: 'Show all', onClick: showAll } };
    }
    if (filter === 'unread') {
      return { title: 'You’re all caught up', description: 'Nothing unread.', action: { label: 'Show all', onClick: showAll } };
    }
    if (filter === 'later') {
      return { title: 'Nothing in Later', description: 'Press l on a post, or its clock button, to read it later. Finishing it takes it out.', action: { label: 'Show all', onClick: showAll } };
    }
    if (filter === 'starred') {
      return { title: 'No kept posts', description: 'Press s on a post, or the star on a read one, to keep it here.', action: { label: 'Show all', onClick: showAll } };
    }
    if (filter === 'updated') {
      return { title: 'No updated pages yet', description: 'A page that changes comes back here with what changed.', action: { label: 'Show all', onClick: showAll } };
    }
    if (filter === 'history') {
      return { title: 'Posts you open show up here', description: 'Each post once, at the last time you opened it, newest first.', action: { label: 'Show all', onClick: showAll } };
    }
    if (scope === 'all') {
      return { title: 'No posts yet', description: 'Add a source to start reading. Ingestion collects its posts.', action: { label: 'Add a source', href: '/settings/sources' } };
    }
    return {
      title: 'No posts here yet',
      description: 'Posts appear once ingestion collects them.',
      action: { label: scope.startsWith('folder:') ? 'This track in Sources' : 'This source in Sources', href: scopeSettingsHref(scope) ?? '/settings/sources', quiet: true },
    };
  }, [filter, scope, showAll, stopped]);

  // The unread count says nothing about the Kept or Later lists; the Main feed's Later says what it costs.
  const later = laterSummary(counts.data);
  let subtitle = scopeCount !== null && filter !== 'starred' && filter !== 'later' && filter !== 'updated' && filter !== 'history' ? `${formatCount(scopeCount)} unread` : null;
  if (filter === 'later') subtitle = scope === 'all' ? later : null;
  if (ranked) subtitle = null;
  const laterLine = scope === 'all' && filter !== 'later' && !ranked && later ? later : null;

  return (
    <LiveRegionProvider>
      <div className="flex min-h-[calc(100dvh-var(--topbar-h))] bg-bg text-fg">
        <ReaderNavRail
          scope={scope}
          counts={counts.data}
          search={railSearch}
          drawerOpen={navOpen}
          onDrawerOpenChange={setNavOpen}
        />
        <div className="min-w-0 flex-1">
          <FeedToolbar
            title={title}
            titleHref={scopeSettingsHref(scope)}
            subtitle={subtitle}
            filter={filter}
            onFilterChange={(value) => setParam('filter', value === 'unread' ? null : value)}
            updates={updates || filter === 'updated'}
            view={readerView}
            onViewChange={(value) => setParam('view', value === defaultView ? null : value)}
            onOpenNav={() => setNavOpen(true)}
            onOpenHelp={() => setHelpOpen(true)}
            oneSource={oneSource}
            topic={oneTrack && (markxOn || readerView === 'topic')}
            allSources={topicTrack ? { on: allSources, onChange: (on) => setParam('all_sources', on ? '1' : null) } : null}
            newsShow={{ value: newsSince ? 'since' : newsUnread ? 'unread' : 'all', onChange: (value) => setParam('news', value === 'all' ? null : value) }}
            pill={ranked ? null : <NewPostsPill count={newPosts.count} onShow={showNewPosts} />}
            // Scoped to what is on screen: this scope, and Later, Kept or History when that is the list shown.
            onSearch={(q) => navigate(searchHref({ q, scope, filter: filter === 'later' || filter === 'starred' || filter === 'history' ? filter : 'all' }))}
          />
          <div className="w-full max-w-5xl px-3 pb-32 pt-3 sm:px-6 lg:px-8">
            <div className="min-w-0">
              {stopped ? (
                <IngestionStatusNotice
                  state="stopped"
                  testId="reader-ingestion-stopped"
                  linkToIngestion
                  className="mb-3"
                  message={activity?.lastAttemptAt
                    ? `The last fetch was ${formatRelativeTime(activity.lastAttemptAt)}. New posts arrive only once ingestion runs again.`
                    : 'No source has been fetched yet. New posts arrive only once ingestion runs.'}
                />
              ) : null}
              {laterLine ? (
                <p className="mb-3 px-1 text-[0.8125rem] tabular-nums">
                  <TextLink to="/?filter=later" data-testid="reader-later-line" className="text-fg-2 decoration-transparent hover:decoration-fg-3">{laterLine}</TextLink>
                </p>
              ) : null}
              {waiting > 0 ? (
                <p className="mb-3 px-1 text-[0.8125rem] tabular-nums text-fg-3" data-testid="reader-track-waiting">
                  {formatCount(waiting)} {waiting === 1 ? 'post from its sources is' : 'posts from its sources are'} still being judged
                </p>
              ) : null}
              {oneSource || scope.startsWith('voice:') ? (
                <Suspense fallback={null}><ScopeVoiceHeader scope={scope} onName={setVoiceName} /></Suspense>
              ) : null}
              {viewPending ? <LoadingState label="Loading" rows={6} /> : readerView === 'news' ? (
                <Suspense fallback={<LoadingState label="Loading News" rows={6} />}>
                  <StoriesStopped />
                  {newsSince ? <SinceLooked /> : <NewsList scope={scope} unread={newsUnread} helpOpen={helpOpen} onHelpOpenChange={setHelpOpen} onUnreadDelta={newPosts.onUnreadDelta} />}
                </Suspense>
              ) : readerView === 'topic' ? (
                <Suspense fallback={<LoadingState label="Loading the topic" rows={6} />}>
                  <TrackTopic folderId={scope.slice('folder:'.length)} />
                </Suspense>
              ) : readerView === 'classics' ? (
                <Suspense fallback={<LoadingState label="Loading Classics" rows={6} />}>
                  <ClassicsList scope={scope} />
                </Suspense>
              ) : fixturePending ? <LoadingState label="Loading demo data" rows={6} /> : (
              <FeedList
                scope={scope}
                filter={filter}
                view={view}
                fixture={fixture}
                emptyTitle={empty.title}
                emptyDescription={empty.description}
                emptyAction={empty.action}
                helpOpen={helpOpen}
                onHelpOpenChange={setHelpOpen}
                onUnreadDelta={onUnreadDelta}
                allSources={allSources}
              />
              )}
            </div>
          </div>
        </div>
      </div>
      <DevDataSwitch options={FEED_FIXTURE_NAMES} />
    </LiveRegionProvider>
  );
}
