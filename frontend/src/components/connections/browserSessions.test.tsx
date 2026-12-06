import { describe, expect, it, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import ConnectionsPanel from './ConnectionsPanel';
import { hourLine, sessionLine } from './BrowserSessions';
import { credentials, substackView } from './fixtures';
import { makeFakeApi } from '../../test/fakeApi';
import { renderWithProviders } from '../../test/render';
import { ApiError } from '../../lib/apiError';
import type { Api, BrowserSessionRow, BrowserSessionsView } from '../../services/api';

const ROW: BrowserSessionRow = {
  site: 'reddit', label: 'Reddit', logged_in: true, account: 'test_reader', checked_at: '2026-11-29T12:00:00Z',
  cookie_days_left: 180.6, last_error: null, paused_until: null, pause_reason: null,
  login: { open: false, until: null, vnc: null },
};
const VIEW: BrowserSessionsView = {
  sites: [ROW], pace: { gap_min: 3, gap_max: 5, budget: 300 },
  today: { actions: 12, requests: 140 }, service_error: null,
};

function setup(methods: Partial<Record<keyof Api, unknown>>) {
  return renderWithProviders(<ConnectionsPanel />, {
    api: makeFakeApi({ getCredentials: vi.fn().mockResolvedValue(credentials(substackView())),
      getMarkxToken: vi.fn().mockRejectedValue(new ApiError(404, 'Not Found')), ...methods }),
  });
}

describe('Connections → Browser sessions (issue 0293)', () => {
  it('says who is logged in and for how long', () => {
    expect(sessionLine(ROW)).toBe('Reddit: logged in as test_reader · cookie 180 days left');
    expect(sessionLine({ ...ROW, logged_in: false })).toBe('Reddit: log in again');
  });

  it("says the hour's share (0303: the day read hour by hour)", async () => {
    const hour = { allowance: 13, actions: 9, carry: 4, left: 8, next_at: 1796086800 };
    expect(hourLine({ ...ROW, hour })).toBe('This hour: 9 actions, 8 left · the day is read hour by hour');
    expect(hourLine({ ...ROW, hour: { ...hour, left: 0 } })).toMatch(/^This hour's share is read: next from /);
    expect(hourLine(ROW)).toBeNull();
    setup({ getBrowserSessions: vi.fn().mockResolvedValue({ ...VIEW, sites: [{ ...ROW, hour }] }) });
    const region = await screen.findByRole('region', { name: 'Browser sessions' });
    expect(within(region).getByText(/This hour: 9 actions, 8 left/)).toBeInTheDocument();
  });

  it('is hidden while the browser service is off (the route answers 404)', async () => {
    const getBrowserSessions = vi.fn().mockRejectedValue(new ApiError(404, 'Not Found'));
    setup({ getBrowserSessions });
    await screen.findByText('Substack');
    await waitFor(() => expect(getBrowserSessions).toHaveBeenCalled());
    expect(screen.queryByText('Browser sessions')).not.toBeInTheDocument();
  });

  it('logs in through the embedded window and a pasted link, then logs out', async () => {
    const open = { ...ROW, logged_in: false, account: null, login: { open: true, until: '2026-11-29T12:15:00Z', vnc: '/api/browser/vnc/tok/vnc.html?path=api/browser/vnc/tok/websockify' } };
    const browserSessionAction = vi.fn().mockImplementation((_site: string, action: string) => Promise.resolve(
      action === 'login/start' ? open : action === 'logout' ? { ...ROW, logged_in: false, account: null } : ROW));
    const browserLoginOpen = vi.fn().mockResolvedValue({ ...ROW, login: open.login });
    setup({ getBrowserSessions: vi.fn().mockResolvedValue({ ...VIEW, sites: [{ ...ROW, logged_in: false, account: null, last_error: 'logged out' }] }),
      browserSessionAction, browserLoginOpen });
    const region = await screen.findByRole('region', { name: 'Browser sessions' });
    expect(within(region).getByText('Reddit: log in again')).toBeInTheDocument();
    expect(within(region).getByText('Last: logged out')).toBeInTheDocument();
    await userEvent.click(within(region).getByRole('button', { name: 'log in' }));
    const frame = await within(region).findByTitle('Reddit login window');
    expect(frame).toHaveAttribute('src', open.login.vnc);
    await userEvent.type(within(region).getByLabelText('Magic link or address'), 'https://www.reddit.com/magic?t=synthetic');
    await userEvent.click(within(region).getByRole('button', { name: 'open' }));
    expect(browserLoginOpen).toHaveBeenCalledWith('reddit', 'https://www.reddit.com/magic?t=synthetic');
    expect(await within(region).findByText('Reddit: logged in as test_reader · cookie 180 days left')).toBeInTheDocument();
    await userEvent.click(within(region).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(browserSessionAction).toHaveBeenCalledWith('reddit', 'login/end'));
    await userEvent.click(await within(region).findByRole('button', { name: 'log out' }));
    expect(await within(region).findByText('Reddit: log in again')).toBeInTheDocument();
  });

  it('reads the home feed into one source, and stops', async () => {
    const setBrowserFeed = vi.fn().mockResolvedValueOnce({ feed: { id: 'f1', enabled: true } })
      .mockResolvedValueOnce({ feed: { id: 'f1', enabled: false } });
    setup({ getBrowserSessions: vi.fn().mockResolvedValue({ ...VIEW, feed: null }), setBrowserFeed });
    const region = await screen.findByRole('region', { name: 'Browser sessions' });
    expect(within(region).getByText('Your Reddit home feed is not read.')).toBeInTheDocument();
    await userEvent.click(within(region).getByRole('button', { name: 'read my home feed' }));
    expect(setBrowserFeed).toHaveBeenCalledWith('reddit', true);
    expect(await within(region).findByText('Your Reddit feed is read twice a day.')).toBeInTheDocument();
    await userEvent.click(within(region).getByRole('button', { name: 'stop reading my feed' }));
    expect(setBrowserFeed).toHaveBeenLastCalledWith('reddit', false);
  });

  it('says what the site showed after a pasted link', async () => {
    const open = { ...ROW, logged_in: false, account: null, login: { open: true, until: null, vnc: '/api/browser/vnc/tok/vnc.html' } };
    const browserLoginOpen = vi.fn().mockResolvedValue({ ...open, opened: { title: 'Reddit - link expired', path: '/account/magic', logged_in: false } });
    setup({ getBrowserSessions: vi.fn().mockResolvedValue({ ...VIEW, sites: [open] }), browserLoginOpen });
    const region = await screen.findByRole('region', { name: 'Browser sessions' });
    await userEvent.type(within(region).getByLabelText('Magic link or address'), 'https://www.reddit.com/account/magic?t=x');
    await userEvent.click(within(region).getByRole('button', { name: 'open' }));
    expect(await within(region).findByText(/Reddit: still logged out\. The window shows “Reddit - link expired” \(\/account\/magic\)/))
      .toBeInTheDocument();
  });

  it('saves the pace the API bounded', async () => {
    const setBrowserPace = vi.fn().mockResolvedValue({ gap_min: 3, gap_max: 4, budget: 2000 });
    setup({ getBrowserSessions: vi.fn().mockResolvedValue(VIEW), setBrowserPace });
    const region = await screen.findByRole('region', { name: 'Browser sessions' });
    expect(within(region).getByText(/Today: 12 actions, 140 requests/)).toBeInTheDocument();
    const budget = within(region).getByLabelText('Actions a day, per site');
    await userEvent.clear(budget);
    await userEvent.type(budget, '99999');
    await userEvent.clear(within(region).getByLabelText('at least'));
    await userEvent.type(within(region).getByLabelText('at least'), '1');
    await userEvent.click(within(region).getByRole('button', { name: 'save pace' }));
    expect(setBrowserPace).toHaveBeenCalledWith({ budget: 99999, gap_min: 1, gap_max: 5 });
    await waitFor(() => expect(within(region).getByLabelText('Actions a day, per site')).toHaveValue('2000'));
  });
});
