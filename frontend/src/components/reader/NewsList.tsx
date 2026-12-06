import { Fragment, Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { toast } from 'sonner';

import { useApi } from '../../services/ApiContext';
import type { FeedItem, NewsMark, NewsOrder, NewsPage } from '../../services/api';
import { discussionWords, rowPosts } from '../../lib/discussion';
import { newsKey } from '../../hooks/useFeed';
import { useReaderMutations, type UnreadChange } from '../../hooks/useReaderMutations';
import { newsContext, type ContextEntry } from '../../lib/feedContext';
import { errorMessage } from '../../lib/apiError';
import { formatCount, plural } from '../../lib/format';
import { canSection as sectionsShown, newsLine, newsPart, newsRowOrder, rowOfStory, sectionTitles } from '../../lib/news';
import { feedItemDomId } from '../../lib/feedItem';
import { newsReadState } from '../../lib/story';
import { useAnnounce } from './LiveRegion';
import { PostList } from './FeedList';

const ConfirmDialog = lazy(() => import('../ops/ConfirmDialog'));
const MarkXNews = lazy(() => import('../markx/MarkXNews'));
const YourInterests = lazy(() => import('./YourInterests'));
const UNDO_MS = 5_000;

/** The rows with an unread post over the whole scope: the API's count, moved by what was read or unread since in
 *  the rows loaded. */
function unreadRows(pages: readonly NewsPage[]): number | null {
  const counted = pages[0]?.unread_rows;
  if (typeof counted !== 'number') return null;
  let moved = 0;
  for (const item of pages.flatMap((page) => page.items)) {
    if (!item.news || typeof item.news.unread !== 'number') continue;
    moved += Number(!newsReadState(item).read) - Number(item.news.unread > 0);
  }
  return Math.max(0, counted + moved);
}

/** News's parts, by when a story began: the last 48 hours, this week, then each earlier week. */
function sectionOf(item: FeedItem): string {
  return item.news ? newsPart(item.news).label : 'This week';
}

/** A News row's line: what its score is made of, then who covered it. */
function storyLine(item: FeedItem): string | undefined {
  return item.news && item.story ? newsLine(item.news, item.story) : undefined;
}

const RANKED = { name: 'News', sectionOf, storyLine };

const DISCUSSION_POSTS = 200;   // the counts' query names at most this many posts (the API's cap)
const ORDERS: NewsOrder[] = ['personal', 'ranked', 'coverage'];
const ORDER_WORDS: Record<NewsOrder, string> = { personal: 'For you', ranked: 'Global only', coverage: 'By coverage' };

/**
 * View news: the stories 2 or more of your sources covered, of the Main feed, a track or one source, in parts by
 * week, each in the API's order. A story is its lead's row (on a source's page its line first says the source's
 * part), its other posts one click away; reading it marks it as the feed does. Loaded a page at a time; it never
 * reorders under you. The rows are Mark X's ("Older News view" shows Mark IX's; when Mark X has none the API
 * answers Mark IX's and the page says so), ranked for the reader ("Notable for you"; "By coverage" is one click away).
 * v10.42: "For you" (the default) is that order times your interest; "Global only" the order without it.
 */
export default function NewsList({ scope, unread = false, helpOpen, onHelpOpenChange, onUnreadDelta }: {
  scope: string;
  /** News's Unread view: only the rows with an unread post. */
  unread?: boolean;
  helpOpen?: boolean;
  onHelpOpenChange?: (open: boolean) => void;
  onUnreadDelta?: (change: UnreadChange) => void;
}) {
  const api = useApi();
  const announce = useAnnounce();
  const mutations = useReaderMutations({ onUnreadDelta, scope });
  const [mark, setMark] = useState<NewsMark>('main');
  const [order, setOrder] = useState<NewsOrder | undefined>(undefined);   // undefined: the order the API's switch says
  const [confirm, setConfirm] = useState(false);
  const [confirmUsed, setConfirmUsed] = useState(false);
  const [interestsOpen, setInterestsOpen] = useState(false);   // v10.43: "Your interests"
  const [sectioned, setSectioned] = useState(false);   // 0286: Haiku's sections of Mark X's rows
  const [howBuilt, setHowBuilt] = useState(false);     // 0286: Mark X's own view of the rows, in place
  if (confirm && !confirmUsed) setConfirmUsed(true);
  const query = useInfiniteQuery({
    queryKey: newsKey(scope, mark, order, unread),
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }): Promise<NewsPage> => api.getNews({ scope, cursor: pageParam, signal, mark, order, unread }),
    // a page at a time (the API's first 50 rows, then next_cursor), loaded ahead as the feed's
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const sections = query.data?.pages[0]?.sections;
  const canSection = sectionsShown(sections);
  const derived = useMemo(() => {
    const loaded = query.data?.pages.flatMap((page) => page.items) ?? [];
    const items: FeedItem[] = newsRowOrder(loaded, sections, sectioned);
    const entries: ContextEntry[] = items.map((item) => ({ id: item.id, pageCursor: null }));
    return { items, groups: [], entries };
  }, [query.data, sectioned, sections]);
  // 0308: News opened at a story's row (`#story-<id>`, a story page's "News" link): scrolled to it once it is loaded
  const { hash } = useLocation();
  const shownRow = useRef<string | null>(null);
  const target = useMemo(() => rowOfStory(derived.items, hash), [derived.items, hash]);
  useEffect(() => {
    if (!target || shownRow.current === hash) return;
    shownRow.current = hash;
    document.getElementById(feedItemDomId(target.id))?.scrollIntoView?.({ block: 'center' });
  }, [hash, target]);
  const oneSource = scope.startsWith('source:');
  const first = query.data?.pages[0];
  const older = mark === 'ix';
  // the older view is offered only when the main News is Mark X's (a fallback already shows the older rows)
  const canSwitch = older || (first !== undefined && first.mark === 'x');
  // the other order of Mark X's rows, when the API says which one it sent
  const shownOrder = !older && first?.mark === 'x' ? first.order : undefined;
  // v10.42: For you (global x your interest), Global only, By coverage: the orders not shown, one click each.
  const otherOrders: NewsOrder[] = shownOrder ? ORDERS.filter((o) => o !== shownOrder) : [];
  const unreadCount = useMemo(() => unreadRows(query.data?.pages ?? []), [query.data]);

  // "Mark all News read" (the button, and Shift+A): every row the scope lists, after a confirm, with Undo
  const askMarkAll = useCallback(() => {
    if (unreadCount === 0) {
      announce('Nothing unread in News.');
      return;
    }
    setConfirm(true);
  }, [announce, unreadCount]);
  const confirmMarkAll = useCallback(async () => {
    setConfirm(false);
    try {
      const marked = await mutations.markAllNewsRead(scope, mark, query.data?.pages.flatMap((page) => page.items) ?? []);
      const message = `Marked ${plural(marked.length, 'post')} as read`;
      announce(message);
      toast.success(message, {
        duration: UNDO_MS,
        action: marked.length ? {
          label: 'Undo',
          onClick: () => {
            mutations.markUnread(marked).then(
              () => announce(`Restored ${plural(marked.length, 'post')} to unread`),
              (error: unknown) => {
                announce(errorMessage(error));
                toast.error(errorMessage(error));
              },
            );
          },
        } : undefined,
      });
    } catch (error) {
      announce(errorMessage(error));
      toast.error(errorMessage(error));
    }
  }, [announce, mark, mutations, query.data, scope]);
  // 0280: one ask for every shown row's discussion points
  const postIds = useMemo(() => [...new Set(derived.items.flatMap(rowPosts))].slice(0, DISCUSSION_POSTS), [derived.items]);
  const discussions = useQuery({
    queryKey: ['markx-discussion-counts', postIds.join(',')],
    queryFn: () => api.getMarkxDiscussionCounts(postIds),
    enabled: postIds.length > 0 && !older,
    staleTime: 5 * 60_000,
  });
  const counts = discussions.data;
  const sectionTitle = useMemo(() => sectionTitles(sections), [sections]);
  const ranked = useMemo(() => ({
    ...RANKED, rows: true, markAll: askMarkAll,
    // 0308: a row opens its post with News as its context, so j/k there walk these rows in this order
    context: newsContext(scope, { mark, order, unread, sectioned: sectioned && canSection }),
    sectionOf: sectioned && canSection ? (item: FeedItem) => sectionTitle(item) : RANKED.sectionOf,
    storyLine: (item: FeedItem) => {
      const line = storyLine(item);
      const talk = discussionWords(item, counts);
      return line && talk ? `${line} · ${talk}` : line;
    },
  }), [askMarkAll, counts, sectioned, canSection, sectionTitle, scope, mark, order, unread]);

  return (
    <>
      {unreadCount !== null ? (
        <p data-testid="news-unread" className="px-1 pb-2 text-[0.8125rem] tabular-nums text-fg-3">
          {unreadCount ? `${formatCount(unreadCount)} ${unreadCount === 1 ? 'story' : 'stories'} with unread posts` : 'Every story read'}
          {unreadCount ? (
            <>
              {' · '}
              <button type="button" className="underline underline-offset-2 hover:text-fg-1" onClick={askMarkAll}>
                Mark all News read
              </button>
            </>
          ) : null}
        </p>
      ) : null}
      {first?.fallback && first.note && !older ? (
        <p role="status" className="px-1 pb-2 text-[0.8125rem] text-fg-3">{first.note}</p>
      ) : null}
      {canSwitch ? (
        <p className="px-1 pb-2 text-[0.8125rem] text-fg-3">
          {older ? 'Older News view (Mark IX). ' : null}
          <button type="button" className="underline underline-offset-2 hover:text-fg-1"
            onClick={() => setMark(older ? 'main' : 'ix')}>
            {older ? 'Back to News' : 'Older News view'}
          </button>
          {otherOrders.length ? (
            <>
              {' · '}
              {shownOrder && shownOrder !== 'personal' ? `${ORDER_WORDS[shownOrder]}. ` : null}
              {otherOrders.map((o, n) => (
                <Fragment key={o}>
                  {n ? ' · ' : null}
                  <button type="button" className="underline underline-offset-2 hover:text-fg-1" onClick={() => setOrder(o)}>
                    {ORDER_WORDS[o]}
                  </button>
                </Fragment>
              ))}
            </>
          ) : null}
          {shownOrder ? (
            <>
              {' · '}
              <button type="button" aria-expanded={interestsOpen} className="underline underline-offset-2 hover:text-fg-1"
                onClick={() => setInterestsOpen(!interestsOpen)}>
                Your interests
              </button>
            </>
          ) : null}
          {canSection && !older && !howBuilt ? (
            <>
              {' · '}
              <button type="button" aria-pressed={sectioned} className="underline underline-offset-2 hover:text-fg-1"
                onClick={() => setSectioned(!sectioned)}>
                {sectioned ? 'By time' : 'In sections'}
              </button>
            </>
          ) : null}
          {first?.mark === 'x' && !older ? (
            <>
              {' · '}
              <button type="button" aria-pressed={howBuilt} className="underline underline-offset-2 hover:text-fg-1"
                onClick={() => setHowBuilt(!howBuilt)}>
                {howBuilt ? 'Back to News' : 'How Mark X built it'}
              </button>
            </>
          ) : null}
        </p>
      ) : null}
      {interestsOpen && shownOrder ? <Suspense fallback={null}><YourInterests /></Suspense> : null}
    {howBuilt ? (
      // every row with its tag against Mark IX, each post's why, what Mark IX had and left out (the old Mark X page)
      <Suspense fallback={null}><MarkXNews /></Suspense>
    ) : (
    <PostList
      feed={{ ...query, ...derived }}
      scope={scope}
      filter="all"
      view="stream"
      ranked={ranked}
      // a source alone is never News: it needs another source on the same story
      emptyTitle={unread ? 'No unread News' : oneSource ? 'No News from this source yet' : 'No News yet'}
      emptyDescription={unread
        ? 'Every story here is read. A post that joins a story shows it here again.'
        : oneSource
        ? 'News needs 2+ sources on one story.'
        : 'A story shows here when 2 or more of your sources cover it within days.'}
      helpOpen={helpOpen}
      onHelpOpenChange={onHelpOpenChange}
      onUnreadDelta={onUnreadDelta}
    />
    )}
    <Suspense fallback={null}>
      {confirmUsed ? (
        <ConfirmDialog
          open={confirm}
          title="Mark all News read?"
          description={`Every post of the ${unreadCount === null ? '' : `${formatCount(unreadCount)} `}${unreadCount === 1 ? 'story' : 'stories'} with unread posts in this News. You can undo this for 5 seconds.`}
          confirmLabel="Mark read"
          onConfirm={() => void confirmMarkAll()}
          onCancel={() => setConfirm(false)}
        />
      ) : null}
    </Suspense>
    </>
  );
}
