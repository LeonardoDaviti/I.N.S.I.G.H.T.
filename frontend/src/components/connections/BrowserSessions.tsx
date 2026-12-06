import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { BrowserPace, BrowserSessionRow, BrowserSessionsView } from '../../services/api';
import { useApi } from '../../services/ApiContext';
import { Button, Field, Input, StatusGlyph } from '../ui';
import { errorMessage } from '../../lib/apiError';

export const BROWSER_KEY = ['browser-sessions'] as const;

/** "Reddit: logged in as …" / "log in again", with the cookie's days left. */
export function sessionLine(row: BrowserSessionRow): string {
  if (!row.logged_in) return `${row.label}: log in again`;
  const who = row.account ? `logged in as ${row.account}` : 'logged in';
  const days = row.cookie_days_left != null ? ` · cookie ${Math.floor(row.cookie_days_left)} days left` : '';
  return `${row.label}: ${who}${days}`;
}

/** "This hour: 9 actions, 8 left" / "This hour's share is read: next from 14:00" (0303: the day's budget is spread
 *  over its hours, so the site is read all day instead of until the budget runs out in the morning). */
export function hourLine(row: BrowserSessionRow): string | null {
  const hour = row.hour;
  if (!hour) return null;
  if (hour.left > 0) return `This hour: ${hour.actions} actions, ${hour.left} left · the day is read hour by hour`;
  const next = new Date(hour.next_at * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  return `This hour's share is read: next from ${next} · the day is read hour by hour`;
}

function when(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

function SiteRow({ row }: { row: BrowserSessionRow }) {
  const api = useApi();
  const queryClient = useQueryClient();
  const [address, setAddress] = useState('');
  const keep = (next: BrowserSessionRow) => queryClient.setQueryData<BrowserSessionsView>([...BROWSER_KEY], (current) => (
    current ? { ...current, sites: current.sites.map((s) => (s.site === next.site ? { ...next, hour: next.hour ?? s.hour } : s)) } : current
  ));
  const act = useMutation({
    mutationFn: (action: 'check' | 'login/start' | 'login/end' | 'logout') => api.browserSessionAction(row.site, action),
    onSuccess: keep,
  });
  const [opened, setOpened] = useState<BrowserSessionRow['opened']>(undefined);
  const paste = useMutation({
    mutationFn: () => api.browserLoginOpen(row.site, address),
    onSuccess: (next) => { keep(next); setAddress(''); setOpened(next.opened); },
  });
  const error = act.error ?? paste.error;
  const pasteId = `browser-paste-${row.site}`;
  return (
    <li className="border-b border-line py-3 last:border-b-0" data-site={row.site}>
      <div className="flex min-w-0 items-start gap-3 px-1">
        <span className="min-w-0 flex-1">
          <span className="block text-[0.9375rem] font-semibold text-fg">{sessionLine(row)}</span>
          {row.last_error && !row.logged_in ? (
            <span className="block text-[0.75rem] text-fg-2">Last: {row.last_error}</span>
          ) : null}
          {row.paused_until ? (
            <span className="block text-[0.75rem] text-fg-2">
              Paused until {when(row.paused_until)}{row.pause_reason ? ` (${row.pause_reason})` : ''}
            </span>
          ) : null}
          {row.logged_in && !row.paused_until && hourLine(row) ? (
            <span className="block text-[0.75rem] text-fg-2">{hourLine(row)}</span>
          ) : null}
        </span>
        <span className="shrink-0 pt-0.5">
          <StatusGlyph status={row.logged_in ? 'ok' : 'unavailable'} label={row.logged_in ? 'logged in' : 'logged out'} />
        </span>
      </div>
      <div className="mt-3 flex flex-wrap gap-2 pl-1">
        {row.login.open ? (
          <Button size="sm" variant="secondary" onClick={() => act.mutate('login/end')} disabled={act.isPending}>Done</Button>
        ) : (
          <Button size="sm" variant="secondary" onClick={() => act.mutate('login/start')} disabled={act.isPending}>
            {row.logged_in ? 'log in again' : 'log in'}
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={() => act.mutate('check')} disabled={act.isPending}>check now</Button>
        {row.logged_in ? (
          <Button size="sm" variant="ghost" onClick={() => act.mutate('logout')} disabled={act.isPending}>log out</Button>
        ) : null}
      </div>
      {row.login.open && row.login.vnc ? (
        <div className="mt-3 space-y-3 pl-1">
          <p className="text-[0.8125rem] text-fg-2">
            Log in in the window below: your password goes to {row.label} only, never to INSIGHT. For an email link,
            paste it below. The window closes by itself{row.login.until ? ` at ${when(row.login.until)}` : ''}.
          </p>
          <iframe title={`${row.label} login window`} src={row.login.vnc} className="h-[28rem] w-full rounded-sm border border-line" />
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); paste.mutate(); }}>
            <Field label="Magic link or address" htmlFor={pasteId} className="min-w-0 flex-1">
              <Input id={pasteId} value={address} onChange={(e) => setAddress(e.target.value)} placeholder="https://" />
            </Field>
            <Button size="sm" type="submit" disabled={!address.trim() || paste.isPending}>open</Button>
          </form>
          {opened ? (
            <p className="text-[0.8125rem] text-fg-2 [overflow-wrap:anywhere]" aria-live="polite">
              {opened.logged_in ? `${row.label}: logged in.` : `${row.label}: still logged out.`}{' '}
              The window shows &ldquo;{opened.title || 'a page with no title'}&rdquo;{opened.path ? ` (${opened.path})` : ''}
              {opened.logged_in ? '' : ': the link may have expired, or a button is waiting in the window.'}
            </p>
          ) : null}
        </div>
      ) : null}
      {error ? (
        <p className="mt-2 pl-1 text-[0.8125rem] text-fg [overflow-wrap:anywhere]">
          <span aria-hidden="true" className="mr-1 font-semibold">×</span>{errorMessage(error)}
        </p>
      ) : null}
    </li>
  );
}

/** "Your Reddit feed": the home feed read twice a day into one source (its posts kept when stopped). */
function FeedToggle({ view }: { view: BrowserSessionsView }) {
  const api = useApi();
  const queryClient = useQueryClient();
  const on = Boolean(view.feed?.enabled);
  const toggle = useMutation({
    mutationFn: () => api.setBrowserFeed('reddit', !on),
    onSuccess: (next) => queryClient.setQueryData<BrowserSessionsView>([...BROWSER_KEY], (current) => (
      current ? { ...current, feed: next.feed } : current)),
  });
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 pl-1">
      <span className="text-[0.8125rem] text-fg-2">
        {on ? 'Your Reddit feed is read twice a day.' : 'Your Reddit home feed is not read.'}
      </span>
      <Button size="sm" variant="ghost" onClick={() => toggle.mutate()} disabled={toggle.isPending}>
        {on ? 'stop reading my feed' : 'read my home feed'}
      </Button>
      {toggle.isError ? <span className="text-[0.8125rem] text-fg">× {errorMessage(toggle.error)}</span> : null}
    </div>
  );
}

function PaceForm({ pace }: { pace: BrowserPace }) {
  const api = useApi();
  const queryClient = useQueryClient();
  const [budget, setBudget] = useState(String(pace.budget));
  const [gapMin, setGapMin] = useState(String(pace.gap_min));
  const [gapMax, setGapMax] = useState(String(pace.gap_max));
  const save = useMutation({
    mutationFn: () => api.setBrowserPace({ budget: Number(budget), gap_min: Number(gapMin), gap_max: Number(gapMax) }),
    onSuccess: (next) => {
      queryClient.setQueryData<BrowserSessionsView>([...BROWSER_KEY], (current) => (current ? { ...current, pace: next } : current));
      setBudget(String(next.budget)); setGapMin(String(next.gap_min)); setGapMax(String(next.gap_max));
    },
  });
  return (
    <form className="mt-3 flex flex-wrap items-end gap-3 pl-1" aria-label="Pace" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Field label="Actions a day, per site" htmlFor="browser-budget" hint="Spread evenly over the hours of the day. At most 2,000.">
        <Input id="browser-budget" inputMode="numeric" value={budget} onChange={(e) => setBudget(e.target.value)} className="w-28" />
      </Field>
      <Field label="Seconds between actions" htmlFor="browser-gap-min" hint="Never under 3.">
        <span className="flex items-center gap-1.5">
          <Input id="browser-gap-min" aria-label="at least" inputMode="decimal" value={gapMin} onChange={(e) => setGapMin(e.target.value)} className="w-20" />
          <span className="text-fg-3">to</span>
          <Input id="browser-gap-max" aria-label="at most" inputMode="decimal" value={gapMax} onChange={(e) => setGapMax(e.target.value)} className="w-20" />
        </span>
      </Field>
      <Button size="sm" type="submit" variant="secondary" disabled={save.isPending}>save pace</Button>
      {save.isError ? <p className="basis-full text-[0.8125rem] text-fg">× {errorMessage(save.error)}</p> : null}
    </form>
  );
}

/** Sources → Connections → Browser sessions (0293): each site INSIGHT reads with your own login, logging in through
 *  a window embedded here (only while logging in), and the browser's pace. Hidden while the browser service is off. */
export default function BrowserSessions() {
  const api = useApi();
  const view = useQuery({ queryKey: [...BROWSER_KEY], queryFn: () => api.getBrowserSessions(), retry: false, staleTime: 15_000 });
  if (!view.isSuccess) return null;
  const data = view.data;
  const today = data.today;
  return (
    <section aria-label="Browser sessions" className="mt-6 border-t border-line pt-4" data-provider="browser">
      <div className="px-1">
        <span className="block text-[0.9375rem] font-semibold text-fg">Browser sessions</span>
        <span className="block text-[0.8125rem] text-fg-2">
          Sites INSIGHT reads with your own login, at a reader&rsquo;s pace.
          {today ? ` Today: ${today.actions ?? 0} actions, ${today.requests ?? 0} requests.` : ''}
        </span>
        {data.service_error ? <span className="block text-[0.75rem] text-fg">× {data.service_error}</span> : null}
      </div>
      <ul className="mt-2">
        {data.sites.map((row) => <SiteRow key={row.site} row={row} />)}
      </ul>
      <FeedToggle view={data} />
      <PaceForm key={`${data.pace.budget}-${data.pace.gap_min}-${data.pace.gap_max}`} pace={data.pace} />
    </section>
  );
}
