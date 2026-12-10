import { startFeed } from './feed.js';
import { renderTicket } from './paper.js';
import { renderLive, exchangeLink } from './live.js';

const minute = 60_000;
const money = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const hourMinute = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const byId = id => document.getElementById(id);
const cards = [...document.querySelectorAll('[data-symbol]')];
const marketButtons = [...document.querySelectorAll('[data-market]')];
const rangeButtons = [...document.querySelectorAll('[data-minutes]')];
let started = Date.now();
let market = 'spot';
let symbol = 'BTC';
let minutes = 60;
let snapshot = {};
let hover = null;
let mode = 'live';
let source;
let feedGeneration = 0, unsubscribe, pendingFrame = false;
const sourceNames = { gate: 'Gate', okx: 'OKX', binance: 'Binance' };

function validPrice(value) {
  return Number.isFinite(value) && value > 0;
}

function quoteState(quote, now) {
  if (!validPrice(quote?.price) || !Number.isFinite(quote.ts) || quote.ts <= 0) return 'missing';
  return now - quote.ts > minute || quote.ts > now + minute ? 'stale' : 'live';
}

function series(quote, start, end) {
  return (quote?.points ?? []).filter(([t, price]) =>
    Number.isFinite(t) && t >= start && t <= end && validPrice(price)
  );
}

function prepareCanvas(canvas) {
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (!w || !h) return null;
  const ratio = window.devicePixelRatio || 1;
  const pixelWidth = Math.round(w * ratio);
  const pixelHeight = Math.round(h * ratio);
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth;
    canvas.height = pixelHeight;
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

function drawSegments(ctx, points, x, y, color, fillBase) {
  const segments = [];
  for (const point of points) {
    const last = segments[segments.length - 1];
    if (!last || point[0] - last[last.length - 1][0] > 1.5 * minute) segments.push([point]);
    else last.push(point);
  }
  for (const group of segments) {
    const [[firstT, firstPrice]] = group;
    const [lastT] = group[group.length - 1];
    ctx.beginPath();
    ctx.moveTo(x(firstT), y(firstPrice));
    for (const [t, p] of group.slice(1)) ctx.lineTo(x(t), y(p));
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.stroke();
    if (group.length === 1) {
      ctx.beginPath();
      ctx.arc(x(firstT), y(firstPrice), 2.3, 0, 2 * Math.PI);
      ctx.fillStyle = color;
      ctx.fill();
    } else if (fillBase !== undefined) {
      ctx.lineTo(x(lastT), fillBase);
      ctx.lineTo(x(firstT), fillBase);
      ctx.closePath();
      const fill = ctx.createLinearGradient(0, 0, 0, fillBase);
      fill.addColorStop(0, color + '28');
      fill.addColorStop(1, color + '03');
      ctx.fillStyle = fill;
      ctx.fill();
    }
  }
}

function trendColor(points) {
  return points.length && points[points.length - 1][1] < points[0][1] ? '#ba5354' : '#24835b';
}

function drawSpark(canvas, points, start, end) {
  const dims = prepareCanvas(canvas);
  if (!dims || !points.length) return;
  const { ctx, w, h } = dims;
  const prices = points.map(p => p[1]);
  const min = Math.min(...prices);
  const span = Math.max(...prices) - min;
  const y = p => span ? h - 3 - (p - min) / span * (h - 6) : h / 2;
  drawSegments(ctx, points, t => 2 + (t - start) / (end - start) * (w - 4), y, trendColor(points));
}

function renderCard(card, now) {
  const quote = snapshot[market]?.[card.dataset.symbol];
  const state = quoteState(quote, now);
  card.setAttribute('aria-pressed', String(symbol === card.dataset.symbol));
  card.querySelector('.card-price').textContent = validPrice(quote?.price) ? money.format(quote.price) : '—';
  const badge = card.querySelector('.change');
  const change = validPrice(quote?.price) && validPrice(quote.open) ? (quote.price / quote.open - 1) * 100 : NaN;
  badge.textContent = Number.isFinite(change) ? (change > 0 ? '+' : '') + change.toFixed(2) + '%' : '—';
  badge.className = 'change' + (change > 0 ? ' positive' : change < 0 ? ' negative' : '');
  const freshness = card.querySelector('.freshness');
  freshness.dataset.stale = String(state === 'stale');
  freshness.textContent = state === 'missing' ? '等待报价' : (state === 'stale' ? '延迟 ' : '更新 ') + clock.format(quote.ts);
  const start = now - 60 * minute;
  drawSpark(card.querySelector('.spark'), series(quote, start, now), start, now);
}

function drawChart(now = Date.now()) {
  const dims = prepareCanvas(byId('chart'));
  if (!dims) return;
  const { ctx, w, h } = dims;
  const start = now - minutes * minute;
  const points = series(snapshot[market]?.[symbol], start, now);
  const prices = points.map(p => p[1]);
  const low = Math.min(...prices);
  const high = Math.max(...prices);
  byId('low').textContent = prices.length ? money.format(low) : '—';
  byId('high').textContent = prices.length ? money.format(high) : '—';
  const empty = byId('empty-chart');
  empty.hidden = Boolean(prices.length);
  empty.textContent = now - started > 20_000 ? '此时段暂无分钟行情' : '等待分钟行情';

  ctx.font = '11px "SFMono-Regular", Consolas, monospace';
  const left = 4, top = 12, bottom = h - 25;
  const right = w - Math.max(54, prices.length ? ctx.measureText(money.format(high)).width + 13 : 60);
  const pad = prices.length ? Math.max((high - low) * .12, high * .00005, .015) : 1;
  const min = prices.length ? low - pad : 0;
  const max = prices.length ? high + pad : 1;
  const x = t => left + (t - start) / (now - start) * (right - left);
  const y = p => bottom - (p - min) / (max - min) * (bottom - top);
  for (let i = 0; i <= 4; i++) {
    const yy = top + i * (bottom - top) / 4;
    ctx.strokeStyle = '#e6ece7';
    ctx.beginPath(); ctx.moveTo(left, yy); ctx.lineTo(right, yy); ctx.stroke();
    if (prices.length) {
      ctx.textAlign = 'left'; ctx.fillStyle = '#687a71';
      ctx.fillText(money.format(max - i * (max - min) / 4), right + 8, yy + 4);
    }
  }
  for (let i = 0; i <= 3; i++) {
    const t = start + i * (now - start) / 3;
    ctx.textAlign = i === 0 ? 'left' : i === 3 ? 'right' : 'center';
    ctx.fillStyle = '#687a71';
    ctx.fillText(hourMinute.format(t), x(t), h - 6);
  }
  drawSegments(ctx, points, x, y, trendColor(points), bottom);
  const tip = byId('chart-tip');
  tip.hidden = true;
  if (hover === null || !points.length || hover < left || hover > right) return;
  let nearest = points[0];
  for (const p of points) if (Math.abs(x(p[0]) - hover) < Math.abs(x(nearest[0]) - hover)) nearest = p;
  const [time, price] = nearest;
  if (Math.abs(x(time) - hover) > (right - left) / minutes) return;
  ctx.beginPath(); ctx.arc(x(time), y(price), 4, 0, Math.PI * 2); ctx.fillStyle = '#184f3a'; ctx.fill();
  tip.textContent = hourMinute.format(time) + ' · ' + money.format(price);
  tip.hidden = false;
  tip.style.left = Math.max(0, Math.min(w - tip.offsetWidth, x(time) - tip.offsetWidth / 2)) + 'px';
  tip.style.top = Math.max(0, y(price) - tip.offsetHeight - 8) + 'px';
}

function render() {
  const now = Date.now();
  for (const card of cards) renderCard(card, now);
  byId('clock').textContent = clock.format(now);
  const quote = snapshot[market]?.[symbol];
  const state = quoteState(quote, now);
  byId('chart-title').textContent = symbol + ' / USDT';
  byId('chart-type').textContent = (market === 'spot' ? '现货' : '永续合约') + '走势 · 分钟收盘价';
  byId('chart-price').textContent = validPrice(quote?.price) ? money.format(quote.price) : '—';
  byId('updated').textContent = state !== 'missing' ? clock.format(quote.ts) : '—';
  const status = byId('status');
  status.dataset.state = state;
  const statusText = sourceNames[source] + ' ' + (state === 'live' ? '行情实时更新' : state === 'stale' ? '报价延迟' :
    now - started > 20_000 ? '行情暂未连接' : '行情连接中');
  if (status.textContent !== statusText) status.textContent = statusText;
  byId('trade-link').href = exchangeLink(source, symbol, market);
  byId('trade-link').textContent = '前往 ' + sourceNames[source] + ' 交易 ↗';
  byId('source-name').textContent = sourceNames[source];
  for (const button of marketButtons) button.setAttribute('aria-pressed', String(button.dataset.market === market));
  for (const button of rangeButtons) button.setAttribute('aria-pressed', String(Number(button.dataset.minutes) === minutes));
  drawChart(now);
  const selection = { market, symbol, quote, state };
  if (mode === 'live') renderLive(selection);
  else renderTicket(selection);
}

for (const button of document.querySelectorAll('[data-mode]')) {
  button.addEventListener('click', () => {
    mode = button.dataset.mode;
    byId('paper').hidden = mode !== 'paper';
    byId('live').hidden = mode !== 'live';
    for (const option of document.querySelectorAll('[data-mode]')) {
      option.setAttribute('aria-pressed', String(option.dataset.mode === mode));
    }
    connectFeed();
  });
}
byId('live-venue').addEventListener('change', connectFeed);
for (const button of marketButtons) button.addEventListener('click', () => { market = button.dataset.market; hover = null; render(); });
for (const card of cards) card.addEventListener('click', () => { symbol = card.dataset.symbol; hover = null; render(); });
for (const button of rangeButtons) button.addEventListener('click', () => { minutes = Number(button.dataset.minutes); hover = null; render(); });
byId('chart').addEventListener('pointermove', event => { hover = event.offsetX; drawChart(); });
byId('chart').addEventListener('pointerleave', () => { hover = null; drawChart(); });
window.addEventListener('resize', () => render());
function connectFeed() {
  const nextSource = mode === 'live' ? byId('live-venue').value : 'gate';
  if (nextSource !== source) {
    const generation = ++feedGeneration;
    unsubscribe?.();
    source = nextSource;
    started = Date.now();
    snapshot = {};
    hover = null;
    unsubscribe = startFeed(data => {
      if (generation !== feedGeneration) return;
      snapshot = data;
      if (pendingFrame) return;
      pendingFrame = true;
      requestAnimationFrame(() => { pendingFrame = false; render(); });
    }, source);
  }
  render();
}
connectFeed();
setInterval(render, 1000);
