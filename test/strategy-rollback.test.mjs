// A stream rolls the strategy back between ticks of a forming bar. Open
// trades carry a Set of the exit orders that already filled on them
// (`_exits_filled`, written when one leg of a split exit fills). The rollback
// must hand back a Set: a plain object made the next tick throw
// "_exits_filled?.has is not a function", which lost the stream and re-ran
// the whole history on every tick until the trade closed (Dec 2026, live
// session 62, a 50/50 take-profit script).
import { describe, it, expect, afterEach } from 'vitest';
import { streamThrough, trades, opens, pending } from './stream-harness.mjs';

const open = [];
afterEach(() => { for (const s of open.splice(0)) s?.dispose(); });

// Enters often; each trade exits in two halves (a near and a far target) with
// one stop, so most trades spend bars open with one leg already filled.
const SPLIT_EXITS = `//@version=5
strategy("split exits", overlay=true, default_qty_type=strategy.fixed, default_qty_value=2)
fast = ta.ema(close, 5)
slow = ta.ema(close, 13)
if strategy.position_size == 0 and ta.crossover(fast, slow)
    strategy.entry("L", strategy.long)
if strategy.position_size == 0 and ta.crossunder(fast, slow)
    strategy.entry("S", strategy.short)
strategy.exit("TP1 L", "L", qty_percent=50, profit=40, loss=160)
strategy.exit("TP2 L", "L", qty_percent=100, profit=400, loss=160)
strategy.exit("TP1 S", "S", qty_percent=50, profit=40, loss=160)
strategy.exit("TP2 S", "S", qty_percent=100, profit=400, loss=160)
`;

describe('strategy rollback between ticks', () => {
  it('a trade with one exit leg filled keeps streaming, same as a one-shot run', async () => {
    const r = await streamThrough(SPLIT_EXITS, { history: 1200, liveBars: 120 });
    open.push(r.stream);
    expect(r.error).toBeUndefined();
    expect(r.oneShot.ok, r.oneShot.error).toBe(true);
    // The case happened live: some closed trade ended on the near target
    // while its other half stayed open.
    const live = r.streamed.strategy.closedtrades.filter((t) => t.entry_time >= r.first.series.times.at(-1));
    expect(live.some((t) => String(t.exit_id).startsWith('TP1'))).toBe(true);
    expect(trades(r.streamed)).toEqual(trades(r.oneShot));
    expect(opens(r.streamed)).toEqual(opens(r.oneShot));
    expect(pending(r.streamed)).toEqual(pending(r.oneShot));
  });
});
