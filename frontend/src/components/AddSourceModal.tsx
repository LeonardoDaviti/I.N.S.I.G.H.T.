import React, { useState, useEffect } from 'react';
import { Plus } from 'lucide-react';
import { useApi } from '../services/ApiContext';
import { Button, Dialog, DialogContent, DialogFooter, FilterChip, Input } from './ui';
import { SubstackHowTo, cookieValue, isSubstackUrl, useConnections, useSaveCredential } from './connections';
import { errorMessage } from '../lib/apiError';
import { localDateISO, toDate } from '../lib/dates';
import { telegramBridge, type FeedFinding, type FoundFeed, type PageOffer, type PageWatchPreview, type PageWatchWhy } from '../services/api';
import BookmarkletHint from './BookmarkletHint';
import AddSeveralSources, { type AddedSource } from './AddSeveralSources';
import { HOMEPAGE_WARNING, sameAddress, shortAddress, siteName, withScheme } from '../lib/addresses';
import { platformAccount, type AccountPlatform } from '../lib/platformAccount';
import SourceJudge from './sources/SourceJudge';

// Why a page shows no article (the preview's `why`): said as it is, never "needs a browser" unless it does.
const NO_ARTICLES: Record<PageWatchWhy, string> = {
  none: 'No pages were found under this path.',
  script: 'This page\'s articles can\'t be read without a browser (it builds them with JavaScript).',
  pages: 'The pages under this path aren\'t articles (no date or text to read), and the page shows no pictures to follow.',
  failed: 'The pages under this path could not be read.',
};

interface Template {
  id: string;
  name: string;
  // None: the template always builds one address (Pipecraft, Gwern…), so there is no field.
  variableName?: string;
  // An empty variable still builds a source (GitHub Trending: all languages).
  optionalVariable?: boolean;
  variableLabel?: string;
  placeholder?: string;
  helperText: string;
  buildHandle: (value: string) => string;
  buildDisplayName: (value: string) => string;
  /** A field value as "Added: …" names it under the field; the value itself when unset. */
  addedName?: (value: string) => string;
  // Seconds to wait after fetching it; 1 when unset.
  fetchDelay?: number;
  // The source kind it is read by, when not a feed (YouTube, Reddit): sent as the source's platform.
  platform?: string;
}

/** An X account's feed is the bridge's: fetched at the Nitter template's pace, however it was found. */
const X_FETCH_DELAY = 10;

const TEMPLATES: Template[] = [
  {
    id: 'nitter',
    name: 'Nitter',
    variableName: 'username',
    variableLabel: 'Username',
    placeholder: 'Enter username...',
    helperText: 'Creates a source like https://nitter.local/{username}/rss',
    buildHandle: (value) => `https://nitter.local/${value.replace(/^@/, '').trim()}/rss`,
    buildDisplayName: (value) => value.replace(/^@/, '').trim(),
    fetchDelay: X_FETCH_DELAY,
  },
  {
    id: 'telegram-rss',
    name: 'Telegram RSS',
    variableName: 'username',
    variableLabel: 'Channel Username',
    placeholder: 'Enter channel username...',
    helperText: 'Creates a source like https://telegram.local/rss/seeall_notes?limit=50',
    buildHandle: (value) => `https://telegram.local/rss/${value.replace(/^@/, '').trim()}?limit=50`,
    buildDisplayName: (value) => value.replace(/^@/, '').trim(),
    fetchDelay: 5,
  },
  {
    id: 'youtube',
    name: 'YouTube',
    variableName: 'channel',
    variableLabel: 'Channel',
    placeholder: '@channel',
    helperText: 'Creates a source like https://www.youtube.com/@channel: its videos, read by yt-dlp',
    buildHandle: (value) => {
      const channel = value.trim().replace(/^https?:\/\/(www\.)?youtube\.com\//, '');
      return `https://www.youtube.com/${channel.includes('/') ? channel : `@${channel.replace(/^@/, '')}`}`;
    },
    buildDisplayName: (value) => value.trim().replace(/^@/, '').split('/').pop() ?? '',
    platform: 'youtube',
  },
  {
    id: 'reddit',
    name: 'Reddit',
    variableName: 'subreddit',
    variableLabel: 'Subreddit',
    placeholder: 'Enter subreddit...',
    helperText: 'Creates a source like r/{subreddit}: its new posts with their links',
    buildHandle: (value) => `r/${value.trim().replace(/^\/?r\//, '')}`,
    buildDisplayName: (value) => `r/${value.trim().replace(/^\/?r\//, '')}`,
    platform: 'reddit',
  },
  {
    id: 'lesswrong',
    name: 'LessWrong',
    helperText: 'LessWrong\'s posts; the archive reaches far back.',
    buildHandle: () => 'https://www.lesswrong.com/feed.xml',
    buildDisplayName: () => 'LessWrong',
  },
  {
    id: 'gwern',
    name: 'Gwern',
    helperText: 'Gwern\'s essays from gwern.net; the archive reaches every page.',
    buildHandle: () => 'https://gwern.net',
    buildDisplayName: () => 'Gwern',
  },
  {
    id: 'dario-amodei',
    name: 'Dario Amodei Blog',
    helperText: 'Dario Amodei\'s essays and posts from darioamodei.com.',
    buildHandle: () => 'https://darioamodei.com',
    buildDisplayName: () => 'Dario Amodei',
  },
  {
    id: 'pipecraft',
    name: 'Pipecraft (Tornike Gomareli)',
    helperText: 'Tornike Gomareli\'s posts and essays from pipecraft.me, read in full.',
    buildHandle: () => 'https://www.pipecraft.me/',
    buildDisplayName: () => 'Pipecraft',
  },
  {
    id: 'github-trending',
    name: 'GitHub Trending',
    variableName: 'language',
    variableLabel: 'Language',
    optionalVariable: true,
    placeholder: 'All languages',
    helperText: 'Today\'s trending repositories, each a post with its README, from the GitHubTrendingRSS feed (github.com has none). Leave empty for all languages. For the week or the month, change daily/ to weekly/ or monthly/ in the URL.',
    buildHandle: (value) => {
      const language = value.trim().toLowerCase().replace(/\s+/g, '-');
      return `https://mshibanami.github.io/GitHubTrendingRSS/daily/${encodeURIComponent(language || 'all')}.xml`;
    },
    buildDisplayName: (value) => (value.trim() ? `GitHub Trending · ${value.trim()}` : 'GitHub Trending'),
    addedName: (value) => (value === 'all' ? 'All languages' : value.charAt(0).toUpperCase() + value.slice(1).replace(/-/g, ' ')),
  },
  {
    id: 'deeplearning-batch',
    name: 'DeepLearning.AI The Batch',
    helperText: 'Every issue of The Batch newsletter; the archive reaches its first issue.',
    buildHandle: () => 'https://www.deeplearning.ai/the-batch/',
    buildDisplayName: () => 'DeepLearning.AI The Batch',
  },
  {
    id: 'philschmid-cloud-attention',
    name: 'Cloud Attention',
    helperText: 'Every issue of Phil Schmid\'s Cloud Attention newsletter, read in full.',
    buildHandle: () => 'https://www.philschmid.de/cloud-attention',
    buildDisplayName: () => 'Phil Schmid Cloud Attention',
  },
  {
    id: 'ztm-ml-monthly',
    name: 'ZTM AI & ML Monthly',
    helperText: 'Every issue of Zero To Mastery\'s AI & ML Monthly newsletter, read in full.',
    buildHandle: () => 'https://zerotomastery.io/newsletters/machine-learning-monthly/1/',
    buildDisplayName: () => 'Zero To Mastery AI & ML Monthly',
  },
];

/** The address a template always builds, whatever its field (Pipecraft, Gwern…); null when the field changes it
 *  (Nitter, GitHub Trending), so it can be added once per value. */
function fixedHandle(template: Template): string | null {
  return template.variableName ? null : template.buildHandle('');
}

/** The field values of a template already among the addresses (GitHub Trending: All languages, Python). */
function addedValues(template: Template, addresses: readonly string[]): string[] {
  const marker = 'insightvalue';
  const [head, tail = ''] = sameAddress(template.buildHandle(marker)).split(marker);
  return addresses.map(sameAddress)
    .filter((address) => address.length > head.length + tail.length && address.startsWith(head) && address.endsWith(tail))
    .map((address) => decodeURIComponent(address.slice(head.length, address.length - tail.length)))
    .map((value) => template.addedName?.(value) ?? value);
}

/** A path as the server keeps it: "news" -> "/news/"; "" stays "" (the server infers it). */
function normalisePath(path: string): string {
  const inner = path.trim().replace(/^\/+|\/+$/g, '');
  return path.trim() ? (inner ? `/${inner}/` : '/') : '';
}

/** A preview item's local calendar date; "" without one. */
function calendarDate(value: string | null): string {
  const date = toDate(value);
  return date ? localDateISO(date) : '';
}

const TELEGRAM_BRIDGE = 'https://telegram.local';
const NO_BRIDGE = 'No Telegram bridge is set up on this server (TELEGRAM_RSS_HOSTS in .env). Set one, or '
  + 'connect your Telegram account in Connections and add the channel as @channel.';

/** The Telegram template on the server's bridge: undefined until known; null builds no address and says why. */
function onBridge(template: Template, bridge: string | null | undefined): Template {
  if (template.id !== 'telegram-rss' || bridge === undefined || bridge === TELEGRAM_BRIDGE) return template;
  if (bridge === null) return { ...template, helperText: NO_BRIDGE, buildHandle: () => '' };
  return {
    ...template,
    helperText: template.helperText.replace(TELEGRAM_BRIDGE, bridge),
    buildHandle: (value) => template.buildHandle(value).replace(TELEGRAM_BRIDGE, bridge),
  };
}

// The template a platform account is followed by (Follow… on a Discover suggestion). An X account has none: the feed
// finder answers with the server's own Nitter bridge, as for any address.
const ACCOUNT_TEMPLATES: Partial<Record<AccountPlatform, string>> = { telegram: 'telegram-rss', youtube: 'youtube', reddit: 'reddit' };

/** The template and its value an address starts from, when it names a platform account. */
function startingTemplate(address: string | undefined): { template: Template; value: string } | null {
  const account = address ? platformAccount(address) : null;
  const id = account ? ACCOUNT_TEMPLATES[account.platform] : undefined;
  const template = id ? TEMPLATES.find((t) => t.id === id) : undefined;
  return account && template ? { template, value: account.value } : null;
}
const isXAccount = (address: string) => platformAccount(address)?.platform === 'x';

// why the finder found no feed, and why a feed found is the site's rather than this page's
const NO_FEED_BECAUSE: Record<string, string> = {
  blocked: 'the site refused INSIGHT (blocked)',
  'rate-limited': 'the site is limiting requests (rate-limited); try again later',
  'needs login': 'the page needs a login',
  gone: 'the page is gone',
  'server error': 'the site answered with a server error',
  'empty feed': 'the feed has no items yet',
  'no bridge': 'no bridge is set up on this server for this platform',
  // a bridge IS set up, but its feed gave nothing twice (slow, empty or down)
  'bridge did not answer': 'the bridge on this server did not answer (asked twice); try again in a minute',
};
const NOT_THIS_PAGE: Record<string, string> = {
  other_scope: 'none of this page\'s articles are in it',
  stale: 'its newest item is much older than this page\'s',
};

function noFeedNote(reason: string | undefined): string {
  const because = reason ? NO_FEED_BECAUSE[reason] : undefined;
  return because ? `No feed found: ${because}` : 'No feed found on this page';
}

function holdsLabel(holds: number, linked: number): string {
  if (linked === 1) return holds ? 'Holds the article your sources linked' : 'Does not hold the article your sources linked';
  return `Holds ${holds} of the ${linked} articles your sources linked`;
}

interface AddSourceModalProps {
  /** The addresses already in the sources: a one-address template among them is not offered. */
  existingAddresses?: readonly string[];
  onClose: () => void;
  onAdd: (source: {
    handle_or_url: string;
    display_name: string;
    fetch_delay_seconds?: number;
    page_watch?: { prefix?: string; gallery?: boolean };
    platform?: string;
  }) => void;
  /** Several sources were added at once: fetch them; close when all were added. */
  onAddMany?: (added: AddedSource[], close: boolean) => void;
  /** An address to start from (Follow… on a suggested source): looked up as if typed; a platform account's opens its
   *  platform's template with the account filled in. */
  initialAddress?: string;
}

export default function AddSourceModal({ existingAddresses = [], onClose, onAdd, onAddMany, initialAddress }: AddSourceModalProps) {
  const api = useApi();
  const [start] = useState(() => startingTemplate(initialAddress));
  const [selectedTemplate, setSelectedTemplate] = useState<Template | null>(start?.template ?? null);
  const [templateVariable, setTemplateVariable] = useState(start?.value ?? '');
  const [handleOrUrl, setHandleOrUrl] = useState(start ? '' : initialAddress ?? '');
  const [displayName, setDisplayName] = useState('');
  const [displayNameManuallyEdited, setDisplayNameManuallyEdited] = useState(false);
  // A template's own pace (Nitter, the Telegram bridge); a source typed in takes the default.
  const [fetchDelay, setFetchDelay] = useState<number | undefined>(start?.template.fetchDelay);
  const [several, setSeveral] = useState(false);
  // A Substack URL offers the paid-subscription cookie; it saves to Connections, shared by every Substack source.
  const substack = isSubstackUrl(handleOrUrl);
  const connections = useConnections(substack);
  const substackSid = connections.data?.providers.find((p) => p.provider === 'substack')?.fields.find((f) => f.key === 'sid');
  const [sid, setSid] = useState('');
  const [sidError, setSidError] = useState<string | null>(null);
  const saveSid = useSaveCredential();
  
  // The templates, less the one-address ones already added (Pipecraft, Gwern…).
  const added = new Set(existingAddresses.map(sameAddress));
  const availableTemplates = TEMPLATES.filter((t) => {
    const fixed = fixedHandle(t);
    return !(fixed && added.has(sameAddress(fixed)));
  });

  // the Telegram bridge the server is set up with, asked when its template is chosen
  const [bridge, setBridge] = useState<string | null | undefined>(undefined);
  const wantsBridge = selectedTemplate?.id === 'telegram-rss';
  useEffect(() => {
    if (!wantsBridge || bridge !== undefined) return;
    let cancelled = false;
    telegramBridge().then((found) => { if (!cancelled) setBridge(found); }, () => undefined);
    return () => { cancelled = true; };
  }, [wantsBridge, bridge]);
  const shownTemplate = selectedTemplate ? onBridge(selectedTemplate, bridge) : null;

  useEffect(() => {
    if (selectedTemplate && (templateVariable || selectedTemplate.optionalVariable)) {
      const template = onBridge(selectedTemplate, bridge);
      const normalized = templateVariable.trim();
      const sourceValue = template.buildHandle(normalized);
      setHandleOrUrl(sourceValue);

      if (!displayNameManuallyEdited) {
        setDisplayName(template.buildDisplayName(normalized));
      }
    }
  }, [selectedTemplate, bridge, templateVariable, displayNameManuallyEdited]);

  // A typed address that is not a feed: after a pause (or on leaving the field) the finder looks for the page's
  // feed, and the field becomes it. Add waits meanwhile.
  const address = handleOrUrl.trim();
  const findsFeed = !selectedTemplate;
  const [lookup, setLookup] = useState('');
  const [finding, setFinding] = useState<(FeedFinding & { for: string }) | null>(null);
  const foundFeeds = finding?.feeds ?? [];
  const settled = !!finding && (finding.for === address || foundFeeds.some((feed) => feed.url === address));
  const looking = findsFeed && !!address && !settled;
  const alreadyAdded = !!address && added.has(sameAddress(address));

  useEffect(() => {
    if (!findsFeed || !address) return;
    const timeout = window.setTimeout(() => setLookup(address), 600);
    return () => window.clearTimeout(timeout);
  }, [findsFeed, address]);

  // typing on drops the lookup in flight: its answer would replace what is typed now
  useEffect(() => {
    if (!lookup || address !== lookup
      || (finding && (finding.for === lookup || (finding.feeds ?? []).some((feed) => feed.url === lookup)))) return;
    let cancelled = false;
    void api.findFeed(lookup).then((result) => {
      if (cancelled) return;
      setFinding({ ...result, for: lookup });
      const first = result.status === 'feed' || result.status === 'found' ? result.feeds?.[0] : undefined;
      if (first) {
        setHandleOrUrl(first.url);
        if (!displayNameManuallyEdited && first.title) setDisplayName(first.title);
      }
      // an X account comes back as the server's bridge feed: read at the bridge's pace
      setFetchDelay(first && isXAccount(lookup) ? X_FETCH_DELAY : undefined);
      // the page holding the most links from your sources is chosen already, with its preview; the others listed
      const best = result.status === 'none' && result.linked ? result.pages?.[0] : undefined;
      if (best) {
        setPagePreview({ success: true, ...best, for: best.url, asked: '' });
        setPath(best.prefix);
        setFollow({ for: lookup, page: best.url });
      }
    });
    return () => { cancelled = true; };
  }, [api, lookup, address, finding, displayNameManuallyEdited]);

  const chooseFeed = (feed: FoundFeed) => {
    setHandleOrUrl(feed.url);
    if (!displayNameManuallyEdited && feed.title) setDisplayName(feed.title);
  };

  const feedNote = !findsFeed || !address ? null
    : looking ? 'Looking for a feed…'
      : alreadyAdded ? null
        : finding?.success === false ? 'Could not look for a feed; the address is added as typed.'
          : finding?.status === 'direct' ? 'INSIGHT reads this site directly'
            : finding?.status === 'none' && finding.refused ? `Not added: ${finding.refused}`
              : finding?.status === 'none' ? noFeedNote(finding.reason)
              : finding?.status === 'found' && finding.note ? `Only a saved search was found: ${shortAddress(foundFeeds[0]?.url ?? '')}`
              : finding?.status === 'found' && foundFeeds.length === 1 && foundFeeds[0].not_this_page
                ? `Found the site's feed, not this page's: ${shortAddress(foundFeeds[0].url)} (${NOT_THIS_PAGE[foundFeeds[0].not_this_page]})`
              : finding?.status === 'found' && foundFeeds.length === 1
                ? `Found the feed for this page: ${shortAddress(foundFeeds[0].url)}${foundFeeds[0].saved_search ? ' (a saved search)' : ''}`
                : finding?.status === 'feed' && foundFeeds[0]?.saved_search ? 'This feed is a saved search'
                : null;
  // No feed: the page itself can be followed (its articles read from its links and the sitemap); the preview is
  // asked again when the path changes. For a site's home page the finder offers its blog or news pages instead.
  const [follow, setFollow] = useState<{ for: string; page: string } | null>(null);
  const [path, setPath] = useState('');
  const [pagePreview, setPagePreview] = useState<(PageWatchPreview & { for: string; asked: string }) | null>(null);
  const noFeed = findsFeed && settled && finding?.status === 'none';
  const offers = noFeed ? finding?.pages ?? [] : [];
  // every feed found is the site's, not this page's: the page itself can be followed instead
  const watchOffer = findsFeed && settled && finding?.status === 'found' ? finding.watch : undefined;
  const following = (noFeed || !!watchOffer) && follow?.for === address;
  const followed = following && follow ? follow.page : address;
  const followsHome = !!finding?.homepage && followed === address;
  const askedPath = normalisePath(path);
  const previewed = !!pagePreview && pagePreview.for === followed
    && (!askedPath || askedPath === pagePreview.asked || askedPath === pagePreview.prefix);
  const pageItems = previewed ? pagePreview?.items ?? [] : [];

  useEffect(() => {
    if (!following || previewed) return;
    let cancelled = false;
    const timeout = window.setTimeout(() => {
      void api.previewPageWatch(followed, askedPath || undefined).then((result) => {
        if (cancelled) return;
        setPagePreview({ ...result, for: followed, asked: askedPath });
        if (!askedPath && result.prefix) setPath(result.prefix);
      });
    }, askedPath ? 600 : 0);
    return () => { cancelled = true; window.clearTimeout(timeout); };
  }, [api, following, previewed, followed, askedPath]);

  // An offered page comes with its preview: following it asks nothing more.
  const followOffer = (offer: PageOffer) => {
    setPagePreview({ success: true, ...offer, for: offer.url, asked: '' });
    setPath(offer.prefix);
    setFollow({ for: address, page: offer.url });
  };
  const offerLabel = (offer: PageOffer) => `Follow ${siteName(offer.url)}: ${offer.found} article${offer.found === 1 ? '' : 's'}`;
  const otherOffers = offers.filter((offer) => offer.url !== (following ? followed : offers[0]?.url));
  // every finding says how many links from your sources it holds
  const linked = finding?.linked ?? 0;
  const ranked = linked > 0 && offers.length > 0;

  // No articles but pictures: the page is followed as a gallery, each new picture a post (0299)
  const pictures = previewed && pageItems.length === 0 ? pagePreview?.gallery : undefined;
  const asGallery = following && !!pictures && pictures.found > 0;
  const pageNote = !following ? null
    : !previewed ? 'Looking for articles…'
      : pagePreview?.success === false ? `Could not read this page: ${pagePreview.error ?? 'unknown error'}`
        : asGallery ? `No articles here, but ${pictures.found} picture${pictures.found === 1 ? '' : 's'}: following the page keeps each new one as a post.`
          : pageItems.length === 0 ? NO_ARTICLES[pagePreview?.why ?? 'pages']
            : `Found ${pagePreview?.found} article${pagePreview?.found === 1 ? '' : 's'} under ${pagePreview?.prefix}${pagePreview?.sitemap ? ' (from the sitemap)' : ''}`;
  const canFollow = following && previewed && (pageItems.length > 0 || asGallery);

  // "Is this worth it?": once the finder found a feed, or page watching found the page's articles
  const judgeAddress = alreadyAdded || !findsFeed ? null
    : canFollow ? withScheme(followed)
      : settled && (finding?.status === 'found' || finding?.status === 'feed' || finding?.status === 'direct') ? address
        : null;

  const canAdd = !!address && !saveSid.isPending && !looking && !alreadyAdded
    && !(findsFeed && finding?.status === 'none' && !canFollow);

  const handleTemplateClick = (template: Template) => {
    setSelectedTemplate(template);
    setFetchDelay(template.fetchDelay);
    setTemplateVariable('');
    const builds = !template.variableName || Boolean(template.optionalVariable);
    setHandleOrUrl(builds ? template.buildHandle('') : '');
    setDisplayName(builds ? template.buildDisplayName('') : '');
    setDisplayNameManuallyEdited(false);
  };

  const handleAdd = async () => {
    const cookie = substack ? cookieValue(sid) : '';
    if (cookie) {
      setSidError(null);
      try {
        await saveSid.mutateAsync({ provider: 'substack', key: 'sid', value: cookie });
        setSid('');
      } catch (err) {
        setSidError(errorMessage(err));
        return;
      }
    }

    onAdd({
      handle_or_url: canFollow ? withScheme(followed) : address,
      // A site's blog followed keeps the pasted address as its name ("stripe.com").
      display_name: displayName.trim() || (canFollow && followed !== address ? siteName(address) : ''),
      ...(fetchDelay ? { fetch_delay_seconds: fetchDelay } : {}),
      ...(asGallery ? { page_watch: { gallery: true } }
        : canFollow && pagePreview?.prefix ? { page_watch: { prefix: pagePreview.prefix } } : {}),
      ...(selectedTemplate?.platform ? { platform: selectedTemplate.platform } : {}),
    });

    onClose();
  };

  const hint = 'mt-1 text-[0.75rem] text-fg-3';
  const label = 'mb-1.5 block text-[0.8125rem] font-medium text-fg';
  const templateAdded = selectedTemplate?.variableName ? addedValues(selectedTemplate, existingAddresses) : [];

  if (several && onAddMany) {
    return (
      <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
        <DialogContent title="Add several sources" className="w-[min(40rem,calc(100vw-2rem))]">
          <AddSeveralSources existingAddresses={existingAddresses} onBack={() => setSeveral(false)} onClose={onClose} onAdded={onAddMany} />
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent title="Add source" className="w-[min(32rem,calc(100vw-2rem))]">
        <form
          className="mt-4 space-y-5"
          onSubmit={(event) => { event.preventDefault(); if (canAdd) void handleAdd(); }}
        >
          {availableTemplates.length > 0 && (
            <div>
              <span className={label}>Start from a template</span>
              <div className="flex flex-wrap gap-2">
                {availableTemplates.map((template) => (
                  <FilterChip
                    key={template.id}
                    selected={selectedTemplate?.id === template.id}
                    onClick={() => handleTemplateClick(template)}
                  >
                    {template.name}
                  </FilterChip>
                ))}
              </div>
            </div>
          )}

          {selectedTemplate && (
            <div className="rounded-md border border-line bg-surface p-3">
              {selectedTemplate.variableName ? (
                <>
                  <label htmlFor="template-var" className={label}>
                    {selectedTemplate.variableLabel} (for {selectedTemplate.name})
                  </label>
                  <Input
                    id="template-var"
                    value={templateVariable}
                    onChange={(e) => setTemplateVariable(e.target.value)}
                    placeholder={selectedTemplate.placeholder}
                  />
                  <p className="mt-1.5 font-mono text-[0.75rem] text-fg-2 [overflow-wrap:anywhere]">
                    → {(shownTemplate ?? selectedTemplate).buildHandle(templateVariable || (selectedTemplate.optionalVariable ? '' : `{${selectedTemplate.variableName}}`))}
                  </p>
                  {templateAdded.length ? <p className={hint}>Added: {templateAdded.join(', ')}</p> : null}
                </>
              ) : null}
              <p className={selectedTemplate.variableName ? hint : 'text-[0.8125rem] text-fg-2'}>{(shownTemplate ?? selectedTemplate).helperText}</p>
            </div>
          )}

          {availableTemplates.length > 0 && (
            <div className="flex items-center gap-3" aria-hidden="true">
              <div className="flex-1 border-t border-line" />
              <span className="text-[0.75rem] text-fg-3">or enter it yourself</span>
              <div className="flex-1 border-t border-line" />
            </div>
          )}

          <div>
            <div className="flex items-baseline justify-between gap-3">
              <label htmlFor="handle_or_url" className={label}>Feed URL or handle</label>
              {onAddMany ? (
                <button type="button" className="text-[0.8125rem] text-fg-2 underline underline-offset-2 hover:text-fg" onClick={() => setSeveral(true)}>
                  Add several…
                </button>
              ) : null}
            </div>
            <Input
              id="handle_or_url"
              value={handleOrUrl}
              onChange={(e) => setHandleOrUrl(e.target.value)}
              placeholder="https://example.com/feed.xml"
              disabled={!!selectedTemplate && !!templateVariable}
              autoComplete="off"
              onBlur={() => { if (findsFeed && address) setLookup(address); }}
            />
            {alreadyAdded && !looking ? <p role="status" className={hint}>This feed is already in your sources</p> : null}
            {feedNote ? <p role="status" className={hint}>{feedNote}</p> : null}
            {feedNote && linked > 0 && finding?.status === 'found' && foundFeeds.length === 1 ? (
              <p className={hint}>{holdsLabel(foundFeeds[0].holds ?? 0, linked)}</p>
            ) : null}
            {noFeed && !alreadyAdded && ranked ? (
              <fieldset className="mt-2">
                <legend className={hint}>
                  {offers.length === 1 ? 'A page to follow' : `${offers.length} pages to follow`}, the most of your sources&apos; links first
                </legend>
                <div className="mt-1.5 space-y-1.5">
                  {offers.map((offer) => (
                    <label key={offer.url} className="flex cursor-pointer items-start gap-2.5 text-[0.8125rem] text-fg">
                      <input
                        type="radio"
                        name="page_offer"
                        className="mt-1 accent-current"
                        checked={following && followed === offer.url}
                        onChange={() => followOffer(offer)}
                      />
                      <span className="min-w-0">
                        <span className="[overflow-wrap:anywhere]">{siteName(offer.url)}</span>
                        <span className="text-fg-3"> · {offer.found} article{offer.found === 1 ? '' : 's'}</span>
                        <span className="block text-[0.75rem] text-fg-3">{holdsLabel(offer.holds ?? 0, linked)}</span>
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>
            ) : noFeed && !alreadyAdded && !following && offers.length > 0 ? (
              <Button size="sm" className="mt-2" onClick={() => followOffer(offers[0])}>{offerLabel(offers[0])}</Button>
            ) : noFeed && !alreadyAdded && !following ? (
              <>
                {finding?.homepage ? <p className={hint}>{HOMEPAGE_WARNING}</p> : null}
                <Button size="sm" className="mt-2" onClick={() => setFollow({ for: address, page: address })}>Follow this page instead</Button>
              </>
            ) : null}
            {noFeed && !alreadyAdded && !ranked && otherOffers.length > 0 ? (
              <details className="mt-2">
                <summary className="cursor-pointer select-none text-[0.8125rem] text-fg-2 hover:text-fg">Other pages on this site</summary>
                <ul className="mt-1.5 space-y-1">
                  {otherOffers.map((offer) => (
                    <li key={offer.url}>
                      <button type="button" className="text-[0.8125rem] text-fg-2 underline underline-offset-2 hover:text-fg" onClick={() => followOffer(offer)}>
                        {offerLabel(offer)}
                      </button>
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
            {watchOffer && !alreadyAdded && !following ? (
              <Button size="sm" className="mt-2" onClick={() => followOffer(watchOffer)}>Follow this page instead</Button>
            ) : null}
            {following ? (
              <div className="mt-2 space-y-3 rounded-md border border-line p-3" data-testid="page-watch">
                {followed !== address ? <p className="text-[0.8125rem] text-fg">Following {siteName(followed)}</p> : null}
                {followsHome ? <p className="text-[0.8125rem] text-fg-2">{HOMEPAGE_WARNING}</p> : null}
                <p role="status" className="text-[0.8125rem] text-fg-2">{pageNote}</p>
                {pageItems.length > 0 ? (
                  <ul className="space-y-1">
                    {pageItems.map((item) => (
                      <li key={item.url} className="flex gap-2 text-[0.8125rem] text-fg">
                        <span className="min-w-0 flex-1 truncate">{item.title}</span>
                        <span className="shrink-0 tabular-nums text-fg-3">{calendarDate(item.published_at)}</span>
                      </li>
                    ))}
                  </ul>
                ) : null}
                {asGallery ? (
                  <ul className="space-y-1" aria-label="Pictures on this page">
                    {pictures.items.map((item) => (
                      <li key={item.url} className="truncate text-[0.8125rem] text-fg">{item.caption || item.image}</li>
                    ))}
                  </ul>
                ) : null}
                <div>
                  <label htmlFor="page_watch_path" className={label}>Path <span className="font-normal text-fg-3">(optional)</span></label>
                  <Input
                    id="page_watch_path"
                    value={path}
                    onChange={(e) => setPath(e.target.value)}
                    placeholder="/news/"
                    autoComplete="off"
                    spellCheck={false}
                    className="font-mono"
                  />
                  <p className={hint}>Only the site&apos;s pages under this path are followed.</p>
                </div>
              </div>
            ) : null}
            {findsFeed && settled && finding?.status === 'found' && foundFeeds.length > 1 ? (
              <fieldset className="mt-2">
                <legend className={hint}>This page has {foundFeeds.length} feeds</legend>
                <div className="mt-1.5 space-y-1.5">
                  {foundFeeds.map((feed) => (
                    <label key={feed.url} className="flex cursor-pointer items-start gap-2.5 text-[0.8125rem] text-fg">
                      <input
                        type="radio"
                        name="found_feed"
                        className="mt-1 accent-current"
                        checked={address === feed.url}
                        onChange={() => chooseFeed(feed)}
                      />
                      <span className="min-w-0">
                        {feed.title || shortAddress(feed.url)}
                        <span className="block font-mono text-[0.75rem] text-fg-3 [overflow-wrap:anywhere]">{shortAddress(feed.url)}</span>
                        {linked > 0 ? <span className="block text-[0.75rem] text-fg-3">{holdsLabel(feed.holds ?? 0, linked)}</span> : null}
                        {feed.moved_to ? <span className="block text-[0.75rem] text-fg-3">The posts of this feed now live at {feed.moved_to}</span> : null}
                        {feed.saved_search ? <span className="block text-[0.75rem] text-fg-3">A saved search, not the site&apos;s own feed</span> : null}
                        {feed.not_this_page ? <span className="block text-[0.75rem] text-fg-3">The site&apos;s feed, not this page&apos;s ({NOT_THIS_PAGE[feed.not_this_page]})</span> : null}
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>
            ) : null}
            {judgeAddress ? <SourceJudge key={judgeAddress} address={judgeAddress} /> : null}
          </div>

          {substack ? (
            <div className="space-y-2 rounded-md border border-line p-3" data-testid="substack-sid">
              {substackSid?.set ? (
                <p className="text-[0.8125rem] text-fg-2">
                  Paid posts: your Substack session is set in Connections
                  {substackSid.last4 ? <span className="font-mono"> (••••{substackSid.last4})</span> : null}. Every Substack source shares it.
                </p>
              ) : (
                <>
                  <label htmlFor="substack_sid" className={label}>
                    Paid subscription? Add your substack.sid <span className="font-normal text-fg-3">(optional)</span>
                  </label>
                  <Input
                    id="substack_sid"
                    type="password"
                    value={sid}
                    onChange={(e) => setSid(e.target.value)}
                    placeholder="Paste the substack.sid cookie"
                    autoComplete="off"
                    spellCheck={false}
                    aria-invalid={sidError ? true : undefined}
                    className="font-mono"
                  />
                  <p className={hint}>Saved to Connections and shared by every Substack source. Without it, paid posts arrive as teasers.</p>
                  <SubstackHowTo />
                  {sidError ? (
                    <p role="alert" className="text-[0.75rem] text-fg [overflow-wrap:anywhere]">
                      <span aria-hidden="true" className="mr-1 font-semibold">×</span>{sidError}
                    </p>
                  ) : null}
                </>
              )}
            </div>
          ) : null}

          <div>
            <label htmlFor="display_name" className={label}>Name</label>
            <Input
              id="display_name"
              value={displayName}
              onChange={(e) => {
                setDisplayName(e.target.value);
                setDisplayNameManuallyEdited(true);
              }}
              placeholder="Optional; derived from the URL when empty"
            />
          </div>

          <DialogFooter>
            <Button variant="ghost" onClick={onClose}>Cancel</Button>
            <Button type="submit" variant="primary" disabled={!canAdd}>
              <Plus aria-hidden="true" /> Add source
            </Button>
          </DialogFooter>
          {/* one page rather than a whole site */}
          <div className="border-t border-line pt-3"><BookmarkletHint /></div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
