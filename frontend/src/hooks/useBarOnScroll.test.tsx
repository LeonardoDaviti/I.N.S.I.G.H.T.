// 0308: on a phone the second sticky bar hides while scrolling down and comes back on a scroll up.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';

import { barHidden, useBarOnScroll } from './useBarOnScroll';

describe('barHidden', () => {
  it('near the top it always shows; below, down hides and up shows; a small move changes nothing', () => {
    expect(barHidden(true, 400, 60)).toBe(false);
    expect(barHidden(false, 200, 260)).toBe(true);
    expect(barHidden(true, 900, 860)).toBe(false);
    expect(barHidden(true, 500, 504)).toBe(true);
    expect(barHidden(false, 500, 496)).toBe(false);
  });
});

describe('useBarOnScroll', () => {
  let y = 0;
  let frames: FrameRequestCallback[] = [];
  beforeEach(() => {
    y = 0;
    frames = [];
    vi.spyOn(window, 'scrollY', 'get').mockImplementation(() => y);
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((run) => frames.push(run));
  });
  afterEach(() => vi.restoreAllMocks());

  const scrollTo = (to: number) => act(() => {
    y = to;
    window.dispatchEvent(new Event('scroll'));
    for (const run of frames.splice(0)) run(0);
  });

  it('follows the scroll direction (a 390x844 phone reading down a long post, then back up)', () => {
    const { result } = renderHook(() => useBarOnScroll());
    expect(result.current).toBe(false);
    scrollTo(300);
    expect(result.current).toBe(true);
    scrollTo(1200);
    expect(result.current).toBe(true);
    scrollTo(1196);   // a jitter
    expect(result.current).toBe(true);
    scrollTo(1100);
    expect(result.current).toBe(false);
    scrollTo(1500);
    expect(result.current).toBe(true);
    scrollTo(40);
    expect(result.current).toBe(false);
  });
});
