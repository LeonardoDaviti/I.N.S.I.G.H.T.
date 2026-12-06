import type { FeedStory, NewsScore } from '../services/api';
import type { MarkxNewsSections } from '../services/markx';
import { plural } from './format.ts';
import { coveredNames } from './story.ts';

// Kept apart from lib/story.ts, which the feed row (the reader's initial JS) imports; only the News view reads these.

/** What a News story's score is made of: "4 sources (1 share) · in 1 roundup"; the number is the story's voices. */
export function newsWords(news: Pick<NewsScore, 'shares' | 'mentions'>, voices: number): string {
  return [
    `${plural(voices, 'source')}${news.shares ? ` (${plural(news.shares, 'share')})` : ''}`,
    news.mentions ? `in ${plural(news.mentions, 'roundup')}` : null,
  ].filter(Boolean).join(' · ');
}

/** A source's part in a story, sent on a source's page as `news.scope_role` / `classic.scope_role` (optional). */
export type ScopeRole = 'origin' | 'report' | 'share' | 'mention';
export type ScopedNews = NewsScore & { scope_role?: ScopeRole | null };
const ROLE_WORDS: Record<ScopeRole, string> = { origin: 'Started it', report: 'Covered', share: 'Shared', mention: 'Mentioned' };

/** "Started it", "Covered", "Shared", "Mentioned"; null when the API sends none, or one this reader doesn't know. */
export function scopeRoleWords(row: { scope_role?: string | null }): string | null {
  const role = row.scope_role;
  return role && Object.hasOwn(ROLE_WORDS, role) ? ROLE_WORDS[role as ScopeRole] : null;
}

/** A News row's line: on a source's page its part first, then its score, then who covered it, first reporter first. */
export function newsLine(news: ScopedNews, story: FeedStory): string {
  return [notableWords(news), scopeRoleWords(news), newsWords(news, story.voices), coveredNames(story)].filter(Boolean).join(' · ');
}

const WEEK = 7 * 24 * 60 * 60 * 1000;
const dayMonth = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' });
const dayMonthYear = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });

/** The Monday a date's week begins on, at local midnight. */
function weekStart(date: Date): Date {
  const start = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7));
  return start;
}

/**
 * A News story's part by `first_at`: "Last 48 hours" (`part === 'recent'`), "This week" (since Monday), then
 * "Week of 12 Oct" per earlier week. `rank` orders the parts, newest first.
 */
export function newsPart(news: Pick<NewsScore, 'part' | 'first_at'> & { notable?: boolean }, now: Date = new Date()): { label: string; rank: number } {
  // The significant rows of the week coverage alone would bury: after the last 48 hours, above the older parts
  // (0286: above every part, five rows of Nov 23-25 sat over all of Nov 27-28).
  if (news.notable) return { label: NOTABLE, rank: 0.5 };
  if (news.part === 'recent') return { label: 'Last 48 hours', rank: 0 };
  const thisWeek = weekStart(now);
  const began = new Date(news.first_at);
  if (Number.isNaN(began.getTime()) || began >= thisWeek) return { label: 'This week', rank: 1 };
  const start = weekStart(began);
  const format = start.getFullYear() === now.getFullYear() ? dayMonth : dayMonthYear;
  // Rounded: a week across a clock change is an hour short or long.
  return { label: `Week of ${format.format(start)}`, rank: 1 + Math.round((thisWeek.getTime() - start.getTime()) / WEEK) };
}

export const NOTABLE = 'Notable for you';

/** Why a Notable row is there, in a few words: "New method · usable now". */
export function notableWords(news: Pick<NewsScore, 'rank' | 'notable'>): string | null {
  const rank = news.rank;
  if (!news.notable || !rank) return null;
  const event = rank.event && rank.event !== 'other' ? rank.event.replace(/_/g, ' ') : null;
  const usable = rank.usable === 'now' ? 'usable now' : rank.usable === 'soon' ? 'usable soon' : null;
  const words = [event ? event[0].toUpperCase() + event.slice(1) : null, usable].filter(Boolean).join(' · ');
  return words || null;
}

/** News rows in their parts, the newest part first, each part in the API's order (ranked, or by score). */
export function inNewsParts<T extends { news?: (Pick<NewsScore, 'part' | 'first_at'> & { notable?: boolean }) | null }>(items: T[], now: Date = new Date()): T[] {
  const rank = (item: T) => (item.news ? newsPart(item.news, now).rank : 0);
  // Array sort is stable: within a part the API's order stays.
  return [...items].sort((a, b) => rank(a) - rank(b));
}

type SectionedRow = { story?: { id: string } | null };

/** A row's section title under Haiku's sections (0286): its group's, or "New since" when no answer placed it. */
export function sectionTitles(sections: MarkxNewsSections | null | undefined): (item: SectionedRow) => string {
  const of = new Map<string, string>();
  for (const g of sections?.groups ?? []) for (const id of g.rows) of.set(id, g.title);
  return (item: SectionedRow) => (item.story ? of.get(item.story.id) : undefined) ?? 'New since';
}

/** "In sections" (0286): Haiku's sections in their order, the rows no answer placed yet first ("New since"); inside
 *  each, News' own order. A row is its section's by its row id (the story's id). */
export function inSections<T extends SectionedRow>(items: T[], sections: MarkxNewsSections): T[] {
  const title = sectionTitles(sections);
  const order = new Map<string, number>([['New since', -1], ...sections.groups.map((g, n) => [g.title, n] as [string, number])]);
  return [...items].sort((a, b) => (order.get(title(a)) ?? -1) - (order.get(title(b)) ?? -1));
}

/** Whether a News page's sections can be shown ("In sections" is offered only then). */
export function canSection(sections: MarkxNewsSections | null | undefined): sections is MarkxNewsSections {
  return Boolean(sections?.at && sections.groups.length);
}

/** News's rows in the order the list shows them: by part, or in Haiku's sections when that view is on and the
 *  page has them. NewsList and the post page's j/k (0308) both use it, so the walk follows the list. */
export function newsRowOrder<T extends SectionedRow & { news?: (Pick<NewsScore, 'part' | 'first_at'> & { notable?: boolean }) | null }>(
  items: T[],
  sections: MarkxNewsSections | null | undefined,
  sectioned: boolean,
  now: Date = new Date(),
): T[] {
  return sectioned && canSection(sections) ? inSections(items, sections) : inNewsParts(items, now);
}

/** The News row a `#story-<id>` address names: the row of that story (Mark X's, or the row's own id). */
export function rowOfStory<T extends { id: string; story?: { id: string } | null; news?: { markx?: { story?: string | null } | null } | null }>(
  items: readonly T[],
  hash: string,
): T | null {
  const m = /^#story-(.+)$/.exec(hash);
  if (!m) return null;
  const id = decodeURIComponent(m[1]);
  return items.find((item) => item.news?.markx?.story === id) ?? items.find((item) => item.story?.id === id) ?? null;
}
