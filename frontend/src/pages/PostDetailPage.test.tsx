import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes, useLocation } from 'react-router-dom';
import { POST_ID, baseApi, renderPost as render, rssPost, youtubePost } from './PostDetailPage.testkit';

import PostDetailPage from './PostDetailPage';
import { postSourceName as displaySourceName } from '../lib/sourceLabel';
import MarkdownRenderer, { normalizeRendererContent } from '../components/ui/MarkdownRenderer';
import { makeFakeApi } from '../test/fakeApi';
import { makeTestQueryClient, renderWithProviders } from '../test/render';
import { postKey } from '../hooks/usePost';
import { resetStoredChoices } from '../hooks/useShortcutPreference';
import { feedItem, feedPage } from '../components/reader/fixtures';
import type { Api, Post } from '../services/api';

describe('PostDetailPage header', () => {
  it('shows the source host, date, title and the original link, and no platform (issue 0027)', async () => {
    render(baseApi(rssPost()));
    const heading = await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    const header = heading.closest('header')!;
    expect(within(header).getByText('simonwillison.net')).toBeInTheDocument();
    expect(within(header).queryByText('rss')).toBeNull();
    expect(header.querySelector('time')).toHaveAttribute('dateTime', '2026-09-27T23:54:15+00:00');
    // The original link is the band's, left of Aa.
    const original = within(navBand()).getByRole('link', { name: /open original/i });
    expect(original).toHaveAttribute('href', 'https://simonwillison.net/2026/Sep/27/2026-in-llms-so-far/');
    expect(original).toHaveAttribute('target', '_blank');
  });

  it('a page you saved that is its source’s post reads “<source> · saved by you” (issue 0122)', async () => {
    render(baseApi(rssPost({ source_id: 's9', source_display_name: 'Example Blog', metadata: { saved_by_owner: '2026-11-06T10:00:00+00:00' } })));
    const header = (await screen.findByRole('heading', { level: 1 })).closest('header')!;
    expect(within(header).getByRole('link', { name: 'Example Blog' })).toBeInTheDocument();
    expect(within(header).getByText('· saved by you')).toBeInTheDocument();
  });

  it('the source name reads the source; the post page has no settings link (owner, 2026-10-31)', async () => {
    render(baseApi(rssPost({ source_id: 'src-1' })));
    const heading = await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    const header = heading.closest('header')!;
    expect(within(header).getByRole('link', { name: 'simonwillison.net' })).toHaveAttribute('href', '/read/source/src-1');
    expect(within(header).queryByRole('link', { name: 'settings' })).toBeNull();
  });

  it('a watched page says, calmly, when it changed, what changed and its own status (issue 0039)', async () => {
    render(baseApi(rssPost({ metadata: {
      modified: '2025-10-21', status: 'finished', confidence: 'highly likely',
      page_update: { at: '2025-10-22T08:00:00Z', words: 9000, words_added: 1400, words_removed: 0, sections_added: 2, sections_removed: 0 },
    } })));
    const heading = await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    const header = heading.closest('header')!;
    expect(within(header).getByText(/^updated Oct 21 ’25/)).toHaveAttribute('dateTime', '2025-10-21T00:00:00.000Z');
    expect(header.querySelector('[data-page-state]')).toHaveTextContent(
      'Updated Oct 22 ’25: +2 sections, +1,400 words · finished · highly likely');
  });

  it('a post with no source id keeps its source name as plain text', async () => {
    render(baseApi(rssPost({ source_id: undefined })));
    const heading = await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    expect(within(heading.closest('header')!).queryByRole('link', { name: 'simonwillison.net' })).toBeNull();
  });

  it('a post with no body leads to its page, never to a dead end (issue 0069)', async () => {
    render(baseApi(rssPost({ url: 'https://huggingface.co/blog/allenai/litpivot', content: '', content_html: '' })));
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    const article = screen.getByRole('article', { name: 'Post content' });
    expect(within(article).getByRole('link', { name: 'Read on huggingface.co ↗' }))
      .toHaveAttribute('href', 'https://huggingface.co/blog/allenai/litpivot');
    expect(screen.queryByText(/No content available/)).toBeNull();
  });

  it('a link post with no words of its own opens the page it shares (issue 0072)', async () => {
    const thread = 'https://www.reddit.com/r/sub/comments/1/a_model_is_now_open_weight/';
    render(baseApi(rssPost({ url: thread, content: '', content_html: '', link: { url: 'https://models.test/news/open', title: null, post_id: null } })));
    const article = await screen.findByRole('article', { name: 'Post content' });
    expect(within(article).getByRole('link', { name: 'Read on models.test ↗' })).toHaveAttribute('href', 'https://models.test/news/open');
    render(baseApi(rssPost({ url: thread, content: '', content_html: '', link: { url: 'https://models.test/news/open', title: 'Open weights, today', post_id: 'p-9' } })));
    expect(await screen.findByRole('link', { name: 'Read “Open weights, today” on models.test' })).toHaveAttribute('href', '/posts/p-9');
  });

  it("a link post's picture opens the picture, its video plays on its page (issue 0072 D4)", async () => {
    const thread = 'https://www.reddit.com/r/sub/comments/2/the_board_is_set/';
    render(baseApi(rssPost({ url: thread, content: '', content_html: '', link: { url: 'https://i.pics.test/a.png', title: null, post_id: null, kind: 'picture' } })));
    expect(await screen.findByRole('link', { name: 'Open the picture ↗' })).toHaveAttribute('href', 'https://i.pics.test/a.png');
    render(baseApi(rssPost({ url: thread, content: '', content_html: '', link: { url: thread, title: null, post_id: null, kind: 'video' } })));
    expect(await screen.findByRole('link', { name: 'Watch on reddit.com ↗' })).toHaveAttribute('href', thread);
  });

  it('a post whose HTML field is blank reads its plain text', async () => {
    render(baseApi(rssPost({ content: 'A short summary of the post.', content_html: ' ' })));
    const article = await screen.findByRole('article', { name: 'Post content' });
    expect(within(article).getByText('A short summary of the post.')).toBeInTheDocument();
    expect(within(article).queryByText(/^Read on/)).toBeNull();
  });

  it('shows the API title as given and names the tab after it (issue 0009)', async () => {
    const content = 'Our new model is out today and it is better at everything. And more besides.';
    render(baseApi(rssPost({ title: 'Our new model is out today and it is better at everything.', content, content_html: undefined })));
    await screen.findByRole('heading', { level: 1, name: 'Our new model is out today and it is better at everything.' });
    expect(document.title).toBe('Our new model is out today and it is better at everything. · INSIGHT');
    expect(within(screen.getByRole('article', { name: 'Post content' })).getByText(content)).toBeInTheDocument();
  });

  it('does not repeat a body that is exactly the title', async () => {
    render(baseApi(rssPost({ title: 'Shipping today.', content: 'Shipping today.', content_html: undefined })));
    await screen.findByRole('heading', { level: 1, name: 'Shipping today.' });
    expect(screen.getByRole('article', { name: 'Post content' })).toHaveTextContent(/^$/);
  });

  it('shows a plain body\'s literal tags as text, keeping its links and line breaks', async () => {
    // Stored plain text is decoded already: "<details>" here is what the author wrote.
    const content = 'Wrap spoilers in <details> and <b>.\nMore at https://example.com/a?x=1&y=2';
    render(baseApi(rssPost({ title: 'Spoilers', content, content_html: undefined })));
    const article = await screen.findByRole('article', { name: 'Post content' });
    expect(article.querySelector('details, b')).toBeNull();
    expect(article.querySelector('p')?.textContent).toBe(content);
    expect(within(article).getByRole('link', { name: 'https://example.com/a?x=1&y=2' }))
      .toHaveAttribute('href', 'https://example.com/a?x=1&y=2');
  });

  it('lets the title fill the reading column: pretty wrapping, not balanced into two short lines', async () => {
    render(baseApi(rssPost()));
    const heading = await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    expect(heading.className).toContain('text-pretty');
    expect(heading.className).not.toContain('text-balance');
  });

  it('renders indented feed HTML as paragraphs, not as a code block', async () => {
    render(baseApi(rssPost()));
    const article = await screen.findByRole('article', { name: 'Post content' });
    expect(article.querySelector('pre')).toBeNull();
    expect(within(article).getByText('On Friday I gave the closing keynote.').tagName).toBe('P');
  });

  it("a quote card's byline opens the quoted post on x.com, inside INSIGHT when it is stored (issue 0126)", async () => {
    const quoted = 'https://x.com/someone/status/2115097309847630047';
    const card = `<p>Worth reading</p><hr/><blockquote><a href="${quoted}"><b>Some One (@someone)</b> · open post ↗</a><p>The release is out today.</p></blockquote>`;
    render(baseApi(rssPost({ content_html: card })));
    const article = await screen.findByRole('article', { name: 'Post content' });
    expect(within(article).getByRole('link', { name: 'Some One (@someone) · open post ↗' })).toHaveAttribute('href', quoted);
    renderWithProviders(<MarkdownRenderer content={card} internalLinks={{ [quoted]: 'stored-id' }} />, { api: makeFakeApi({}) });
    const inside = screen.getAllByRole('link', { name: 'Some One (@someone) · open post ↗' }).find((a) => a.hasAttribute('data-internal-link'));
    expect(inside).toHaveAttribute('href', '/posts/stored-id');
  });

  it('copies the post text and says so', async () => {
    const user = userEvent.setup();
    render(baseApi(rssPost()));
    await user.click(await screen.findByRole('button', { name: 'Copy text' }));
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument();
    await expect(navigator.clipboard.readText()).resolves.toBe(
      'On Friday I gave the closing keynote. Agents shipped everywhere this year.',
    );
  });

  it('keeps the post (the star) and reflects it with aria-pressed', async () => {
    const user = userEvent.setup();
    const togglePostFavorite = vi.fn().mockResolvedValue({ success: true, favorited: true });
    render(baseApi(rssPost(), { togglePostFavorite }));
    const star = await screen.findByRole('button', { name: 'Keep' });
    expect(star).toHaveAttribute('aria-pressed', 'false');
    await user.click(star);
    expect(togglePostFavorite).toHaveBeenCalledWith(POST_ID, true);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'true'));
  });

  it('puts the post in Later with the clock or l, and takes it out again (issue 0022)', async () => {
    const user = userEvent.setup();
    const setPostsLater = vi.fn().mockResolvedValue({ success: true, updated: 1, ids: [POST_ID] });
    render(baseApi(rssPost(), { setPostsLater, getUnreadCounts: vi.fn().mockResolvedValue({ total: 0, by_source: {}, by_folder: {} }) }));
    const later = await screen.findByRole('button', { name: 'Read later' });
    expect(later).toHaveAttribute('aria-pressed', 'false');
    await user.click(later);
    expect(setPostsLater).toHaveBeenCalledWith([POST_ID], true);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Read later' })).toHaveAttribute('aria-pressed', 'true'));
    await user.keyboard('l');
    expect(setPostsLater).toHaveBeenLastCalledWith([POST_ID], false);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Read later' })).toHaveAttribute('aria-pressed', 'false'));
  });

});

describe('PostDetailPage reading view', () => {
  it('puts open original, read later, keep and copy as icon-only buttons in the sticky band, left of Aa, and no Inspect (v10.42)', async () => {
    render(baseApi(rssPost()));
    const heading = await screen.findByRole('heading', { level: 1 });
    const header = heading.closest('header')!;
    // One set of actions: in the band, not repeated in the title block.
    expect(within(header).queryByRole('group', { name: 'Post actions' })).toBeNull();
    expect(screen.getAllByRole('group', { name: 'Post actions' })).toHaveLength(1);
    const actions = within(navBand()).getByRole('group', { name: 'Post actions' });
    const controls = Array.from(actions.querySelectorAll('a, button'));
    expect(controls.map((control) => control.getAttribute('aria-label'))).toEqual(['Open original', 'Read later', 'Keep', 'Copy text']);
    for (const control of controls) {
      // Icon only: the name comes from aria-label, no visible words.
      expect(control.textContent).toBe('');
      expect(control.querySelector('svg')).not.toBeNull();
    }
    // Left of Aa: the actions come before the reading settings in the band.
    const aa = within(navBand()).getByRole('button', { name: 'Reading settings' });
    expect(actions.compareDocumentPosition(aa) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Inspect' })).toBeNull();
    expect(screen.queryByText('Open original')).toBeNull();
  });

  it('the band\'s keep and read later toggle the post, and s and l update the same buttons (v10.42)', async () => {
    const user = userEvent.setup();
    const togglePostFavorite = vi.fn()
      .mockResolvedValueOnce({ success: true, favorited: true })
      .mockResolvedValueOnce({ success: true, favorited: false });
    const setPostsLater = vi.fn().mockResolvedValue({ success: true, updated: 1, ids: [POST_ID] });
    render(baseApi(rssPost(), { togglePostFavorite, setPostsLater, getUnreadCounts: vi.fn().mockResolvedValue({ total: 0, by_source: {}, by_folder: {} }) }));
    await screen.findByRole('heading', { level: 1 });
    const band = navBand();
    await user.click(within(band).getByRole('button', { name: 'Keep' }));
    await waitFor(() => expect(within(band).getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'true'));
    await user.keyboard('s');
    expect(togglePostFavorite).toHaveBeenLastCalledWith(POST_ID, false);
    await waitFor(() => expect(within(band).getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'false'));
    await user.keyboard('l');
    expect(setPostsLater).toHaveBeenLastCalledWith([POST_ID], true);
    await waitFor(() => expect(within(band).getByRole('button', { name: 'Read later' })).toHaveAttribute('aria-pressed', 'true'));
    await user.click(within(band).getByRole('button', { name: 'Read later' }));
    expect(setPostsLater).toHaveBeenLastCalledWith([POST_ID], false);
    await waitFor(() => expect(within(band).getByRole('button', { name: 'Read later' })).toHaveAttribute('aria-pressed', 'false'));
  });

  it('links the discussion when the feed names one (Hacker News)', async () => {
    render(baseApi(rssPost({ metadata: { comments_url: 'https://news.ycombinator.com/item?id=1' } })));
    const link = await screen.findByRole('link', { name: 'Open discussion' });
    expect(link).toHaveAttribute('href', 'https://news.ycombinator.com/item?id=1');
    const actions = screen.getByRole('group', { name: 'Post actions' });
    const labels = Array.from(actions.querySelectorAll('a, button')).map((control) => control.getAttribute('aria-label'));
    expect(labels).toEqual(['Open original', 'Open discussion', 'Read later', 'Keep', 'Copy text']);
  });

  it('a Reddit post offers no Fetch comments (Reddit refuses it); comments stored with it still show', async () => {
    const { unmount } = render(baseApi(rssPost({ platform: 'reddit' })));
    await screen.findByRole('heading', { name: '2026 in LLMs (so far)' });
    expect(screen.queryByRole('button', { name: /comments/i })).toBeNull();
    expect(screen.queryByText('Discussion')).toBeNull();
    unmount();
    render(baseApi(rssPost({ platform: 'reddit', metadata: { reddit_discussion: { comments: [{ id: 'c1', author: 'ann', body: 'Nice post', score: 3 }] } } })));
    expect(await screen.findByText('Nice post')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /comments/i })).toBeNull();
  });

  it('shows a tooltip naming the action on hover', async () => {
    const user = userEvent.setup();
    render(baseApi(rssPost()));
    await user.hover(await screen.findByRole('button', { name: 'Copy text' }));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Copy text');
  });

  it('keeps with the s key as well as the button', async () => {
    const user = userEvent.setup();
    const togglePostFavorite = vi.fn().mockResolvedValue({ success: true, favorited: true });
    render(baseApi(rssPost(), { togglePostFavorite }));
    await screen.findByRole('heading', { level: 1 });
    await user.keyboard('s');
    expect(togglePostFavorite).toHaveBeenCalledWith(POST_ID, true);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'true'));
  });

  it('renders no summary, inspector, notes, chat, story or tags, even from an old response that still carries them', async () => {
    const api = baseApi(rssPost());
    const old = {
      success: true,
      post: { ...rssPost(), topics: [{ id: 't1', title: 'A briefing topic', date: '2026-09-27' }] },
      summary: { summary_markdown: 'Short version.', model: 'm', one_sentence_takeaway: 'Agents won the year.' },
      summary_references: [],
      highlights: [{ id: 'h1', highlight_text: 'closing keynote' }],
      reader_state: null,
    };
    vi.mocked(api.getPostDetail).mockResolvedValue(old);
    render(api);
    const article = await screen.findByRole('article', { name: 'Post content' });
    expect(screen.queryByText('Summary')).toBeNull();
    expect(screen.queryByText('not generated yet')).toBeNull();
    expect(screen.queryByText('Agents won the year.')).toBeNull();
    expect(screen.queryByText('Story')).toBeNull();
    expect(screen.queryByText('Tags and topics')).toBeNull();
    expect(screen.queryByRole('complementary', { name: 'Notes and chat' })).toBeNull();
    expect(screen.queryByRole('tab')).toBeNull();
    expect(article.querySelector('mark')).toBeNull();
    // Nothing beside the text: the page is one column.
    expect(article.closest('.grid')?.children).toHaveLength(1);
  });
});

describe('PostDetailPage images', () => {
  const IMAGES = [
    { url: 'https://static.example.com/hero.webp' },
    { url: 'https://static.example.com/inline.webp' },
    { url: 'https://static.example.com/second.png' },
  ];

  it('shows the first image under the title, the rest after the text, skipping the ones the body shows', async () => {
    const content_html = '<p>Look:</p><p><img src="https://static.example.com/inline.webp" alt="inline"></p>';
    render(baseApi(rssPost({ content_html, images: IMAGES } as Partial<Post>)));
    const heading = await screen.findByRole('heading', { level: 1 });
    const figures = Array.from(document.querySelectorAll('[data-post-image]'));
    // Every image loads through /api/media, naming its post and its original URL.
    const proxied = (img: Element) => new URL(img.getAttribute('src')!, 'http://insight.test');
    const sources = figures.map((figure) => proxied(figure.querySelector('img')!));
    expect(sources.every((src) => src.pathname === '/api/media')).toBe(true);
    expect(sources.map((src) => src.searchParams.get('url'))).toEqual([
      'https://static.example.com/hero.webp',
      'https://static.example.com/second.png',
    ]);
    const article = screen.getByRole('article', { name: 'Post content' });
    expect(proxied(article.querySelector('img')!).searchParams.get('url')).toBe('https://static.example.com/inline.webp');
    expect(heading.compareDocumentPosition(figures[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(figures[0].compareDocumentPosition(article) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(article.compareDocumentPosition(figures[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The body keeps its own image, once.
    expect(article.querySelectorAll('img')).toHaveLength(1);
    for (const figure of figures) {
      const img = figure.querySelector('img')!;
      // Reserved space before load (no layout shift), lazy, and no grey filter.
      expect((figure as HTMLElement).style.aspectRatio).toBe('16 / 10');
      expect(img).toHaveAttribute('width');
      expect(img).toHaveAttribute('height');
      expect(img).toHaveAttribute('loading', 'lazy');
      expect(img.className).not.toMatch(/grayscale/);
    }
  });

  it('a post whose text is its title still shows its images (an X post with 4 pictures, 0308)', async () => {
    const pics = ['https://pics.example.com/a.png', 'https://pics.example.com/b.png', 'https://pics.example.com/c.png'];
    const text = 'Did you forget to tell someone about the rebrand';
    const content_html = `<p>${text}</p>\n${pics.map((url) => `<img src="${url}" />`).join('\n')}`;
    render(baseApi(rssPost({ platform: 'x', title: text, content: text, content_html, images: pics.map((url) => ({ url })) } as Partial<Post>)));
    await screen.findByRole('heading', { level: 1, name: text });
    const shown = Array.from(document.querySelectorAll('[data-post-image] img'))
      .map((img) => new URL(img.getAttribute('src')!, 'http://insight.test').searchParams.get('url'));
    expect(shown).toEqual(pics);
    expect(screen.getAllByText(text)).toHaveLength(1);   // the text once, as the title
  });

  it('drops an image whose link is dead', async () => {
    render(baseApi(rssPost({ images: [IMAGES[0]] } as Partial<Post>)));
    await screen.findByRole('heading', { level: 1 });
    const img = document.querySelector('[data-post-image] img')!;
    fireEvent.error(img);
    await waitFor(() => expect(document.querySelector('[data-post-image]')).toBeNull());
  });

  it('a YouTube post shows the player from the video field and no image hero', async () => {
    const post = { ...youtubePost(), external_id: null, url: 'https://example.com/not-youtube', images: [IMAGES[0]], video: { provider: 'youtube', id: 'CIzgNnWNzII' } };
    render(baseApi(post as Post));
    const iframe = await screen.findByTitle(post.title!);
    expect(iframe).toHaveAttribute('src', 'https://www.youtube-nocookie.com/embed/CIzgNnWNzII');
    expect(screen.queryByRole('button', { name: /watch guide/i })).toBeNull();
    const figures = document.querySelectorAll('[data-post-image]');
    expect(figures).toHaveLength(1);
    const transcript = screen.getByRole('article', { name: 'Transcript' });
    expect(transcript.compareDocumentPosition(figures[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe('PostDetailPage YouTube watch mode', () => {
  it('embeds the video, lists transcript sections and saves the chosen progress', async () => {
    const user = userEvent.setup();
    const saveYouTubeWatchProgress = vi.fn().mockResolvedValue({
      success: true,
      progress: { progress_seconds: 0, progress_percent: 0 },
    });
    render(baseApi(youtubePost(), { saveYouTubeWatchProgress }));

    const iframe = await screen.findByTitle('Some OpenVPN Connections Broke on Linux Mint 22.3');
    expect(iframe).toHaveAttribute('src', 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ');
    // The channel title replaces the channel id in the header.
    expect(screen.getByText('Switched to Linux')).toBeInTheDocument();

    const transcript = screen.getByRole('article', { name: 'Transcript' });
    expect(within(transcript).getAllByRole('heading', { level: 3 })).toHaveLength(2);

    const setButtons = within(transcript).getAllByRole('button', { name: 'Set progress here' });
    await user.click(setButtons[1]);
    expect(screen.getByText(/\/ 10:00$/)).toHaveTextContent(/^\d+:\d\d \/ 10:00$/);
    expect(screen.queryByText('0:00 / 10:00')).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Save progress' }));
    expect(saveYouTubeWatchProgress).toHaveBeenCalledWith(
      'dQw4w9WgXcQ',
      expect.objectContaining({ progressSeconds: expect.any(Number), completed: false }),
    );
    const saved = saveYouTubeWatchProgress.mock.calls[0][1].progressSeconds;
    expect(saved).toBeGreaterThan(0);
  });
});

describe('displaySourceName', () => {
  it('prefers the YouTube channel title, else the feed host, else the label', () => {
    expect(displaySourceName({ source: 'UCx', platform: 'youtube', metadata: { channel_title: 'Switched to Linux' } })).toBe('Switched to Linux');
    expect(displaySourceName({ source: 'https://www.example.com/feed.xml', platform: 'rss' })).toBe('example.com');
    expect(displaySourceName({ source: 'x', source_display_name: 'Simon Willison', platform: 'rss' })).toBe('Simon Willison');
    expect(displaySourceName({ source: '', platform: 'rss' })).toBe('Unknown source');
  });
});

describe('MarkdownRenderer', () => {
  it('keeps inline code inline and fenced code in a scrollable pre', () => {
    const { container } = rtlRender(<MarkdownRenderer content={'Run `npm test` now.\n\n```\nconst a = 1;\n```'} />);
    const inline = within(container).getByText('npm test');
    expect(inline.tagName).toBe('CODE');
    expect(inline.closest('pre')).toBeNull();
    expect(inline.closest('p')).not.toBeNull();
    const pre = container.querySelector('pre')!;
    expect(pre.className).toContain('overflow-x-auto');
    expect(pre.textContent).toContain('const a = 1;');
  });

  it('wraps a <pre> of bare prose (GitHub commit bodies) instead of cutting it off', () => {
    const { container } = rtlRender(<MarkdownRenderer content={"<pre style='white-space:pre-wrap;width:81ex'>Update the skill (#1930)\n\n* bump every example</pre>"} />);
    const pre = container.querySelector('pre')!;
    expect(pre.className).toContain('whitespace-pre-wrap');
    expect(pre.className).not.toContain('overflow-x-auto');
    expect(pre.getAttribute('style')).toBeNull();
  });

  it('holds a frame for an unsized image until it loads', () => {
    const { container } = rtlRender(<MarkdownRenderer content={'<p>a</p><img src="/x.webp" alt="x"><img src="/y.webp" alt="y" width="400" height="300">'} />);
    const [unsized, sized] = Array.from(container.querySelectorAll('img'));
    expect(unsized.className).toContain('aspect-[16/10]');
    expect(sized.className).not.toContain('aspect-[16/10]');
    expect(sized.getAttribute('width')).toBe('400');
  });

  it('lets each paragraph take its own direction, so Arabic or Hebrew reads right to left', () => {
    const { container } = rtlRender(<MarkdownRenderer content={'<p>hello</p><p dir="rtl">مرحبا بالعالم</p>'} />);
    for (const paragraph of container.querySelectorAll('p')) {
      expect(paragraph).toHaveAttribute('dir', 'auto');
    }
  });

  it('renders #### Codex voice mode as an h4 subheading, not body text', () => {
    const { container } = rtlRender(<MarkdownRenderer content={'Intro.\n\n#### Codex voice mode\n\nBody.'} />);
    const h4 = within(container).getByRole('heading', { level: 4, name: 'Codex voice mode' });
    expect(h4.className).toContain('font-semibold');
    expect(h4.className).toContain('text-pretty');
    expect(h4).toHaveAttribute('dir', 'auto');
    expect(h4.className).not.toBe(container.querySelector('p')!.className);
  });

  it('gives every heading level a semibold, pretty-wrapped style on one scale (h6 muted, never coloured)', () => {
    const { container } = rtlRender(
      <MarkdownRenderer content={'# One\n\n## Two\n\n### Three\n\n#### Four\n\n##### Five\n\n###### Six\n\nBody.'} />,
    );
    const scale = Array.from(container.querySelectorAll('h1, h2, h3, h4, h5, h6')).map((h) => ({
      tag: h.tagName.toLowerCase(),
      dir: h.getAttribute('dir'),
      semibold: h.className.includes('font-semibold'),
      pretty: h.className.includes('text-pretty'),
      size: /text-\[([\d.]+em)\]/.exec(h.className)?.[1],
      tone: /\btext-(fg(?:-\d)?)\b/.exec(h.className)?.[1],
    }));
    expect(scale).toEqual([
      { tag: 'h1', dir: 'auto', semibold: true, pretty: true, size: '1.5em', tone: 'fg' },
      { tag: 'h2', dir: 'auto', semibold: true, pretty: true, size: '1.25em', tone: 'fg' },
      { tag: 'h3', dir: 'auto', semibold: true, pretty: true, size: '1.05em', tone: 'fg' },
      { tag: 'h4', dir: 'auto', semibold: true, pretty: true, size: '1em', tone: 'fg' },
      { tag: 'h5', dir: 'auto', semibold: true, pretty: true, size: '0.95em', tone: 'fg' },
      { tag: 'h6', dir: 'auto', semibold: true, pretty: true, size: '0.95em', tone: 'fg-2' },
    ]);
  });

  it('keeps a figure with its caption under it, and a table with its caption, scrolling inside the column (issue 0042)', () => {
    const { container } = rtlRender(
      <MarkdownRenderer
        content={'<figure><img src="/chart.png" alt="A chart"><figcaption><p>Fig. 1. Retention.</p></figcaption></figure>'
          + '<table><caption>As of 2011</caption><thead><tr><th>Metric</th><th>Anki</th></tr></thead>'
          + '<tbody><tr><td>Users</td><td colspan="2">112k</td></tr></tbody></table>'}
      />,
    );
    const figure = container.querySelector('figure')!;
    expect(figure.querySelector('img')).not.toBeNull();
    const caption = figure.querySelector('figcaption')!;
    expect(caption).toHaveTextContent('Fig. 1. Retention.');
    expect(caption.className).toContain('text-fg-2');
    expect(figure.lastElementChild).toBe(caption);
    const table = container.querySelector('table')!;
    expect(table.parentElement!.className).toContain('overflow-x-auto');
    expect(table.querySelector('caption')).toHaveTextContent('As of 2011');
    expect(table.querySelector('th')).toHaveTextContent('Metric');
    expect(table.querySelector('td[colspan="2"]')).toHaveTextContent('112k');
  });

  it('dedents indented HTML so markdown does not read it as code', () => {
    expect(normalizeRendererContent('\n    <p>Hello</p>\n    <p>World</p>')).toBe('\n<p>Hello</p>\n<p>World</p>');
    // Plain markdown with an indented code block is left alone.
    expect(normalizeRendererContent('Text\n\n    code')).toBe('Text\n\n    code');
  });

  // A source's newlines inside HTML are spaces; only plain text keeps its lines (0069).
  it('wraps an HTML paragraph normally, so X breaks and hard-wrapped feeds leave no holes', () => {
    const { container } = rtlRender(
      <MarkdownRenderer content={'<p>One paragraph.<br>\n<br>Another one.</p>\n<p>A line the feed\nwrapped mid-sentence.</p>'} />,
    );
    for (const p of container.querySelectorAll('p')) expect(p.className).not.toContain('whitespace-pre-wrap');
  });

  it('keeps the line breaks of a plain-text body, in either field', () => {
    for (const html of [false, true]) {
      const { container, unmount } = rtlRender(<MarkdownRenderer content={'I lied in the title.\nNobody asked for this.'} html={html} />);
      expect(container.querySelector('p')!.className).toContain('whitespace-pre-wrap');
      unmount();
    }
  });
});

// ---- the post page reads through usePost and follows the feed context ----

const NEXT_ID = '9c1d5c1e-2f4b-4f3a-9a49-6f2b1d7e0a11';
const PREV_ID = '1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d';
const CTX = 'all:unread:';

function detailFor(post: Post) {
  return { success: true, post, reader_state: null };
}

function contextApi(methods: Partial<Record<keyof Api, unknown>> = {}) {
  const posts: Record<string, Post> = {
    [PREV_ID]: rssPost({ id: PREV_ID, title: 'The newer post', source: 'newer-source', published_at: '2026-09-28T10:00:00+00:00' }),
    [POST_ID]: rssPost(),
    [NEXT_ID]: rssPost({ id: NEXT_ID, title: 'The older post', source: 'older-source', published_at: '2026-09-26T10:00:00+00:00' }),
  };
  return makeFakeApi({
    getPostDetail: vi.fn((id: string) => Promise.resolve(detailFor(posts[id]))),
    getFeed: vi.fn().mockResolvedValue(feedPage([
      feedItem({ id: PREV_ID, title: 'The newer post', sort_at: '2026-09-28T10:00:00+00:00' }),
      feedItem({ id: POST_ID, title: '2026 in LLMs (so far)', sort_at: '2026-09-27T23:54:15+00:00' }),
      feedItem({ id: NEXT_ID, title: 'The older post', sort_at: '2026-09-26T10:00:00+00:00' }),
    ])),
    recordPostOpen: vi.fn().mockResolvedValue({ success: true }),
    recordPostReadingSession: vi.fn().mockResolvedValue({ success: true }),
    setPostsRead: vi.fn().mockResolvedValue({ success: true }),
    getUnreadCounts: vi.fn().mockResolvedValue({ total: 0, by_source: {}, by_folder: {} }),
    ...methods,
  });
}

function FeedProbe() {
  const location = useLocation();
  return <p data-testid="feed">{location.pathname + location.search}</p>;
}

function renderAt(api: Api, route: string, queryClient?: ReturnType<typeof makeTestQueryClient>) {
  return renderWithProviders(
    <Routes>
      <Route path="/" element={<FeedProbe />} />
      <Route path="/posts/:postId" element={<PostDetailPage />} />
    </Routes>,
    { api, route, queryClient },
  );
}

describe('PostDetailPage loading', () => {
  it('opens a post the feed prefetched straight from the cache: no skeleton, no second request', () => {
    const api = contextApi();
    const queryClient = makeTestQueryClient();
    queryClient.setQueryData(postKey(POST_ID), detailFor(rssPost()));
    renderAt(api, `/posts/${POST_ID}`, queryClient);
    expect(screen.getByRole('heading', { level: 1, name: '2026 in LLMs (so far)' })).toBeInTheDocument();
    expect(screen.queryByText('Loading post')).toBeNull();
    expect(api.getPostDetail).not.toHaveBeenCalled();
  });
});

describe('PostDetailPage feed context and keys', () => {
  it('j and k follow the feed order from ?ctx=; each open is recorded with that post’s own metadata', async () => {
    const user = userEvent.setup();
    const api = contextApi();
    renderAt(api, `/posts/${POST_ID}?ctx=${encodeURIComponent(CTX)}`);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    const top = screen.getByRole('navigation', { name: 'Post navigation' });
    await waitFor(() => expect(within(top).getByRole('button', { name: 'Next' })).toBeEnabled());

    await user.keyboard('j');
    expect(await screen.findByRole('heading', { level: 1, name: 'The older post' })).toBeInTheDocument();
    await user.keyboard('k');
    expect(await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' })).toBeInTheDocument();

    await waitFor(() => expect(api.recordPostOpen).toHaveBeenCalledTimes(3));
    const opens = vi.mocked(api.recordPostOpen).mock.calls;
    expect(opens[1]).toEqual([NEXT_ID, expect.objectContaining({ title: 'The older post', source: 'older-source' })]);
    expect(opens[0]).toEqual([POST_ID, expect.objectContaining({ title: '2026 in LLMs (so far)' })]);
    // Moving on within a second is not a reading session (no fake 1-second sessions).
    expect(api.recordPostReadingSession).not.toHaveBeenCalled();
  });

  it('opened from News (a news ctx), j and k walk News rows in News order, not the feed; u goes back to News (0308)', async () => {
    const user = userEvent.setup();
    // News's order is not the feed's: the older post is the row above, the newer one the row below.
    const getNews = vi.fn().mockResolvedValue({ ...feedPage([
      feedItem({ id: NEXT_ID, title: 'The older post' }),
      feedItem({ id: POST_ID, title: '2026 in LLMs (so far)' }),
      feedItem({ id: PREV_ID, title: 'The newer post' }),
    ]), mark: 'x', order: 'ranked' });
    const api = contextApi({ getNews });
    renderAt(api, `/posts/${POST_ID}?ctx=${encodeURIComponent('all:news:main-ranked-all')}`);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await waitFor(() => expect(getNews).toHaveBeenCalledWith(expect.objectContaining({ scope: 'all', mark: 'main', order: 'ranked', unread: false })));
    const top = screen.getByRole('navigation', { name: 'Post navigation' });
    await waitFor(() => expect(within(top).getByRole('button', { name: 'Next' })).toBeEnabled());

    await user.keyboard('j');
    expect(await screen.findByRole('heading', { level: 1, name: 'The newer post' })).toBeInTheDocument();
    await user.keyboard('k');
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await waitFor(() => expect(within(top).getByRole('button', { name: 'Previous' })).toBeEnabled());
    await user.keyboard('k');
    expect(await screen.findByRole('heading', { level: 1, name: 'The older post' })).toBeInTheDocument();
    expect(api.getFeed).not.toHaveBeenCalled();
  });

  it('opened from News directly (a reload, no in-app history), u goes back to News (0308)', async () => {
    const user = userEvent.setup();
    const api = contextApi({ getNews: vi.fn().mockResolvedValue(feedPage([feedItem({ id: POST_ID })])) });
    renderAt(api, `/posts/${POST_ID}?ctx=${encodeURIComponent('all:news:main-default-unread')}`);
    await screen.findByRole('heading', { level: 1 });
    await user.keyboard('u');
    await waitFor(() => expect(screen.getByTestId('feed')).toHaveTextContent('/?view=news&news=unread'));
  });

  it('u goes back to the feed of the context; m toggles read; ? opens the shortcut help', async () => {
    const user = userEvent.setup();
    const api = contextApi();
    renderAt(api, `/posts/${POST_ID}?ctx=${encodeURIComponent('all:starred:')}`);
    await screen.findByRole('heading', { level: 1 });

    // Opening marks the post read (server side, mirrored here), so m marks it unread.
    await waitFor(() => expect(api.recordPostOpen).toHaveBeenCalled());
    await user.keyboard('m');
    await waitFor(() => expect(api.setPostsRead).toHaveBeenCalledWith([POST_ID], false));
    await user.keyboard('m');
    await waitFor(() => expect(api.setPostsRead).toHaveBeenLastCalledWith([POST_ID], true));

    await user.keyboard('?');
    const dialog = await screen.findByRole('dialog', { name: /keyboard shortcuts/i });
    expect(within(dialog).getByText('Next / previous post in the feed')).toBeInTheDocument();
    expect(within(dialog).queryByText(/fetch/i)).toBeNull();     // fetching lives in Sources
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    await user.keyboard('u');
    expect(await screen.findByTestId('feed')).toHaveTextContent('/?filter=starred');
  });

  it('without a context j does nothing and the way out is a visible "Back to feed"', async () => {
    const user = userEvent.setup();
    const api = contextApi();
    renderAt(api, `/posts/${POST_ID}`);
    await screen.findByRole('heading', { level: 1 });
    expect(screen.queryByRole('button', { name: 'Next' })).toBeNull();
    await user.keyboard('j');
    expect(api.getFeed).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { level: 1, name: '2026 in LLMs (so far)' })).toBeInTheDocument();
    await user.click(within(screen.getByRole('navigation', { name: 'Post navigation' })).getByRole('button', { name: 'Back to feed' }));
    expect(await screen.findByTestId('feed')).toHaveTextContent('/');
  });

  it('without a context the shortcut help lists no j / k for the post (issue 0027)', async () => {
    const user = userEvent.setup();
    renderAt(contextApi(), `/posts/${POST_ID}`);
    await screen.findByRole('heading', { level: 1 });
    await user.keyboard('?');
    const dialog = await screen.findByRole('dialog', { name: /keyboard shortcuts/i });
    expect(within(dialog).queryByText('Next / previous post in the feed')).toBeNull();
    expect(within(dialog).getByText('Next / previous item (loads more at the end)')).toBeInTheDocument();
  });

  it('repeats Back / Previous / Next after the post, and they move like the top row (issue 0010)', async () => {
    const user = userEvent.setup();
    const api = contextApi();
    renderAt(api, `/posts/${POST_ID}?ctx=${encodeURIComponent(CTX)}`);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    const end = screen.getByRole('navigation', { name: 'After the post' });
    await waitFor(() => expect(within(end).getByRole('button', { name: 'Next' })).toBeEnabled());

    await user.click(within(end).getByRole('button', { name: 'Next' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'The older post' })).toBeInTheDocument();
    const endAgain = screen.getByRole('navigation', { name: 'After the post' });
    await waitFor(() => expect(within(endAgain).getByRole('button', { name: 'Previous' })).toBeEnabled());
    await user.click(within(endAgain).getByRole('button', { name: 'Previous' }));
    expect(await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' })).toBeInTheDocument();
  });

  it('Esc leaves the post like u', async () => {
    const user = userEvent.setup();
    renderAt(contextApi(), `/posts/${POST_ID}?ctx=${encodeURIComponent(CTX)}`);
    await screen.findByRole('heading', { level: 1 });
    await user.keyboard('{Escape}');
    expect(await screen.findByTestId('feed')).toHaveTextContent('/');
  });
});

// ---- continuous reading (0014), with a stubbed IntersectionObserver ----

/** Observers are fired by hand: `see(element)` says the element entered its observer's root. */
class StubObserver {
  static all: StubObserver[] = [];
  readonly targets = new Set<Element>();
  constructor(readonly callback: IntersectionObserverCallback) { StubObserver.all.push(this); }
  observe(target: Element) { this.targets.add(target); }
  unobserve(target: Element) { this.targets.delete(target); }
  disconnect() { this.targets.clear(); }
  takeRecords() { return []; }
}

/** The sticky band under the top bar: Back, Previous / Next, the post's actions and Aa. */
function navBand(): HTMLElement {
  return document.querySelector<HTMLElement>('[data-nav-band]')!;
}

function see(target: Element | null) {
  if (!target) throw new Error('nothing to see');
  act(() => {
    for (const observer of [...StubObserver.all]) {
      if (!observer.targets.has(target)) continue;
      observer.callback([{ target, isIntersecting: true } as unknown as IntersectionObserverEntry], observer as unknown as IntersectionObserver);
    }
  });
}

const postEnd = (id: string) => document.querySelector(`[data-post-end="${id}"]`);
const slot = (id: string) => document.querySelector(`[data-post-slot="${id}"]`);
const streamEnd = () => document.querySelector('[data-stream-end]');

function LocationProbe() {
  const location = useLocation();
  return <p data-testid="at">{location.pathname}</p>;
}

/** The feed, then the post opened from it: Back from the post returns to the feed. */
function renderStream(api: Api, postId = POST_ID, ctx = CTX) {
  return renderWithProviders(
    <>
      <Routes>
        <Route path="/" element={<FeedProbe />} />
        <Route path="/posts/:postId" element={<PostDetailPage />} />
      </Routes>
      <LocationProbe />
    </>,
    { api, route: ['/', `/posts/${postId}?ctx=${encodeURIComponent(ctx)}`] },
  );
}

async function nextReady() {
  const top = screen.getByRole('navigation', { name: 'Post navigation' });
  await waitFor(() => expect(within(top).getByRole('button', { name: 'Next' })).toBeEnabled());
}

describe('PostDetailPage continuous reading (issue 0014)', () => {
  beforeEach(() => {
    StubObserver.all = [];
    vi.stubGlobal('IntersectionObserver', StubObserver);
    window.localStorage.clear();
    resetStoredChoices();
  });
  afterEach(() => vi.unstubAllGlobals());

  it('the next post of the feed follows below once the end of the stream is seen', async () => {
    renderStream(contextApi());
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    expect(screen.queryByRole('heading', { level: 1, name: 'The older post' })).toBeNull();

    see(streamEnd());
    expect(await screen.findByRole('heading', { level: 1, name: 'The older post' })).toBeInTheDocument();
    expect(screen.getAllByRole('article', { name: 'Post content' })).toHaveLength(2);
    expect(screen.queryByText('You’re all caught up')).toBeNull();
  });

  it('the address follows the post in view by replacing it, so Back still leaves for the list', async () => {
    const user = userEvent.setup();
    renderStream(contextApi());
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    see(streamEnd());
    await screen.findByRole('heading', { level: 1, name: 'The older post' });

    see(slot(NEXT_ID));
    expect(screen.getByTestId('at')).toHaveTextContent(`/posts/${NEXT_ID}`);
    expect(screen.getAllByRole('article', { name: 'Post content' })).toHaveLength(2);

    await user.keyboard('u');
    expect(await screen.findByTestId('feed')).toHaveTextContent('/');
  });

  it('marks a post read only once its end has passed, not when it appears', async () => {
    const api = contextApi();
    renderStream(api);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    expect(api.recordPostOpen).not.toHaveBeenCalled();

    see(postEnd(POST_ID));
    await waitFor(() => expect(api.recordPostOpen).toHaveBeenCalledTimes(1));
    expect(api.recordPostOpen).toHaveBeenCalledWith(POST_ID, expect.anything());

    see(streamEnd());
    await screen.findByRole('heading', { level: 1, name: 'The older post' });
    expect(api.recordPostOpen).toHaveBeenCalledTimes(1);
    see(postEnd(NEXT_ID));
    await waitFor(() => expect(api.recordPostOpen).toHaveBeenLastCalledWith(NEXT_ID, expect.anything()));
  });

  it('the next post starts after a plain rule: its header already names its source and title (issue 0027)', async () => {
    renderStream(contextApi());
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    see(streamEnd());
    await screen.findByRole('heading', { level: 1, name: 'The older post' });
    expect(screen.getAllByText('The older post')).toHaveLength(1);
  });

  it('no byline says settings; the posts that follow read source / date (issue 0033)', async () => {
    const withSource: Record<string, Post> = {
      [POST_ID]: rssPost({ source_id: 'src-1' }),
      [NEXT_ID]: rssPost({ id: NEXT_ID, source_id: 'src-1', title: 'The older post', published_at: '2026-09-26T10:00:00+00:00' }),
    };
    renderStream(contextApi({ getPostDetail: vi.fn((id: string) => Promise.resolve(detailFor(withSource[id]))) }));
    const first = (await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' })).closest('header')!;
    await nextReady();
    see(streamEnd());
    const next = (await screen.findByRole('heading', { level: 1, name: 'The older post' })).closest('header')!;

    expect(within(first).queryByRole('link', { name: 'settings' })).toBeNull();
    expect(within(next).queryByRole('link', { name: 'settings' })).toBeNull();
    expect(within(next).getByRole('link', { name: 'simonwillison.net' })).toHaveAttribute('href', '/read/source/src-1');
    expect(next.querySelector('time')).toHaveAttribute('dateTime', '2026-09-26T10:00:00+00:00');
    // One set of actions, the current post's, in the band; no header repeats them.
    expect(within(next).queryByRole('group', { name: 'Post actions' })).toBeNull();
    expect(screen.getAllByRole('group', { name: 'Post actions' })).toHaveLength(1);
  });

  it('the band\'s actions act on the current post of the stream (v10.42)', async () => {
    const user = userEvent.setup();
    const posts: Record<string, Post> = {
      [POST_ID]: rssPost(),
      [NEXT_ID]: rssPost({ id: NEXT_ID, title: 'The older post', url: 'https://example.com/older', published_at: '2026-09-26T10:00:00+00:00' }),
    };
    const togglePostFavorite = vi.fn().mockResolvedValue({ success: true, favorited: true });
    renderStream(contextApi({ getPostDetail: vi.fn((id: string) => Promise.resolve(detailFor(posts[id]))), togglePostFavorite }));
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    see(streamEnd());
    await screen.findByRole('heading', { level: 1, name: 'The older post' });
    const band = navBand();
    expect(within(band).getByRole('link', { name: 'Open original' })).toHaveAttribute('href', posts[POST_ID].url);

    await user.keyboard('j');
    await waitFor(() => expect(within(band).getByRole('link', { name: 'Open original' })).toHaveAttribute('href', 'https://example.com/older'));
    await user.click(within(band).getByRole('button', { name: 'Keep' }));
    expect(togglePostFavorite).toHaveBeenCalledWith(NEXT_ID, true);
    await waitFor(() => expect(within(band).getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'true'));
    // Back on the first post, its own state shows: not kept.
    await user.keyboard('k');
    await waitFor(() => expect(within(band).getByRole('link', { name: 'Open original' })).toHaveAttribute('href', posts[POST_ID].url));
    expect(within(band).getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('j and k move between the posts in the stream', async () => {
    const user = userEvent.setup();
    renderStream(contextApi());
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    see(streamEnd());
    await screen.findByRole('heading', { level: 1, name: 'The older post' });

    await user.keyboard('j');
    expect(screen.getByTestId('at')).toHaveTextContent(`/posts/${NEXT_ID}`);
    await user.keyboard('k');
    expect(screen.getByTestId('at')).toHaveTextContent(`/posts/${POST_ID}`);
    expect(screen.getAllByRole('article', { name: 'Post content' })).toHaveLength(2);
  });

  it('ends with "You’re all caught up" and Back / Previous / Next after the last post', async () => {
    renderStream(contextApi(), NEXT_ID);
    await screen.findByRole('heading', { level: 1, name: 'The older post' });
    expect(await screen.findByText('You’re all caught up')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'After the post' })).toBeInTheDocument();
  });

  it.each(['all:starred:', 'all:all:'])('under %s the stream ends with "You’ve reached the end", as the list does (issue 0027)', async (ctx) => {
    renderStream(contextApi(), NEXT_ID, ctx);
    await screen.findByRole('heading', { level: 1, name: 'The older post' });
    expect(await screen.findByText('You’ve reached the end')).toBeInTheDocument();
    expect(screen.queryByText('You’re all caught up')).toBeNull();
  });

  /** POST_ID is in Later; the Later write is recorded. */
  function laterApi() {
    const inLater = { success: true, post: rssPost(), reader_state: { post_id: POST_ID, is_favorited: false, later_at: '2026-10-20T09:00:00+00:00' } };
    const api = contextApi({ setPostsLater: vi.fn().mockResolvedValue({ success: true, updated: 1, ids: [POST_ID] }) });
    const detail = vi.mocked(api.getPostDetail);
    const others = detail.getMockImplementation()!;
    detail.mockImplementation((id: string) => (id === POST_ID ? Promise.resolve(inLater) : others(id)));
    return api;
  }

  it.each(['continuous', 'single'])('%s: opening a post in Later keeps it there; reaching its end takes it out (issue 0022)', async (flow) => {
    window.localStorage.setItem('insight.reader.flow', flow);
    const api = laterApi();
    renderStream(api);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    expect(screen.getByRole('button', { name: 'Read later' })).toHaveAttribute('aria-pressed', 'true');
    if (flow === 'single') await waitFor(() => expect(api.recordPostOpen).toHaveBeenCalledWith(POST_ID, expect.anything()));
    expect(api.setPostsLater).not.toHaveBeenCalled();
    expect(api.setPostsRead).not.toHaveBeenCalled();

    see(postEnd(POST_ID));
    await waitFor(() => expect(api.setPostsLater).toHaveBeenCalledWith([POST_ID], false));
    expect(api.recordPostOpen).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Read later' })).toHaveAttribute('aria-pressed', 'false'));
  });

  it('the end of a post not in Later writes nothing about Later', async () => {
    const api = contextApi({ setPostsLater: vi.fn() });
    renderStream(api);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    see(postEnd(POST_ID));
    await waitFor(() => expect(api.recordPostOpen).toHaveBeenCalled());
    expect(api.setPostsLater).not.toHaveBeenCalled();
  });

  it('one post at a time renders a single article and records the open at once', async () => {
    window.localStorage.setItem('insight.reader.flow', 'single');
    const api = contextApi();
    renderStream(api);
    await screen.findByRole('heading', { level: 1, name: '2026 in LLMs (so far)' });
    await nextReady();
    expect(streamEnd()).toBeNull();
    expect(screen.getAllByRole('article', { name: 'Post content' })).toHaveLength(1);
    expect(screen.getByRole('navigation', { name: 'After the post' })).toBeInTheDocument();
    await waitFor(() => expect(api.recordPostOpen).toHaveBeenCalledWith(POST_ID, expect.anything()));
  });
});

// ---- continue where I stopped (0030) ----

/** A long post: 40 paragraphs, about 5,000 characters (more than three screens). */
const PARAGRAPHS = Array.from({ length: 40 }, (_, i) => `Paragraph ${i + 1}. ${'Agents shipped everywhere this year and the tools got better. '.repeat(2)}`);
function longPost(overrides: Partial<Post> = {}) {
  return rssPost({
    content: PARAGRAPHS.join('\n\n'),
    content_html: PARAGRAPHS.map((text) => `<p>${text}</p>`).join(''),
    ...overrides,
  });
}

function positionApi(post: Post, resume: { resume_block?: number | null; resume_blocks?: number | null } = {}) {
  return baseApi(post, {
    getPostDetail: vi.fn().mockResolvedValue({
      success: true, post, reader_state: { post_id: post.id, is_favorited: false, open_count: 1, ...resume },
    }),
    savePostPosition: vi.fn().mockResolvedValue({ success: true }),
  });
}

const OFFER = /continue from where you stopped/i;

/** Lay the body out as if scrolled so that paragraph `top` (0-based) is the first in view. */
function scrollTo(top: number) {
  const article = screen.getByRole('article', { name: 'Post content' });
  article.getBoundingClientRect = () => ({ top: -top * 100 - 50, bottom: (40 - top) * 100 } as DOMRect);
  article.querySelectorAll('p').forEach((node, i) => {
    node.getBoundingClientRect = () => ({ top: (i - top) * 100, bottom: (i - top) * 100 + 90 } as DOMRect);
  });
  fireEvent.scroll(window);
}

describe('PostDetailPage continue where I stopped (issue 0030)', () => {
  beforeEach(() => {
    StubObserver.all = [];
    vi.stubGlobal('IntersectionObserver', StubObserver);
    window.localStorage.clear();
    resetStoredChoices();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
  });

  it('offers to continue a long post left part way, and only scrolls when asked', async () => {
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    const user = userEvent.setup();
    render(positionApi(longPost(), { resume_block: 16, resume_blocks: 40 }));
    const offer = await screen.findByRole('button', { name: 'Continue from where you stopped (40%)' });
    expect(scrollIntoView).not.toHaveBeenCalled();

    await user.click(offer);
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    const target = scrollIntoView.mock.contexts[0] as HTMLElement;
    expect(target.textContent).toMatch(/^Paragraph 17\./);
    expect(document.activeElement).toBe(target);
    expect(screen.queryByRole('button', { name: OFFER })).toBeNull();
  });

  it.each([
    ['barely started (under 5%)', longPost(), { resume_block: 1, resume_blocks: 40 }],
    ['nearly finished (over 90%)', longPost(), { resume_block: 38, resume_blocks: 40 }],
    ['never started', longPost(), {}],
    ['a short post', rssPost(), { resume_block: 1, resume_blocks: 2 }],
  ])('offers nothing for %s', async (_, post, resume) => {
    render(positionApi(post, resume));
    await screen.findByRole('heading', { level: 1 });
    expect(screen.queryByRole('button', { name: OFFER })).toBeNull();
  });

  it('saves the top block in view a few seconds after scrolling stops, not on every scroll', async () => {
    const api = positionApi(longPost());
    render(api);
    await screen.findByRole('heading', { level: 1 });
    vi.useFakeTimers();
    scrollTo(8);
    act(() => { vi.advanceTimersByTime(2000); });
    scrollTo(10);
    act(() => { vi.advanceTimersByTime(2000); });
    expect(api.savePostPosition).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(1500); });
    expect(api.savePostPosition).toHaveBeenCalledTimes(1);
    expect(api.savePostPosition).toHaveBeenCalledWith(POST_ID, 10, 40);
  });

  it('saves at once on leaving: the tab hidden, or the post closed', async () => {
    const api = positionApi(longPost());
    const { unmount } = render(api);
    await screen.findByRole('heading', { level: 1 });
    scrollTo(12);
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    expect(api.savePostPosition).toHaveBeenLastCalledWith(POST_ID, 12, 40);

    scrollTo(20);
    unmount();
    expect(api.savePostPosition).toHaveBeenLastCalledWith(POST_ID, 20, 40);
  });

  it('nothing is saved before you scroll: opening a post keeps where you stopped', async () => {
    const api = positionApi(longPost(), { resume_block: 16, resume_blocks: 40 });
    const { unmount } = render(api);
    await screen.findByRole('button', { name: OFFER });
    unmount();
    expect(api.savePostPosition).not.toHaveBeenCalled();
  });

  it('while the offer stands, looking about above the old place keeps it; reading past it replaces it', async () => {
    const api = positionApi(longPost(), { resume_block: 16, resume_blocks: 40 });
    const { unmount } = render(api);
    await screen.findByRole('button', { name: OFFER });
    scrollTo(3);
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    expect(api.savePostPosition).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: OFFER })).toBeInTheDocument();

    scrollTo(18);
    unmount();
    expect(api.savePostPosition).toHaveBeenCalledWith(POST_ID, 18, 40);
  });

  it('reaching the end clears the position, and reading back up does not store it again', async () => {
    const api = positionApi(longPost(), { resume_block: 16, resume_blocks: 40 });
    const { unmount } = render(api);
    await screen.findByRole('button', { name: OFFER });
    see(postEnd(POST_ID));
    await waitFor(() => expect(api.savePostPosition).toHaveBeenCalledWith(POST_ID, null, null));
    scrollTo(5);
    unmount();
    expect(api.savePostPosition).toHaveBeenCalledTimes(1);
  });

  it('in the stream only the post opened offers to continue, not one that joins below', async () => {
    const posts: Record<string, Post> = { [POST_ID]: longPost(), [NEXT_ID]: longPost({ id: NEXT_ID, title: 'The older post' }) };
    const api = contextApi({
      getPostDetail: vi.fn((id: string) => Promise.resolve({
        success: true, post: posts[id], reader_state: { post_id: id, resume_block: 16, resume_blocks: 40 },
      })),
      savePostPosition: vi.fn().mockResolvedValue({ success: true }),
    });
    renderStream(api);
    expect(await screen.findByRole('button', { name: OFFER })).toBeInTheDocument();
    await nextReady();
    see(streamEnd());
    await screen.findByRole('heading', { level: 1, name: 'The older post' });
    expect(screen.getAllByRole('button', { name: OFFER })).toHaveLength(1);
  });
});
