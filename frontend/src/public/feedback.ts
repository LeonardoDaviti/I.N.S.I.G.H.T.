// Showcase (0284): the public build's one write. The feedback form posts plain text to the Worker's /feedback (stored
// in D1). Kept in this file alone: scripts/public-bundle-check.mjs allows exactly this POST and no other.
export const FEEDBACK_MAX = 2000

export async function sendFeedback(text: string, page: string): Promise<boolean> {
  const body = text.trim().slice(0, FEEDBACK_MAX)
  if (!body) return false
  try {
    const r = await fetch('/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: body, page }),
    })
    return r.ok
  } catch {
    return false
  }
}
