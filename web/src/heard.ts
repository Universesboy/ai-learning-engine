/**
 * The stretches of an episode that were really played: the time moved on, and no faster than the clock allows at the
 * playing speed. A jump (the bar, ±15/30 s, a tap on a subtitle, the lock screen) moves the time without the clock, so it
 * adds nothing. A phone that wakes the page only now and then while the sound goes on still counts: the clock ran too.
 */
export class Heard {
  /** every stretch since this player opened; sent whole each time, so a save that got lost loses nothing */
  readonly ranges: [number, number][] = []
  private at: number | null = null
  private clock = 0
  private readonly now: () => number
  constructor(now: () => number = Date.now) { this.now = now }

  /** The time is t now, wherever it came from: a seek, a pause, a start. */
  anchor(t: number) { this.at = t; this.clock = this.now() }

  /** The time is t while playing at `rate`: what passed since the last look was heard, unless it was a jump. */
  tick(t: number, rate = 1) {
    const from = this.at, passed = ((this.now() - this.clock) / 1000) * (rate || 1)
    this.anchor(t)
    if (from == null || t <= from || t - from > passed + 1) return
    const last = this.ranges[this.ranges.length - 1]
    if (last && from <= last[1] + 0.01 && from >= last[0]) last[1] = Math.max(last[1], t)
    else this.ranges.push([from, t])
  }

  /** For the server, to a tenth of a second. */
  report(): [number, number][] {
    return this.ranges.map(([a, b]) => [Math.round(a * 10) / 10, Math.round(b * 10) / 10])
  }
}

export const HEARD_EVENT = 'episode-heard'
/** The server says with every save whether the episode is over the line: its page then fetches what comes next, once. */
export function announceHeard(episodeId: number, saved: { heard?: boolean } | undefined) {
  if (saved?.heard) window.dispatchEvent(new CustomEvent(HEARD_EVENT, { detail: episodeId }))
}
