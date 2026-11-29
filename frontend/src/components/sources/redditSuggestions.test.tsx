import { describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import RedditSuggestions from './RedditSuggestions';
import { makeFakeApi } from '../../test/fakeApi';
import { renderWithProviders } from '../../test/render';
import { ApiError } from '../../lib/apiError';
import type { RedditSuggestionRow } from '../../services/api';

const joined: RedditSuggestionRow = {
  key: 'reddit:r/fourthsub', subreddit: 'r/fourthsub', address: 'https://www.reddit.com/r/fourthsub/',
  why: 'You joined it on Reddit', reasons: ['joined'], posts: [],
};
const feed: RedditSuggestionRow = {
  key: 'reddit:r/othersub', subreddit: 'r/othersub', address: 'https://www.reddit.com/r/othersub/',
  why: '3 of its posts in your Reddit feed reached News or a track in 14 days', reasons: ['feed'],
  posts: [{ id: 'p1', title: 'A new example runtime ships', where: 'news' }],
};

function setup(api: Record<string, unknown>) {
  const onFollow = vi.fn();
  renderWithProviders(<RedditSuggestions onFollow={onFollow} />, { api: makeFakeApi(api) });
  return onFollow;
}

describe('Discover → Subreddits from your Reddit (issue 0293)', () => {
  it('says why, follows through Add source and hides for good', async () => {
    const hideSuggestedSource = vi.fn().mockResolvedValue({ success: true });
    const onFollow = setup({
      getRedditSuggestions: vi.fn().mockResolvedValue({ rows: [feed, joined], total: 2, feed_posts_bar: 3, feed_days: 14 }),
      hideSuggestedSource,
    });
    expect(await screen.findByText('r/othersub')).toBeInTheDocument();
    expect(screen.getByText(feed.why)).toBeInTheDocument();
    expect(screen.getByText('You joined it on Reddit')).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole('button', { name: 'Follow…' })[0]);
    expect(onFollow).toHaveBeenCalledWith('https://www.reddit.com/r/othersub/');
    await userEvent.click(screen.getAllByRole('button', { name: 'Not interested' })[1]);
    expect(hideSuggestedSource).toHaveBeenCalledWith('reddit:r/fourthsub');
    await waitFor(() => expect(screen.queryByText('r/fourthsub')).not.toBeInTheDocument());
  });

  it('is nothing without the browser service or with nothing to suggest', async () => {
    const getRedditSuggestions = vi.fn().mockRejectedValue(new ApiError(404, 'Not Found'));
    setup({ getRedditSuggestions });
    await waitFor(() => expect(getRedditSuggestions).toHaveBeenCalled());
    expect(screen.queryByRole('region', { name: 'Subreddits from your Reddit' })).not.toBeInTheDocument();
  });
});
