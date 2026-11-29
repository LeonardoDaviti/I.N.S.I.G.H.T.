import { useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { useApi } from '../../services/ApiContext';
import type { RedditSuggestionRow, RedditSuggestionsResponse } from '../../services/api';
import { Button, ExternalLink } from '../ui';
import { errorMessage } from '../../lib/apiError';

export const REDDIT_SUGGESTIONS_KEY = ['reddit-suggestions'] as const;

/**
 * Discover → "Subreddits from your Reddit" (0293): communities you joined on Reddit that no source follows, and ones
 * whose posts in your Reddit feed keep reaching News or a track. Follow… opens Add source; Not interested hides the
 * row for good. Nothing when there is nothing, or when the browser service is off.
 */
export default function RedditSuggestions({ onFollow }: { onFollow: (url: string) => void }) {
  const api = useApi();
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: [...REDDIT_SUGGESTIONS_KEY],
    queryFn: ({ signal }) => api.getRedditSuggestions(signal),
    staleTime: 60_000,
    retry: false,
  });
  const hide = (row: RedditSuggestionRow) => {
    queryClient.setQueryData<RedditSuggestionsResponse>([...REDDIT_SUGGESTIONS_KEY], (current) => (
      current ? { ...current, rows: current.rows.filter((r) => r.key !== row.key), total: Math.max(0, current.total - 1) } : current
    ));
    void api.hideSuggestedSource(row.key).then(
      () => toast(`${row.subreddit} won’t be suggested again`),
      (error: unknown) => {
        toast.error(`Could not hide ${row.subreddit}: ${errorMessage(error)}`);
        void queryClient.invalidateQueries({ queryKey: [...REDDIT_SUGGESTIONS_KEY] });
      },
    );
  };
  const rows = query.data?.rows ?? [];
  if (!rows.length) return null;
  return (
    <section aria-label="Subreddits from your Reddit" className="mb-2">
      <h2 className="pt-1 text-[0.75rem] font-medium text-fg-3">Subreddits from your Reddit</h2>
      <ul>
        {rows.map((row) => (
          <li key={row.key} className="flex flex-wrap items-start gap-x-4 gap-y-2 border-b border-line py-3 last:border-b-0">
            <div className="min-w-0 flex-1 basis-full sm:basis-0">
              <h3 className="text-[0.9375rem] font-semibold leading-6 text-fg">
                <ExternalLink href={row.address}>{row.subreddit}</ExternalLink>
              </h3>
              <p className="text-[0.8125rem] leading-5 text-fg-2">{row.why}</p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button size="sm" variant="secondary" onClick={() => onFollow(row.address)}>Follow…</Button>
              <Button size="sm" variant="ghost" onClick={() => hide(row)}>Not interested</Button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
