// A live tick is a visual overlay. It must never write into the server's replay data.
export function liveBar(bar, quote) {
  if (!bar || bar.closed !== false || !Number.isFinite(quote?.price) || quote.price <= 0 ||
      !Number.isFinite(quote.ts) || quote.ts < bar.t || quote.ts >= bar.end ||
      quote.ts < bar.tickTime || (quote.ts === bar.tickTime && quote.price === bar.c)) return bar;
  const { price, ts } = quote;
  return { ...bar, c: price, h: Math.max(price, bar.h), l: Math.min(price, bar.l), tickTime: ts };
}

const sessionDay = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
});

// Keep the same cross-session warmup rule as the historical equity replay.
function continuous(previous, current, equity) {
  if (previous.end === current.t) return true;
  if (!equity) return false;
  const days = (Date.parse(sessionDay.format(current.t)) - Date.parse(sessionDay.format(previous.t))) / 86400000;
  return days >= 1 && days <= 7;
}

export function averages(bars, length, sessionBreaks = false) {
  let sum = 0, count = 0;
  return bars.map(({ c }, i) => {
    if (i && !continuous(bars[i - 1], bars[i], sessionBreaks)) sum = count = 0;
    sum += c;
    if (++count > length) sum -= bars[i - length].c;
    return count >= length ? sum / length : null;
  });
}

// ABU's signal timestamps and averages refer to closed 30-minute bars. Never
// reconstruct absent values from the chart's live quote or a different market.
export function nativeLayers(packet) {
  const { bars, native, symbol, venue, market, interval } = packet;
  const inScope = venue === 'okx' && market === 'perp' && ['BTC', 'ETH'].includes(symbol) && interval === '30m';
  if (packet.profile !== 'native' || native?.inScope !== inScope) {
    throw new Error('原版因子的行情范围与当前选择不符');
  }
  const available = inScope && native.available === true;
  const closed = new Map(bars.filter(b => b.closed === true && b.end - b.t === 30 * 60_000).map(b => [b.t, b.end]));
  const ma = new Map(available ? (native.ma || []).map(row => [row.t, row]) : []);
  const line = key => bars.map(b => {
    const value = closed.has(b.t) && ma.get(b.t)?.[key];
    return Number.isFinite(value) ? value : null;
  });
  const valid = s => available && closed.has(s.t) && closed.get(s.t) === s.time &&
    ['long', 'short'].includes(s.direction) && Number.isFinite(s.price) &&
    [1, 2].includes(s.score) && Array.isArray(s.reasons) && s.reasons.length;
  return {
    fast: line('fast'), slow: line('slow'),
    signals: (packet.signals || []).filter(s => valid(s) && s.type === 'watch'),
    diagnostics: (packet.diagnostics || []).filter(s => valid(s) && s.type === 'blocked' &&
      s.policyPassed === false && Array.isArray(s.blockedReasons) && s.blockedReasons.length),
  };
}

const FIVE = 5 * 60_000;
const validPrice = price => Number.isFinite(price) && price > 0;
const validWatch = item => ['long', 'short'].includes(item?.direction) &&
  Array.isArray(item.reasons) && item.reasons.length > 0 && item.reasons.every(s => typeof s === 'string' && s.length);
const hit = (bar, side, level) => side === 'long' ? bar.h >= level : bar.l <= level;

// Timing timestamps are the beginning of the interval, never an inferred tick time.
export function timingLayers(packet, now) {
  const { timing, symbol, venue, market, interval, bars } = packet;
  const inScope = venue === 'okx' && market === 'perp' && ['BTC','ETH'].includes(symbol) && interval === '5m';
  if (packet.profile !== 'timing' || timing?.inScope !== inScope) {
    throw new Error('盘中研究的行情范围与当前选择不符');
  }
  const unavailable = { available: false, plan: null, signals: [], note: timing.note };
  if (!inScope || timing.available !== true) return unavailable;
  const closed = new Map(bars.filter(b => b.closed === true && b.end <= now && b.t % FIVE === 0 &&
    b.end - b.t === FIVE).map(b => [b.t, b]));
  const signals = (packet.signals || []).filter(s => s?.type === 'watch' && s.t === s.time && closed.has(s.t) &&
    validPrice(s.price) && validWatch(s) && hit(closed.get(s.t), s.direction, s.price));
  const plan = timing.plan;
  if (plan && (!validWatch(plan) || !validPrice(plan.level) || !validPrice(plan.price) ||
      !validPrice(plan.atr) || !validPrice(plan.trendAtr) || plan.time % FIVE !== 0 ||
      plan.validUntil !== plan.time + FIVE || plan.trendEnd !== plan.time - plan.time % (3 * FIVE))) {
    return { ...unavailable, note: '触价条件或趋势时间无效。' };
  }
  return { symbol, available: true, plan, signals, note: timing.note };
}

// Keep one observation for this plan across price retracements and full candle refreshes.
export function timingObservation(layers, bar, previous, now) {
  const plan = layers?.plan;
  if (!layers?.available || !plan || !Number.isFinite(now) || now < plan.time || now >= plan.validUntil ||
      bar?.closed !== false || bar.t !== plan.time || bar.end !== plan.validUntil ||
      ![bar.h, bar.l, bar.c].every(validPrice) || bar.c < bar.l || bar.c > bar.h) return null;
  const { direction, level, time, reasons } = plan;
  const retained = previous?.symbol === layers.symbol && previous.t === time &&
    previous.direction === direction && previous.price === level;
  const point = retained ? previous : hit(bar, direction, level)
    ? { type: 'watch', symbol: layers.symbol, t: time, time, direction, price: level, reasons }
    : null;
  return { point, distance: Math.abs(bar.c - level) };
}

export function chartWindow(total, base, zoom, fromEnd) {
  const count = Math.min(total, Math.max(14, Math.round(base / zoom)));
  const offset = Math.min(Math.max(0, fromEnd), total - count);
  return { start: total - count - offset, count, offset };
}

// Descriptive context shared by all instruments. Independent of the signal and order gates.
export function closedTrend(bars, sessionBreaks = false) {
  const sample = bars.filter(b => b.closed === true).slice(-66);
  if (sample.length < 66 || sample.some((b, i) => i && !continuous(sample[i - 1], b, sessionBreaks))) return null;
  const mean = rows => rows.reduce((sum, b) => sum + b.c, 0) / rows.length;
  const fast = mean(sample.slice(-20)), slow = mean(sample.slice(-60)), prior = mean(sample.slice(0, 60));
  const latest = sample.at(-1);
  let range = 0;
  for (let i = 52; i < sample.length; i++) {
    const prev = sample[i - 1].c;
    range += Math.max(sample[i].h, prev) - Math.min(sample[i].l, prev);
  }
  return {
    time: latest.end,
    slope: fast > slow && slow > prior ? 'up' : fast < slow && slow < prior ? 'down' : 'mixed',
    spreadPct: 100 * (fast / slow - 1),
    atrPct: 100 * (range / 14) / latest.c,
    slowPct: 100 * (slow / prior - 1),
  };
}
