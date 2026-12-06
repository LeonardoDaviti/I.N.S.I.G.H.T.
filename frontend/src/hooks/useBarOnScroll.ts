import { useEffect, useRef, useState } from 'react';

/** Near the top of the page the bar always shows; below, a move of more than STEP px down hides it, up shows it. */
const TOP = 96;
const STEP = 8;

/** Whether the second sticky bar is hidden after the page scrolled from `from` to `to` (0308). */
export function barHidden(hidden: boolean, from: number, to: number): boolean {
  if (to <= TOP) return false;
  if (to - from > STEP) return true;
  if (from - to > STEP) return false;
  return hidden;
}

/** The class that slides a phone's second sticky bar (the post page's band, a feed's title row) up under the top bar
 *  while hidden. Only below `sm`: a wider screen has room for both. Keyboard focus inside (focus-visible) brings it
 *  back; a tapped button keeping focus does not pin it. */
export const BAR_HIDDEN = 'max-sm:-translate-y-full max-sm:has-[:focus-visible]:translate-y-0';
export const BAR_MOTION = 'transition-transform duration-200 ease-out motion-reduce:transition-none';

/**
 * 0308: on a phone, two always-on sticky bars covered about 100 px of the text. The second one hides while the reader
 * scrolls down and comes back on the first scroll up (as a mobile browser's own address bar does).
 */
export function useBarOnScroll(): boolean {
  const [hidden, setHidden] = useState(false);
  const last = useRef(0);
  useEffect(() => {
    last.current = window.scrollY;
    let frame = 0;
    const onScroll = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        const y = window.scrollY;
        const from = last.current;   // read now: the state updater may run after `last` moves on
        setHidden((was) => barHidden(was, from, y));
        // a small move is not a direction yet: it adds up until it passes STEP
        if (Math.abs(y - last.current) > STEP || y <= TOP) last.current = y;
      });
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      window.removeEventListener('scroll', onScroll);
      if (frame) window.cancelAnimationFrame(frame);
    };
  }, []);
  return hidden;
}
