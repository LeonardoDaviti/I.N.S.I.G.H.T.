import { useMemo } from 'react';
import { useInfiniteQuery, useQuery, type InfiniteData } from '@tanstack/react-query';

import { useApi } from '../services/ApiContext';
import { useRunningFetchJob } from './useOperations';
import type { FeedFilter, FeedGroup, FeedGroupsPage, FeedItem, FeedPage, FeedView, NewsMark, NewsOrder, UnreadCounts } from '../services/api';
import type { ContextEntry } from '../lib/feedContext';

export const FEED_PAGE_SIZE = 30;
export const UNREAD_COUNTS_KEY = ['unread-counts'] as const;
/** The root of every cached feed (`feedKey` extends it); patches and invalidations use it. */
export const FEED_ROOT_KEY = ['feed'] as const;

export type AnyFeedPage = FeedPage | FeedGroupsPage;
export type FeedData = InfiniteData<AnyFeedPage, string | null>;

/** Dev-only `?data=` fixtures replace the API at the data boundary (break-ui). */
export interface FeedFixture {
  name: string;
  /** Pages in order; page `n` is served for cursor `fixture:<n>`. */
  stream: FeedPage[];
  groups: FeedGroupsPage[];
  counts: UnreadCounts;
}

/** `allSources`: a topic track's every post of its sources, not only its items: a list of its own. */
export function feedKey(scope: string, filter: FeedFilter, view: FeedView, fixtureName?: string, allSources = false) {
  const key = fixtureName ? [...FEED_ROOT_KEY, scope, filter, view, 'fixture', fixtureName] : [...FEED_ROOT_KEY, scope, filter, view];
  return allSources ? [...key, 'all-sources'] : key;
}

/** A News list (NewsList), under the feed's root key: read, Later and Keep patch News like any cached feed. The
 *  post page finds the rows here to walk them with j/k (0308). */
export function newsKey(scope: string, mark: NewsMark, order: NewsOrder | undefined, unread: boolean) {
  return [...FEED_ROOT_KEY, 'news', scope, mark, order ?? 'default', unread ? 'unread' : 'all'];
}

function fixturePage(fixture: FeedFixture, view: FeedView, cursor: string | null): AnyFeedPage {
  const pages = view === 'by_source' ? fixture.groups : fixture.stream;
  const index = cursor ? Number(cursor.replace('fixture:', '')) : 0;
  const page = pages[index] ?? pages[pages.length - 1];
  return { ...page, next_cursor: index + 1 < pages.length ? `fixture:${index + 1}` : null } as AnyFeedPage;
}

/**
 * The reader feed: `useInfiniteQuery(['feed', scope, filter, view])` with `staleTime: Infinity` and no refetch on
 * focus, so nothing reorders the list while it is read. New posts surface through the unread counts instead.
 */
export function useFeed({ scope, filter, view, fixture, allSources = false }: {
  scope: string; filter: FeedFilter; view: FeedView; fixture?: FeedFixture | null; allSources?: boolean;
}) {
  const api = useApi();
  const query = useInfiniteQuery({
    queryKey: feedKey(scope, filter, view, fixture?.name, allSources),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }): Promise<AnyFeedPage> => {
      if (fixture) return Promise.resolve(fixturePage(fixture, view, pageParam));
      const params = { scope, filter, cursor: pageParam, limit: view === 'by_source' ? 20 : FEED_PAGE_SIZE, signal, ...(allSources ? { allSources } : {}) };
      return view === 'by_source' ? api.getFeedGroups(params) : api.getFeed(params);
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    // History changes with every post you open: coming back reloads it, but it never refetches under you.
    staleTime: filter === 'history' ? 0 : Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  const derived = useMemo(() => {
    const items: FeedItem[] = [];
    const groups: FeedGroup[] = [];
    const entries: ContextEntry[] = [];
    const data = query.data;
    data?.pages.forEach((page, index) => {
      const pageCursor = (data.pageParams[index] as string | null | undefined) ?? null;
      if ('groups' in page) {
        for (const group of page.groups) {
          groups.push(group);
          for (const item of group.items) {
            items.push(item);
            entries.push({ id: item.id, pageCursor });
          }
        }
      } else {
        for (const item of page.items) {
          items.push(item);
          entries.push({ id: item.id, pageCursor });
        }
      }
    });
    const lastPage = data?.pages[data.pages.length - 1];
    return { items, groups, entries, nextCursor: lastPage?.next_cursor ?? null };
  }, [query.data]);

  return { ...query, ...derived };
}

/** Unread counts for the rail badges and the new-posts pill: every 10 s while a fetch job runs, else 60 (never
 *  in a hidden tab), so posts saved during a run show as the pill while the list stays put. */
export function useUnreadCounts(fixture?: FeedFixture | null) {
  const api = useApi();
  const fetching = useRunningFetchJob() !== null;
  return useQuery({
    queryKey: fixture ? [...UNREAD_COUNTS_KEY, 'fixture', fixture.name] : [...UNREAD_COUNTS_KEY],
    queryFn: fixture ? async () => fixture.counts : () => api.getUnreadCounts(),
    staleTime: 30_000,
    refetchInterval: fixture ? false : fetching ? 10_000 : 60_000,
  });
}

/** The unread count of one scope: total, a folder's or a source's. */
export function scopeUnreadCount(counts: UnreadCounts | undefined, scope: string): number | null {
  if (!counts) return null;
  if (scope === 'all') return counts.total;
  const [kind, id] = scope.split(':');
  const table = kind === 'folder' ? counts.by_folder : counts.by_source;
  return table?.[id] ?? 0;
}
