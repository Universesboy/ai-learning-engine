// What counts as heard (src/heard.ts). Run with `npm test`; also runs after `npm run typecheck`.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { Heard } from '../src/heard.ts'

function player() {
  let ms = 1_000_000
  const heard = new Heard(() => ms)
  let t = 0
  return {
    heard,
    /** plays `sec` seconds of the episode at `rate`, reporting every `every` seconds of the clock */
    play(sec: number, rate = 1, every = 0.25) {
      heard.anchor(t)
      for (const end = t + sec; t < end - 1e-9;) { const step = Math.min(every * rate, end - t); t += step; ms += (step / rate) * 1000; heard.tick(t, rate) }
    },
    wait(sec: number) { ms += sec * 1000 },
    /** what the player does on the `seeking` event */
    drag(to: number) { t = to; heard.anchor(t) },
    /** a jump nobody announced (a YouTube embed): the next report is simply somewhere else */
    leap(to: number, rate = 1) { ms += 250; t = to; heard.tick(t, rate) },
    total: () => heard.ranges.reduce((s, [a, b]) => s + b - a, 0),
  }
}

test('playing straight on is one stretch', () => {
  const p = player(); p.play(480)
  assert.deepEqual(p.heard.report(), [[0, 480]])
})
test('dragging the bar to 90% adds nothing', () => {
  const p = player(); p.play(5); p.drag(540); p.play(5)
  assert.deepEqual(p.heard.report(), [[0, 5], [540, 545]])
  const q = player(); q.play(5); q.leap(540); q.play(5)
  assert.deepEqual(q.heard.report(), [[0, 5], [540, 545]])
})
test('a drag while paused adds nothing, however long the pause', () => {
  const p = player(); p.play(5); p.wait(600); p.drag(300); p.play(5)
  assert.equal(Math.round(p.total()), 10)
})
test('tapping +30 s through the whole episode adds nearly nothing', () => {
  const p = player()
  for (let i = 0; i < 20; i++) { p.play(1); p.drag(30 * (i + 1)) }
  assert.equal(Math.round(p.total()), 20)
})
test('double speed counts in episode time', () => {
  const p = player(); p.play(600, 2)
  assert.deepEqual(p.heard.report(), [[0, 600]])
})
test('a locked phone that reports once a minute still counts', () => {
  const p = player(); p.play(600, 1.5, 60)
  assert.deepEqual(p.heard.report(), [[0, 600]])
})
test('going back and playing again does not count twice on one stretch', () => {
  const p = player(); p.play(60); p.drag(30); p.play(60)
  assert.deepEqual(p.heard.report(), [[0, 90]])
})
