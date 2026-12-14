import assert from 'node:assert/strict';
import { test } from 'node:test';
import { liveBar, averages, chartWindow, closedTrend, nativeLayers, timingLayers, timingObservation } from '../chart-data.js';

const forming = Object.freeze({ t: 100, end: 200, o: 12, c: 13, l: 11, h: 15, v: 200, closed: false });

test('only overlay ticks from the currently forming candle, keep observed extremes', () => {
  for (const ts of [99, 200, NaN]) assert.equal(liveBar(forming, { ts, price: 16 }), forming);
  for (const price of [-1, 0, Infinity]) assert.equal(liveBar(forming, { ts: 101, price }), forming);
  const closed = { ...forming, closed: true };
  assert.equal(liveBar(closed, { ts: 120, price: 1 }), closed);
  const fresh = liveBar(forming, { ts: 150, price: 16 });
  assert.equal(liveBar(fresh, { ts: 130, price: 10 }), fresh);
  const next = liveBar(fresh, { ts: 180, price: 10 });
  assert.equal(next.l, 10);
  assert.equal(next.h, 16);
  assert.equal(next.c, 10);
  assert.equal(next.v, 200);
  assert.equal(forming.c, 13);
});

test('moving average does not bridge missing crypto candles or use future prices', () => {
  const bars = [0,1,2,4,5].map(t => ({ t, end: t+1, c: t + 1 }));
  assert.deepEqual(averages(bars, 2), [null,1.5,2.5,null,5.5]);
  assert.deepEqual(averages(bars, 2, true), [null,1.5,2.5,null,5.5]);
});

test('zoom and paging never point outside the loaded data', () => {
  assert.deepEqual(chartWindow(120, 80, 1, 50), { start: 0, count: 80, offset: 40 });
  assert.deepEqual(chartWindow(120, 80, 2, -1), { start: 80, count: 40, offset: 0 });
  assert.equal(chartWindow(3, 80, 3, 0).count, 3);
  assert.equal(chartWindow(0, 80, 2, 100).count, 0);
});

test('trend readout uses the last closed candle, requires a continuous 66-bar window', () => {
  const bars = Array.from({length: 66}, (_, t) =>
    ({ t, end: t+1, c: 10+t, h: 11+t, l: 9+t, closed: true }));
  const trend = closedTrend(bars);
  assert.equal(trend.slope, 'up');
  assert.equal(trend.time, 66);
  assert.equal(trend.atrPct, 100 * 2 / 75);
  assert.equal(trend.spreadPct.toFixed(2), ((65.5 / 45.5 - 1) * 100).toFixed(2));
  assert.deepEqual(closedTrend([...bars, {t: 66, c: 1, closed: false}]), trend);
  assert.equal(closedTrend([...bars.slice(0, 64), {...bars[64], t: 60}, bars[65]]), null);
  assert.equal(closedTrend(bars.slice(1)), null);
  assert.equal(closedTrend(bars.map(b => ({ ...b, c: 100 - b.c, h: 100 - b.l, l: 100 - b.h }))).slope, 'down');
  assert.equal(closedTrend(bars.map(b => ({ ...b, c: 50, h: 51, l: 49 }))).slope, 'mixed');
});

test('stock sessions may span weekends but never bridge intraday holes or long suspensions', () => {
  const bar = (date, c) => {
    const t = Date.parse(date + 'Z');
    return { t, end: t + 300000, c };
  };
  const fri = bar('2026-12-11T20:55', 100);
  const mon = bar('2026-12-14T14:30', 110);
  const gap = bar('2026-12-14T15:00', 120);
  const halted = bar('2026-12-22T14:30', 130);
  assert.deepEqual(averages([fri,mon,gap,halted], 2, true), [null,105,null,null]);
  assert.deepEqual(averages([fri,mon], 2, false), [null,null]);
});

const nativePacket = () => {
  const period = 30 * 60_000;
  const bars = [1, 2, 3, 4].map(i => ({t: i * period, end: (i + 1) * period, closed: i < 4}));
  const ma = [{ t: bars[0].t, fast: 12, slow: null }, { t: bars[2].t, fast: 14, slow: 12 },
    { t: bars[3].t, fast: 15, slow: 13 }];
  const watch = { type: 'watch', t: bars[0].t, time: bars[0].end, direction: 'long', price: 12, score: 2,
    reasons: ['ABU 原版触发'] };
  const blocked = { ...watch, t: bars[1].t, time: bars[1].end, direction: 'short', type: 'blocked', score: 1,
    policyPassed: false, blockedReasons: ['主裁否决'] };
  return { profile: 'native', interval: '30m', symbol: 'ETH', market: 'perp', venue: 'okx', bars,
    native: { inScope: true, available: true, enabled: true, trained: 48, ma }, signals: [watch], diagnostics: [blocked] };
};

test('ABU overlays align by time without filling gaps or using a forming candle', () => {
  const packet = nativePacket();
  const [watch] = packet.signals, [blocked] = packet.diagnostics;
  const formingBar = packet.bars.at(-1);
  packet.signals.push(blocked, { ...watch, type: 'entry' }, { ...watch, time: watch.time + 1 },
    { ...watch, t: formingBar.t, time: formingBar.end }, { ...watch, reasons: [] });
  packet.diagnostics.push(watch, { ...blocked, policyPassed: true }, { ...blocked, blockedReasons: [] },
    { ...blocked, t: formingBar.t, time: formingBar.end });
  assert.deepEqual(nativeLayers(packet), {
    fast: [12, null, 14, null], slow: [null, null, 12, null], signals: [watch], diagnostics: [blocked],
  });
  packet.bars[0].end = watch.time = watch.t + 5 * 60_000;
  assert.deepEqual(nativeLayers(packet).signals, []);
  assert.equal(nativeLayers(packet).fast[0], null);
});

test('ABU overlays stay empty outside their source or when the worker cannot supply data', () => {
  const packet = nativePacket();
  for (const change of [{ venue: 'binance' }, { market: 'spot' }, { symbol: 'SOL' }, { interval: '5m' }]) {
    assert.throws(() => nativeLayers({ ...packet, ...change }), /范围/);
    const layers = nativeLayers({ ...packet, ...change, native: { ...packet.native, inScope: false } });
    assert.deepEqual(layers.signals, []);
    assert.deepEqual(layers.diagnostics, []);
    assert.ok([...layers.fast, ...layers.slow].every(v => v === null));
  }
  packet.native.available = false;
  assert.deepEqual(nativeLayers(packet).signals, []);
  assert.deepEqual(nativeLayers(packet).diagnostics, []);
  assert.ok(nativeLayers(packet).fast.every(v => v === null));
});

const five = 300_000;
const now = five * 10 + 60_000;
function timingPacket(direction = 'long') {
  const bars = [8, 9, 10].map(i => ({ t: i * five, end: (i + 1) * five, o: 12, c: 12, h: 13, l: 11, closed: i < 10 }));
  const plan = { direction, time: 10 * five, validUntil: 11 * five, trendEnd: 9 * five,
    price: 12, level: direction === 'long' ? 14 : 10, atr: 1, trendAtr: 2, reasons: ['趋势满足条件'] };
  return { profile: 'timing', symbol: 'ETH', venue: 'okx', market: 'perp', interval: '5m', bars,
    timing: { available: true, inScope: true, plan, note: '' },
    signals: [{ t: 8 * five, time: 8 * five, type: 'watch', price: 13, direction: 'long', reasons: ['触价'] }] };
}

test('intrabar history requires a closed interval and an observed touch, anchored to its start', () => {
  const packet = timingPacket();
  const [watch] = packet.signals;
  packet.signals.push({ ...watch, type: 'entry' }, { ...watch, type: 'exit' }, { ...watch, time: 9 * five },
    { ...watch, t: 10 * five, time: 10 * five }, { ...watch, price: 14 }, { ...watch, reasons: [] });
  assert.deepEqual(timingLayers(packet, now).signals, [watch]);
  assert.deepEqual(timingLayers(packet, watch.t + 1).signals, []);
  packet.timing.plan = null;
  assert.deepEqual(timingLayers(packet, now).signals, [watch]);
  assert.equal(timingObservation(timingLayers(packet, now), packet.bars.at(-1), null, now), null);
});

test('intrabar watches retain a single touch after price retraces, even across refreshes', () => {
  for (const direction of ['long', 'short']) {
    const packet = timingPacket(direction);
    const layers = timingLayers(packet, now);
    const bar = packet.bars.at(-1);
    const plan = packet.timing.plan;
    assert.deepEqual(timingObservation(layers, bar, null, now), { point: null, distance: 2 });
    const tick = liveBar(bar, { ts: now, price: plan.level });
    const { point, distance } = timingObservation(layers, tick, null, now);
    assert.equal(distance, 0);
    assert.deepEqual(point, { t: bar.t, time: bar.t, direction, price: plan.level, type: 'watch',
      symbol: 'ETH', reasons: plan.reasons });
    const retraced = liveBar(tick, { ts: now + 1, price: bar.c });
    assert.equal(timingObservation(layers, retraced, point, now + 1).point, point);
    assert.equal(timingObservation(timingLayers(packet, now + 2), bar, point, now + 2).point, point);
    assert.equal(timingObservation({ ...layers, symbol:'BTC' }, bar, point, now).point, null);
    const other = { ...layers, plan: { ...plan, level: direction === 'long' ? 15 : 9 } };
    assert.equal(timingObservation(other, bar, point, now).point, null);
    assert.equal(timingObservation(layers, bar, point, bar.end), null);
    assert.equal(timingObservation(layers, bar, point, bar.t - 1), null);
    assert.equal(timingObservation(layers, { ...tick, closed:true }, point, now), null);
    assert.equal(timingObservation(layers, { ...tick, t:bar.t-five }, point, now), null);
    assert.equal(timingObservation(layers, { ...tick, c:NaN }, point, now), null);
    assert.equal(timingObservation(null, bar, point, now), null);
  }
});

test('intrabar analysis rejects stale trend, malformed plans or unsupported selections', () => {
  const packet = timingPacket();
  for (const change of [{ symbol:'SOL' }, { market:'spot' }, { venue:'binance' }, { interval:'15m' }]) {
    assert.throws(() => timingLayers({ ...packet, ...change }, now), /范围/);
    const layers = timingLayers({ ...packet, ...change, timing:{...packet.timing, inScope:false} }, now);
    assert.equal(layers.available, false);
    assert.deepEqual(layers.signals, []);
    assert.equal(layers.plan, null);
  }
  for (const change of [{ trendEnd:12 * five }, { trendEnd:6 * five }, { validUntil:12 * five },
    { level:NaN }, { atr:0 }, { reasons:[] }, { direction:'neutral' }]) {
    const timing = { ...packet.timing, plan:{ ...packet.timing.plan, ...change } };
    assert.equal(timingLayers({ ...packet, timing }, now).available, false);
  }
  packet.timing.available = false;
  assert.equal(timingLayers(packet, now).plan, null);
  assert.deepEqual(timingLayers(packet, now).signals, []);
});
