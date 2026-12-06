import { Fragment, Suspense, lazy, memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';

import type { FeedFilter, FeedGroup as FeedGroupData, FeedItem as FeedItemData, FeedView } from '../../services/api';
import { useFeed, type FeedFixture } from '../../hooks/useFeed';
import { usePrefetchPost } from '../../hooks/usePost';
import { useReaderMutations, type UnreadChange } from '../../hooks/useReaderMutations';
import { useKeyboardShortcuts } from '../../hooks/useKeyboardShortcuts';
import { useShortcutPreference } from '../../hooks/useShortcutPreference';
import { feedNavigation, initialNavState, type NavAction, type NavIntent } from '../../lib/feedNavigation';
import { postHref, type ContextEntry, type FeedContext } from '../../lib/feedContext';
import { errorMessage } from '../../lib/apiError';
import { plural } from '../../lib/format';
import { feedDayHeading, feedDayKey } from '../../lib/dates';
import { EmptyState, ErrorState, LoadingState, Notice, FOCUS_RING, PRESS_FEEDBACK, type EmptyStateAction } from '../states';
import FeedItem from './FeedItem';
import { SeenSurfaceContext } from '../../hooks/useSeen';
import { feedItemDomId } from '../../lib/feedItem';
import { newsReadState } from '../../lib/story';
import { batchYears, lateBatches, type LateBatch } from '../../lib/lateBatches';
import { recallSelection, rememberSelection } from '../../lib/readerSelection';
import FeedGroup from './FeedGroup';
import { useAnnounce } from './LiveRegion';

export interface FeedListProps {
  scope: string;
  filter: FeedFilter;
  view: FeedView;
  fixture?: FeedFixture | null;
  emptyTitle?: string;
  emptyDescription?: ReactNode;
  emptyAction?: EmptyStateAction;
  /** Controlled shortcut help (the toolbar's ? button); uncontrolled when omitted. */
  helpOpen?: boolean;
  onHelpOpenChange?: (open: boolean) => void;
  /** Each local change applied to the cached unread counts (for the "N new posts" pill). */
  onUnreadDelta?: (change: UnreadChange) => void;
  /** A topic track (Mark X on): every post of its sources, not only its items. */
  allSources?: boolean;
}

const UNDO_MS = 5_000;

// opened by a key or a click, never on the first paint: own chunks, loaded on first open and kept mounted after,
// so closing still animates (the reader's JS budget)
const ShortcutHelp = lazy(() => import('./ShortcutHelp'));
const ConfirmDialog = lazy(() => import('../ops/ConfirmDialog'));
const PREFETCH_DELAY_MS = 150;

/** What the list reads from its query: `useFeed`'s shape, and `useSearch`'s. */
export interface PostListData {
  items: FeedItemData[];
  groups: FeedGroupData[];
  entries: ContextEntry[];
  data?: unknown;
  error: Error | null;
  isPending: boolean;
  isError: boolean;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  isFetchNextPageError: boolean;
  fetchNextPage: () => Promise<unknown>;
  refetch: () => Promise<unknown>;
}

export interface PostListProps extends Omit<FeedListProps, 'fixture'> {
  feed: PostListData;
  /** The dev fixtures: nothing is written and nothing prefetched. */
  dryRun?: boolean;
  /** Search results: rows show their matching line and date (no day headers), open with no feed context, and
   *  Shift+A does not mark through. */
  search?: boolean;
  /** A ranked list (News): rows in the order given under the headings `sectionOf` names; each row shows its date
   *  and opens on its own, and Shift+A does not mark through. */
  ranked?: {
    name: string; sectionOf: (item: FeedItemData) => string; storyLine: (item: FeedItemData) => string | undefined;
    /** A row is read when every post of it is; `m` and opening its lead mark them all. */
    rows?: boolean;
    /** Shift+A asks to mark the whole list read ("Mark all News read"). */
    markAll?: () => void;
    /** The context a row's post opens with (News, 0308): j/k there walk the list's rows. None: it opens on its own. */
    context?: FeedContext;
  };
}

/** One line for an archive read's old finds of one source (0286): "Found 20 older posts from Stripe Newsroom ·
 *  2023 · Show"; Show makes them rows again. */
function LateBatchLine({ batch, onOpen }: { batch: LateBatch; onOpen: (key: string) => void }) {
  const years = batchYears(batch);
  return (
    <div data-late-batch={batch.key} className="flex flex-wrap items-baseline gap-x-2 px-1 py-2 text-[0.8125rem] text-fg-2">
      <span>
        Found {plural(batch.ids.length, 'older post')}{batch.source ? ` from ${batch.source}` : ''}{years ? ` · published ${years}` : ''}
      </span>
      <button type="button" className={`tap-area underline underline-offset-2 hover:text-fg-1 ${FOCUS_RING}`} onClick={() => onOpen(batch.key)}>
        Show
      </button>
    </div>
  );
}

/** The reader list: FeedList loads the feed; the search page hands its results to PostList. */
function FeedList({ fixture = null, ...props }: FeedListProps) {
  const feed = useFeed({ scope: props.scope, filter: props.filter, view: props.view, fixture, allSources: props.allSources });
  return <PostList feed={feed} dryRun={Boolean(fixture)} {...props} />;
}

/**
 * The list itself: renders the posts, owns the j/k selection (by post id, through `feedNavigation`), the optimistic
 * read, Later and Keep toggles, mark-read-through with its confirmation and Undo, and infinite loading (an
 * IntersectionObserver sentinel plus a "Load more" button).
 */
function PostListBody({
  feed, scope, filter, view, dryRun = false, search = false, ranked, emptyTitle, emptyDescription, emptyAction,
  helpOpen, onHelpOpenChange, onUnreadDelta, allSources = false,
}: PostListProps) {
  const announce = useAnnounce();
  const navigate = useNavigate();
  const prefetch = usePrefetchPost();
  const mutations = useReaderMutations({ dryRun, onUnreadDelta, scope });
  const [shortcutsOn] = useShortcutPreference();
  const [internalHelp, setInternalHelp] = useState(false);
  const help = helpOpen ?? internalHelp;
  const setHelp = onHelpOpenChange ?? setInternalHelp;
  const [confirm, setConfirm] = useState<{ through: FeedItemData; count: number } | null>(null);
  const [helpUsed, setHelpUsed] = useState(help);
  const [confirmUsed, setConfirmUsed] = useState(false);
  if (help && !helpUsed) setHelpUsed(true);
  if (confirm && !confirmUsed) setConfirmUsed(true);

  const { items: allItems, groups, entries } = feed;
  // 0286: an archive read's old finds of one source fold into one line in the stream (20 Stripe Newsroom posts of
  // 2023 sat at the top of the newest); opened, they are rows again. Search, News, Later and History never fold.
  const foldLate = !search && !ranked && view === 'stream' && filter !== 'later' && filter !== 'history';
  const batches = useMemo(() => (foldLate ? lateBatches(allItems) : []), [foldLate, allItems]);
  const [openBatches, setOpenBatches] = useState<ReadonlySet<string>>(() => new Set());
  const { items, batchBefore, batchesAtEnd } = useMemo(() => {
    const folded = batches.filter((b) => !openBatches.has(b.key));
    const hidden = new Set(folded.flatMap((b) => b.ids));
    const shown = allItems.filter((item) => !hidden.has(item.id));
    const before = new Map<string, LateBatch[]>();
    const atEnd: LateBatch[] = [];
    for (const b of folded) {
      const last = allItems.findIndex((item) => item.id === b.ids[b.ids.length - 1]);
      const next = allItems.slice(last + 1).find((item) => !hidden.has(item.id));
      if (next) before.set(next.id, [...(before.get(next.id) ?? []), b]);
      else atEnd.push(b);
    }
    return { items: shown, batchBefore: before, batchesAtEnd: atEnd };
  }, [allItems, batches, openBatches]);
  const openBatch = useCallback((key: string) => setOpenBatches((was) => new Set([...was, key])), []);
  // a read or star patch replaces `items` but not its ids: key the ids on their joined value so the selection
  // reducer is not re-synced on every toggle
  const idsKey = useMemo(() => items.map((item) => item.id).join('\n'), [items]);
  const ids = useMemo(() => (idsKey ? idsKey.split('\n') : []), [idsKey]);
  // day headers for the stream, computed once per items array. Later (order saved) and ranked lists have none;
  // History's `sort_at` is the last open, so it groups by the day you opened it.
  const byDay = filter !== 'later' && !search && !ranked;
  const sectionOf = ranked?.sectionOf;
  const days = useMemo(() => {
    let previous: string | null = null;
    return items.map((item) => {
      const key = sectionOf ? sectionOf(item) : feedDayKey(item.sort_at);
      const first = (byDay || Boolean(sectionOf)) && key !== previous;
      previous = key;
      return { label: sectionOf ? key : feedDayHeading(item.sort_at), first };
    });
  }, [byDay, items, sectionOf]);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const itemsById = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const pageCursorById = useMemo(() => new Map(entries.map((entry) => [entry.id, entry.pageCursor])), [entries]);

  const contextFor = useCallback((item: FeedItemData): FeedContext | null => {
    // a search result is not a place in a feed: it opens on its own; a ranked list's row, with the list's context
    if (search) return null;
    if (ranked) return ranked.context ?? null;
    // A group's posts are the newest of their source, so they sit on that source's first page.
    if (view === 'by_source') return { scope: `source:${item.source_id}`, filter, cursor: null };
    return { scope, filter, cursor: pageCursorById.get(item.id) ?? null };
  }, [filter, pageCursorById, ranked, scope, search, view]);
  const itemHref = useCallback((item: FeedItemData) => postHref(item.id, contextFor(item)), [contextFor]);

  // ---- actions ----
  const rows = Boolean(ranked?.rows);
  const toggleRead = useCallback((item: FeedItemData) => {
    if (rows) {
      // a News row's every post, one request; Undo restores each post as it was
      const read = !newsReadState(item).read;
      mutations.setRowRead(item, read).then(
        (changed) => {
          const message = `Marked ${plural(changed.length, 'post')} as ${read ? 'read' : 'unread'}`;
          announce(message);
          toast.success(message, {
            duration: UNDO_MS,
            action: changed.length ? {
              label: 'Undo',
              onClick: () => {
                mutations.markIds(changed, !read).then(
                  () => announce(`Restored ${plural(changed.length, 'post')}`),
                  (error: unknown) => {
                    announce(errorMessage(error));
                    toast.error(errorMessage(error));
                  },
                );
              },
            } : undefined,
          });
        },
        (error: unknown) => {
          announce(errorMessage(error));
          toast.error(errorMessage(error));
        },
      );
      return;
    }
    const read = !item.read_at;
    mutations.setRead(item, read).then(
      () => announce(read ? 'Marked as read' : 'Marked as unread'),
      (error: unknown) => {
        announce(errorMessage(error));
        toast.error(errorMessage(error));
      },
    );
  }, [announce, mutations, rows]);

  const toggleStar = useCallback((item: FeedItemData) => {
    const starred = !item.starred_at;
    mutations.setStarred(item, starred).then(
      () => announce(starred ? 'Kept' : 'No longer kept'),
      (error: unknown) => {
        announce(errorMessage(error));
        toast.error(errorMessage(error));
      },
    );
  }, [announce, mutations]);

  const toggleLater = useCallback((item: FeedItemData) => {
    const later = !item.later_at;
    mutations.setLater(item, later).then(
      () => announce(later ? 'Saved for later' : 'Removed from Later'),
      (error: unknown) => {
        announce(errorMessage(error));
        toast.error(errorMessage(error));
      },
    );
  }, [announce, mutations]);

  const openItem = useCallback((item: FeedItemData) => {
    rememberSelection(item.id);
    if (!item.read_at) {
      // opening is not finishing: a post in Later stays there. A News row read for the first time is read whole,
      // so a post that joins later shows as new; a lead already read leaves its new lines unread.
      (rows ? mutations.setRowRead(item, true) : mutations.setRead(item, true, { keepLater: true })).catch(() => {
        // opening the post records the open (and read_at) server-side as well
      });
    }
  }, [mutations, rows]);

  const markAll = ranked?.markAll;
  const askMarkThrough = useCallback((item: FeedItemData) => {
    if (markAll) {
      markAll();
      return;
    }
    if (view === 'by_source' || filter === 'later' || filter === 'history' || search || ranked) {
      // Later, History, a search and News are not in the feed's order: "up to here" would mean something else
      let message = 'Mark read up to here works in the Stream view.';
      if (filter === 'later') message = 'Mark read up to here does not work in Later.';
      if (filter === 'history') message = 'Mark read up to here does not work in History.';
      if (search) message = 'Mark read up to here does not work in search results.';
      if (ranked) message = `Mark read up to here does not work in ${ranked.name}.`;
      announce(message);
      toast(message);
      return;
    }
    const loaded = itemsRef.current;
    const end = loaded.findIndex((candidate) => candidate.id === item.id);
    const count = loaded.slice(0, end + 1).filter((candidate) => !candidate.read_at).length;
    if (!count) {
      announce('Nothing unread up to here.');
      return;
    }
    setConfirm({ through: item, count });
  }, [announce, filter, markAll, ranked, search, view]);

  const confirmMarkThrough = useCallback(async () => {
    const pending = confirm;
    setConfirm(null);
    if (!pending || !items.length) return;
    try {
      const marked = await mutations.markReadThrough(scope, pending.through, items[0], items, allSources);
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
  }, [allSources, announce, confirm, items, mutations, scope]);

  // ---- keyboard selection ----
  const [nav, setNav] = useState(() => initialNavState());
  const navRef = useRef(nav);
  const latest = useRef({ itemsById, itemHref, toggleRead, toggleStar, toggleLater, openItem, askMarkThrough, feed, navigate });
  latest.current = { itemsById, itemHref, toggleRead, toggleStar, toggleLater, openItem, askMarkThrough, feed, navigate };

  const runIntent = useCallback((intent: NavIntent | null) => {
    if (!intent) return;
    const ctx = latest.current;
    if (intent.kind === 'focus') {
      const element = document.getElementById(feedItemDomId(intent.id));
      element?.focus({ preventScroll: true });
      element?.scrollIntoView?.({ block: 'nearest' });
      return;
    }
    if (intent.kind === 'loadMore') {
      if (ctx.feed.hasNextPage && !ctx.feed.isFetchingNextPage) void ctx.feed.fetchNextPage();
      return;
    }
    const item = ctx.itemsById.get(intent.id);
    if (!item) return;
    if (intent.kind === 'open') {
      ctx.openItem(item);
      ctx.navigate(ctx.itemHref(item));
    } else if (intent.kind === 'toggleRead') ctx.toggleRead(item);
    else if (intent.kind === 'toggleStar') ctx.toggleStar(item);
    else if (intent.kind === 'toggleLater') ctx.toggleLater(item);
    else if (intent.kind === 'markThrough') ctx.askMarkThrough(item);
  }, []);

  const dispatch = useCallback((action: NavAction) => {
    const next = feedNavigation(navRef.current, action);
    navRef.current = next;
    setNav(next);
    runIntent(next.intent);
  }, [runIntent]);

  useEffect(() => {
    dispatch({ type: 'sync', ids, hasMore: Boolean(feed.hasNextPage) });
  }, [dispatch, feed.hasNextPage, ids]);

  // Back from a post: select (and scroll to) the post read last, once it is loaded.
  const restored = useRef(false);
  useEffect(() => {
    if (restored.current || !ids.length) return;
    restored.current = true;
    const last = recallSelection();
    if (last && ids.includes(last)) dispatch({ type: 'select', id: last, focus: true });
  }, [dispatch, ids]);

  const select = useCallback((id: string) => {
    if (navRef.current.selectedId !== id) dispatch({ type: 'select', id });
  }, [dispatch]);

  useKeyboardShortcuts({
    j: () => dispatch({ type: 'next' }),
    k: () => dispatch({ type: 'prev' }),
    o: () => dispatch({ type: 'open' }),
    Enter: () => dispatch({ type: 'open' }),
    m: () => dispatch({ type: 'toggleRead' }),
    s: () => dispatch({ type: 'toggleStar' }),
    l: () => dispatch({ type: 'toggleLater' }),
    A: () => dispatch({ type: 'markThrough' }),
    '?': () => setHelp(true),
  }, { enabled: !confirm && !help, singleKeys: shortcutsOn });

  // Prefetch the selected post and the one after it, so `o` opens from cache.
  // Debounced: a held j passes rows faster than they could be read.
  const selectedId = nav.selectedId;
  useEffect(() => {
    if (dryRun || !selectedId) return undefined;
    const timer = window.setTimeout(() => {
      prefetch(selectedId);
      const index = ids.indexOf(selectedId);
      if (index >= 0 && index + 1 < ids.length) prefetch(ids[index + 1]);
    }, PREFETCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [dryRun, ids, prefetch, selectedId]);

  // ---- infinite loading ----
  const sentinel = useRef<HTMLDivElement | null>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage, isFetchNextPageError } = feed;
  useEffect(() => {
    const node = sentinel.current;
    if (!node || !hasNextPage || isFetchNextPageError || typeof IntersectionObserver === 'undefined') return undefined;
    const observer = new IntersectionObserver((entriesSeen) => {
      if (entriesSeen.some((entry) => entry.isIntersecting) && !isFetchingNextPage) void fetchNextPage();
    }, { rootMargin: '600px 0px' });
    observer.observe(node);
    return () => observer.disconnect();
  }, [fetchNextPage, hasNextPage, isFetchNextPageError, isFetchingNextPage]);

  // ---- render ----
  const shared = {
    selectedId,
    onSelect: select,
    onOpen: openItem,
    onToggleRead: toggleRead,
    onToggleStar: toggleStar,
    onToggleLater: toggleLater,
  };
  const tabbableId = selectedId ?? ids[0] ?? null;

  let body;
  if (feed.isPending) {
    body = <LoadingState label={search ? 'Searching' : 'Loading feed'} rows={6} />;
  } else if (feed.isError && !feed.data) {
    body = <ErrorState title={search ? 'Could not search' : 'Could not load the feed'} error={feed.error} onRetry={() => void feed.refetch()} />;
  } else if (!items.length && !groups.length) {
    body = (
      <EmptyState
        title={emptyTitle ?? 'Nothing here yet'}
        description={emptyDescription}
        action={emptyAction}
      />
    );
  } else {
    body = (
      <>
        {view === 'by_source' ? (
          <div aria-label="Posts by source" role="region" aria-busy={isFetchingNextPage} className="flex flex-col gap-6">
            {groups.map((group) => (
              <FeedGroup key={group.source_id} group={group} tabbableId={tabbableId} itemHref={itemHref} {...shared} />
            ))}
          </div>
        ) : (
          // an ARIA feed owns articles only: the day headers are aria-hidden and each row reads its own day out
          <div role="feed" aria-label={search ? 'Search results' : ranked?.name ?? 'Posts'} aria-busy={isFetchingNextPage} className={"flex flex-col gap-2"}>
            {items.map((item, index) => (
              <Fragment key={item.id}>
                {(batchBefore.get(item.id) ?? []).map((b) => <LateBatchLine key={b.key} batch={b} onOpen={openBatch} />)}
                {days[index].first ? (
                  <div aria-hidden="true" data-day-header className={`px-1 pb-0.5 text-[0.8125rem] font-semibold tracking-[-0.006em] text-fg-2 ${index === 0 ? '' : 'pt-5'}`}>
                    {days[index].label}
                  </div>
                ) : null}
                <FeedItem
                  item={item}
                  selected={item.id === selectedId}
                  tabbable={item.id === tabbableId}
                  href={itemHref(item)}
                  dateColumn={byDay ? 'time' : 'date'}
                  dayLabel={byDay ? days[index].label : undefined}
                  position={index + 1}
                  setSize={hasNextPage ? -1 : items.length}
                  showSource={!scope.startsWith('source:')}
                  snippet={search ? item.snippet : undefined}
                  snippetFrom={search ? item.snippet_from : undefined}
                  storyLine={ranked?.storyLine(item)}
                  {...shared}
                />
              </Fragment>
            ))}
            {batchesAtEnd.map((b) => <LateBatchLine key={b.key} batch={b} onOpen={openBatch} />)}
          </div>
        )}
        <div ref={sentinel} aria-hidden="true" className="h-px" />
        <div className="flex flex-col items-center gap-2 py-6">
          {isFetchNextPageError ? (
            <Notice
              tone="error"
              title="Could not load more posts"
              message={errorMessage(feed.error)}
              action={{ label: 'Retry', onClick: () => void fetchNextPage() }}
              className="w-full"
            />
          ) : hasNextPage ? (
            <button
              type="button"
              onClick={() => void fetchNextPage()}
              disabled={isFetchingNextPage}
              className={`inline-flex min-h-[44px] items-center justify-center rounded-md border border-line-strong bg-transparent px-5 text-sm font-medium text-fg hover:bg-raised disabled:opacity-60 ${PRESS_FEEDBACK} ${FOCUS_RING}`}
            >
              {isFetchingNextPage ? 'Loading…' : 'Load more'}
            </button>
          ) : (
            <p className="text-[0.8125rem] text-fg-3">You’ve reached the end.</p>
          )}
        </div>
      </>
    );
  }

  return (
    <>
      {/* rows seen half on screen for a second are counted (Your reading): News's, the feeds'; not search results */}
      <SeenSurfaceContext.Provider value={search ? null : ranked ? 'news' : 'feed'}>{body}</SeenSurfaceContext.Provider>
      <Suspense fallback={null}>
        {helpUsed ? <ShortcutHelp open={help} onOpenChange={setHelp} /> : null}
        {confirmUsed ? (
          <ConfirmDialog
            open={Boolean(confirm)}
            title={confirm ? `Mark ${plural(confirm.count, 'post')} as read?` : ''}
            description={confirm ? (
              <>
                Everything unread from the newest post down to <span className="font-medium text-fg [overflow-wrap:anywhere]">“{confirm.through.title}”</span>. You can undo this for 5 seconds.
              </>
            ) : null}
            confirmLabel="Mark read"
            onConfirm={() => void confirmMarkThrough()}
            onCancel={() => setConfirm(null)}
          />
        ) : null}
      </Suspense>
    </>
  );
}

/** Memoised: a counts refetch re-renders the reader page, not the whole list. */
export const PostList = memo(PostListBody);
export default memo(FeedList);
