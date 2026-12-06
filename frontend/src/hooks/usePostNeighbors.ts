import { useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query';

import type { Api, FeedPage, NewsPage } from '../services/api';
import { FEED_PAGE_SIZE, feedKey, newsKey, type FeedData } from './useFeed';
import {
  neighborsAt, newsNeighborsAt, newsViewOf, type ContextEntry, type FeedContext, type FeedFilter, type SortedEntry,
} from '../lib/feedContext';
import { newsRowOrder } from '../lib/news';

export interface PostNeighbors {
  prev: ContextEntry | null;
  next: ContextEntry | null;
  /** The context's feed page, or the next page that holds `next`, is still loading. */
  loading: boolean;
}

const NONE: PostNeighbors = { prev: null, next: null, loading: false };

/** The reader's cached stream for the context, when it holds the current post. */
function cachedEntries(data: FeedData | undefined, postId: string): { entries: SortedEntry[]; nextCursor: string | null } | null {
  if (!data?.pages.length) return null;
  const entries: SortedEntry[] = [];
  data.pages.forEach((page, index) => {
    if ('groups' in page) return;
    const pageCursor = (data.pageParams[index] as string | null | undefined) ?? null;
    for (const item of page.items) entries.push({ id: item.id, sortAt: item.sort_at, pageCursor });
  });
  if (!entries.some((entry) => entry.id === postId)) return null;
  return { entries, nextCursor: data.pages[data.pages.length - 1]?.next_cursor ?? null };
}

function pageEntries(page: FeedPage | undefined, pageCursor: string | null): SortedEntry[] {
  return (page?.items ?? []).map((item) => ({ id: item.id, sortAt: item.sort_at, pageCursor }));
}

/**
 * Prev/next on the post page, in the order of the feed it was opened from (`?ctx=`): the reader's cached feed
 * when it holds the post, else (a reload) the context's page is fetched; at the end, the next page.
 */
export function usePostNeighbors(
  api: Api,
  context: FeedContext | null,
  current: { id: string; sortAt: string | null } | null,
): PostNeighbors {
  const news = useNewsNeighbors(api, context, current?.id ?? null);
  const feed = useFeedNeighbors(api, context?.filter === 'news' ? null : (context as FeedContext & { filter: FeedFilter } | null), current);
  return context?.filter === 'news' ? news : feed;
}

/** News's loaded rows, in the order the list shows them, when they hold the post. */
function newsRows(data: InfiniteData<NewsPage> | undefined, postId: string, sectioned: boolean): { ids: string[]; nextCursor: string | null } | null {
  if (!data?.pages.length) return null;
  const items = data.pages.flatMap((page) => page.items);
  if (!items.some((item) => item.id === postId)) return null;
  const ids = newsRowOrder(items, data.pages[0]?.sections, sectioned).map((item) => item.id);
  return { ids, nextCursor: data.pages[data.pages.length - 1]?.next_cursor ?? null };
}

/**
 * Opened from News (0308): the rows of the News list it came from, in its order. The list's cached rows when they
 * hold the post; else (a reload) that list's first page is asked; after the last loaded row, its next page.
 */
function useNewsNeighbors(api: Api, ctx: FeedContext | null, postId: string | null): PostNeighbors {
  const queryClient = useQueryClient();
  const view = newsViewOf(ctx);
  const key = view && ctx ? newsKey(ctx.scope, view.mark, view.order, view.unread) : null;
  const sectioned = Boolean(view?.sectioned);
  const cached = key && postId ? newsRows(queryClient.getQueryData<InfiniteData<NewsPage>>(key), postId, sectioned) : null;
  const ask = (cursor: string | null) => ({ signal }: { signal: AbortSignal }) =>
    api.getNews({ scope: ctx!.scope, cursor, signal, mark: view!.mark, order: view!.order, unread: view!.unread });

  const page = useQuery({
    queryKey: ['post-context', ...(key ?? []), null],
    queryFn: ask(null),
    enabled: Boolean(key && postId) && !cached,
    staleTime: 5 * 60_000,
  });
  const fetched = page.data && postId ? newsRows({ pages: [page.data], pageParams: [null] }, postId, sectioned) : null;
  const source = cached ?? fetched;
  const around = source && postId ? newsNeighborsAt(source.ids, postId, ctx?.cursor ?? null, source.nextCursor) : null;
  const loadNext = around?.loadNext ?? null;

  const nextPage = useQuery({
    queryKey: ['post-context', ...(key ?? []), loadNext],
    queryFn: ask(loadNext),
    enabled: Boolean(key && loadNext),
    staleTime: 5 * 60_000,
  });

  if (!key || !postId) return NONE;
  if (!around) return { ...NONE, loading: !cached && page.isPending };
  const first = nextPage.data ? newsRowOrder(nextPage.data.items, null, false).find((item) => item.id !== postId) : undefined;
  const next = around.next ?? (first ? { id: first.id, pageCursor: ctx?.cursor ?? null } : null);
  return { prev: around.prev, next, loading: !next && Boolean(loadNext) && nextPage.isPending };
}

/** Opened from a feed: its order, by the feed's keyset. */
function useFeedNeighbors(
  api: Api,
  ctx: (FeedContext & { filter: FeedFilter }) | null,
  current: { id: string; sortAt: string | null } | null,
): PostNeighbors {
  const queryClient = useQueryClient();
  const cached = ctx && current
    ? cachedEntries(queryClient.getQueryData<FeedData>(feedKey(ctx.scope, ctx.filter, 'stream')), current.id)
    : null;
  const usable = Boolean(ctx && current?.sortAt);

  const page = useQuery({
    queryKey: ['post-context', ctx?.scope, ctx?.filter, ctx?.cursor ?? null],
    queryFn: ({ signal }) => api.getFeed({ scope: ctx!.scope, filter: ctx!.filter, cursor: ctx!.cursor, limit: FEED_PAGE_SIZE, signal }),
    enabled: usable && !cached,
    staleTime: 5 * 60_000,
  });

  const source = cached ?? (page.data ? { entries: pageEntries(page.data, ctx?.cursor ?? null), nextCursor: page.data.next_cursor } : null);
  const around = source && current?.sortAt ? neighborsAt(source.entries, { id: current.id, sortAt: current.sortAt }, source.nextCursor) : null;
  const loadNext = around?.loadNext ?? null;

  const nextPage = useQuery({
    queryKey: ['post-context', ctx?.scope, ctx?.filter, loadNext],
    queryFn: ({ signal }) => api.getFeed({ scope: ctx!.scope, filter: ctx!.filter, cursor: loadNext, limit: FEED_PAGE_SIZE, signal }),
    enabled: usable && Boolean(loadNext),
    staleTime: 5 * 60_000,
  });

  if (!usable) return NONE;
  if (!around) return { ...NONE, loading: page.isPending };
  const first = nextPage.data?.items.find((item) => item.id !== current?.id);
  const next = around.next ?? (first && loadNext ? { id: first.id, pageCursor: loadNext } : null);
  return { prev: around.prev, next, loading: !next && Boolean(loadNext) && nextPage.isPending };
}
