import { startFeed, pollInstrument } from './feed.js';
import { renderTicket } from './paper.js';
import { renderLive, exchangeLink } from './live.js';
import { selectChart, suspendChart } from './charts.js';

const minute = 60_000;
const priceFormats = [2, 4, 8].map(maximumFractionDigits =>
  new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits }));
function formatPrice(price) {
  return priceFormats[price >= 100 ? 0 : price >= 1 ? 1 : 2].format(price);
}
const hourMinute = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const nyMinute = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const nyDate = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
});
const localDate = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' });
const byId = id => document.getElementById(id);
const cards = Object.entries({ BTC: '₿', ETH: '♦', SOL: '≋', XRP: 'X', DOGE: 'Ð', ADA: '✳' }).map(([coin, icon]) => {
  const card = document.createElement('button');
  card.type = 'button';
  card.className = 'asset-card';
  card.dataset.symbol = coin;
  card.innerHTML = '<span class="coin" aria-hidden="true"></span><b></b><span class="change">—</span>' +
    '<span class="card-price">—</span><canvas class="spark" width="82" height="32" aria-hidden="true"></canvas>';
  card.querySelector('b').textContent = coin;
  card.querySelector('.coin').textContent = icon;
  byId('tickers').append(card);
  return card;
});
const marketButtons = [...document.querySelectorAll('[data-market]')];
let started = Date.now();
let market = 'perp';
let symbol = 'BTC';
let snapshot = {};
let mode = 'live';
let source;
let tradeSymbols = new Set(['BTC', 'ETH']);
let instruments = new Map();
let instrument, instrumentQuote, instrumentError = '';
let feedGeneration = 0, unsubscribe, pendingFrame = false;
const sourceNames = { gate: 'Gate', okx: 'OKX', binance: 'Binance' };

function validPrice(value) {
  return Number.isFinite(value) && value > 0;
}

function selectedQuote() {
  return instrument ? instrumentQuote : snapshot[market]?.[symbol];
}

function chartTime(time) {
  return (instrument?.kind === 'equity' ? nyMinute : hourMinute).format(time);
}

function quoteState(quote, now) {
  if (!validPrice(quote?.price) || !Number.isFinite(quote.ts) || quote.ts <= 0) return 'missing';
  return now - quote.ts > minute || quote.ts > now + minute ? 'stale' : 'live';
}

function series(quote, start, end) {
  const points = [];
  for (const [openTime, price] of quote?.closed ?? quote?.points ?? []) {
    const closeTime = openTime + minute;
    if (closeTime >= start && closeTime <= end && validPrice(price)) points.push([closeTime, price]);
  }
  if (validPrice(quote?.price) && quote.ts >= start && quote.ts <= end &&
      (!points.length || quote.ts > points[points.length - 1][0])) points.push([quote.ts, quote.price]);
  return points;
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
    ctx.lineWidth = 1.5;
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
  return points.length && points[points.length - 1][1] < points[0][1] ? '#e04c65' : '#079776';
}

function drawSpark(canvas, points, start, end) {
  const dims = prepareCanvas(canvas);
  if (!dims || !points.length) return;
  const { ctx, w, h } = dims;
  const prices = points.map(p => p[1]);
  const min = Math.min(...prices);
  const span = Math.max(...prices) - min;
  const y = p => span ? h - 3 - (p - min) / span * (h - 6) : h / 2;
  drawSegments(ctx, points, t => 2 + (t - start) / (end - start) * (w - 4), y, trendColor(points), h);
}

function renderCard(card, now) {
  const quote = snapshot[market]?.[card.dataset.symbol];
  const state = quoteState(quote, now);
  const revision = [quote?.price, quote?.ts, quote?.closed?.at(-1)?.[0], quote?.open, state, symbol, market, source, card.clientWidth].join('/');
  if (card.revision === revision) return;
  card.revision = revision;
  card.setAttribute('aria-pressed', String(symbol === card.dataset.symbol));
  card.querySelector('.card-price').textContent = validPrice(quote?.price) ? formatPrice(quote.price) : '—';
  const badge = card.querySelector('.change');
  const change = validPrice(quote?.price) && validPrice(quote.open) ? (quote.price / quote.open - 1) * 100 : NaN;
  badge.textContent = Number.isFinite(change) ? (change > 0 ? '+' : '') + change.toFixed(2) + '%' : '—';
  badge.className = 'change' + (change > 0 ? ' positive' : change < 0 ? ' negative' : '');
  card.dataset.state = state;
  card.title = '24h 涨跌 · 近 1 小时走势 · ' + (state === 'missing' ? '等待报价' :
    (state === 'stale' ? '延迟 ' : '更新 ') + clock.format(quote.ts));
  const start = now - 60 * minute;
  drawSpark(card.querySelector('.spark'), series(quote, start, now), start, now);
}

function renderInstrument(quote, now) {
  const equity = instrument.kind === 'equity';
  const sourceName = instrument.source;
  byId('workspace-title').textContent = equity ? '美股行情' : '现货行情';
  byId('source-name').textContent = sourceName;
  byId('chart-title').textContent = symbol + ' · ' + instrument.name;
  const session = equity && quote?.sessionStart && quote?.sessionEnd;
  byId('chart-type').textContent = equity ? '美股常规时段 · 美东时间' +
    (session ? ' · ' + nyDate.format(quote.sessionStart) + ' ' + chartTime(quote.sessionStart) + '–' + chartTime(quote.sessionEnd) : '') :
    '现货 K 线 · 本地时间';
  const stamp = quote?.ts;
  byId('updated').textContent = stamp > 0 ? (equity ? nyDate.format(stamp) : localDate.format(stamp)) +
    ' ' + (equity ? chartTime(stamp) : clock.format(stamp)) : '—';
  const link = byId('trade-link');
  link.hidden = !instrument.url?.startsWith('https://');
  if (!link.hidden) {
    link.href = instrument.url;
    link.textContent = '查看 ' + sourceName + ' 行情 ↗';
  } else link.removeAttribute('href');
  const base = equity ? quote?.previousClose : quote?.open;
  const change = validPrice(quote?.price) && validPrice(base) ? 100 * (quote.price / base - 1) : null;
  const badge = byId('instrument-change');
  badge.hidden = change === null;
  if (change !== null) {
    badge.className = 'change ' + (change >= 0 ? 'positive' : 'negative');
    badge.textContent = (equity ? '较昨收 ' : '24h ') + (change > 0 ? '+' : '') + change.toFixed(2) + '%';
  }
  const status = byId('status');
  let text;
  if (instrumentError) text = '行情刷新失败 · ' + instrumentError + (quote ? ' · 显示上次数据' : '');
  else if (!quote) text = '正在读取 ' + sourceName + ' 行情';
  else if (!validPrice(quote.price)) text = '暂无报价';
  else if (session && now >= quote.sessionEnd) text = '最近交易日收盘行情';
  else if (session && now < quote.sessionStart) text = '常规交易时段尚未开始';
  else if (equity) text = '常规时段行情 · 报价可能延迟';
  else text = quoteState(quote, now) === 'live' ? '现货行情 · 每 30 秒刷新' : '最近报价较早 · 每 30 秒刷新';
  delete status.dataset.short;
  status.textContent = text;
  status.dataset.state = instrumentError || (!equity && quoteState(quote, now) === 'stale') ? 'stale' : 'info';
}

function render() {
  const now = Date.now();
  const external = Boolean(instrument);
  byId('clock').textContent = clock.format(now);
  if (byId('market').hidden) return;
  if (!external) for (const card of cards) renderCard(card, now);
  const quote = selectedQuote();
  const state = quoteState(quote, now);
  byId('chart-price').textContent = validPrice(quote?.price) ? formatPrice(quote.price) : '—';
  byId('chart-symbol').value = symbol;
  for (const unit of document.querySelectorAll('.currency')) unit.textContent = instrument?.currency || 'USDT';
  if (external) renderInstrument(quote, now);
  else {
    byId('workspace-title').textContent = '数字资产交易台';
    const badge = byId('instrument-change');
    const change = validPrice(quote?.price) && validPrice(quote.open) ? (quote.price / quote.open - 1) * 100 : null;
    badge.hidden = change === null;
    if (change !== null) {
      badge.className = 'change ' + (change >= 0 ? 'positive' : 'negative');
      badge.textContent = '24h ' + (change > 0 ? '+' : '') + change.toFixed(2) + '%';
    }
    byId('chart-title').textContent = symbol + ' / USDT';
    byId('chart-type').textContent = (market === 'spot' ? '现货' : '永续合约') + ' K 线 · 本地时间';
    byId('updated').textContent = state !== 'missing' ? clock.format(quote.ts) : '—';
    const status = byId('status');
    status.dataset.state = state;
    const statusText = sourceNames[source] + ' ' + (state === 'live' ? '行情实时更新' : state === 'stale' ? '报价延迟' :
      now - started > 20_000 ? '行情暂未连接' : '行情连接中');
    status.dataset.short = sourceNames[source] + (state === 'live' ? ' 实时' : state === 'stale' ? ' 延迟' : ' 等待');
    if (status.textContent !== statusText) status.textContent = statusText;
    byId('trade-link').href = exchangeLink(source, symbol, market);
    byId('trade-link').hidden = false;
    byId('trade-link').textContent = '前往 ' + sourceNames[source] + ' 交易 ↗';
    byId('source-name').textContent = sourceNames[source];
  }
  for (const button of marketButtons) button.setAttribute('aria-pressed', String(button.dataset.market === market));
  selectChart({ symbol, market: instrument ? null : market, venue: instrument ? null : source,
    equity: instrument?.kind === 'equity', currency: instrument?.currency || 'USDT' }, formatPrice, !external && state === 'live' ? quote : null);
  const tradable = !external && tradeSymbols.has(symbol);
  byId('analysis-only').hidden = tradable || external;
  byId('analysis-only').textContent = !tradable && !external ?
    symbol + ' / USDT 仅供行情分析。站内交易支持 BTC 和 ETH。' : '';
  const selection = { market, symbol, quote, state, tradable };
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
for (const button of marketButtons) button.addEventListener('click', () => { market = button.dataset.market; render(); });
byId('jump-order').addEventListener('click', () => {
  const panel = document.querySelector('.order-area');
  panel.focus({ preventScroll: true });
  panel.scrollIntoView({ block: 'start' });
});
function selectSymbol(value) {
  symbol = value;
  instrument = instruments.get(value);
  document.body.classList.toggle('instrument-view', Boolean(instrument));
  byId('live').hidden = Boolean(instrument) || mode !== 'live';
  byId('paper').hidden = Boolean(instrument) || mode !== 'paper';
  connectFeed();
}
for (const card of cards) card.addEventListener('click', () => selectSymbol(card.dataset.symbol));
byId('chart-symbol').addEventListener('change', e => selectSymbol(e.target.value));
window.addEventListener('resize', render);
function connectFeed() {
  const nextSource = instrument ? 'instrument:' + symbol : mode === 'live' ? byId('live-venue').value : 'gate';
  if (nextSource !== source) {
    const generation = ++feedGeneration;
    unsubscribe?.();
    source = nextSource;
    started = Date.now();
    snapshot = {};
    instrumentQuote = null;
    instrumentError = '';
    if (instrument) unsubscribe = pollInstrument(symbol, data => {
      if (generation !== feedGeneration) return;
      instrumentQuote = data;
      instrumentError = '';
      render();
    }, error => {
      if (generation !== feedGeneration) return;
      instrumentError = error;
      render();
    });
    else unsubscribe = startFeed(data => {
      if (generation !== feedGeneration) return;
      snapshot = data;
      if (pendingFrame) return;
      pendingFrame = true;
      requestAnimationFrame(() => { pendingFrame = false; render(); });
    }, source);
  }
  render();
}
function navigate() {
  const lab = location.hash === '#lab';
  for (const link of document.querySelectorAll('nav a')) {
    if (link.hash === (lab ? '#lab' : '#market')) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  byId('lab').hidden = !lab;
  byId('market').hidden = lab;
  document.body.classList.toggle('research', lab);
  if (lab) {
    ++feedGeneration;
    unsubscribe?.();
    unsubscribe = null;
    source = null;
    suspendChart();
    import('./lab.js').then(({ openLab }) => {
      if (!byId('lab').hidden) openLab();
    }).catch(() => { byId('lab-body').textContent = '研究页面加载失败，请刷新后重试。'; });
  } else {
    connectFeed();
    window.dispatchEvent(new Event('resize'));
  }
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', navigate);
navigate();
async function loadSymbols() {
  try {
    const response = await fetch('/api/symbols', {cache: 'no-store'});
    if (!response.ok) throw new Error();
    const catalog = await response.json();
    const supported = catalog.symbols.filter(coin => typeof coin === 'string' && /^[A-Z0-9]+$/.test(coin));
    tradeSymbols = new Set(catalog.tradeSymbols.filter(coin => coin === 'BTC' || coin === 'ETH'));
    const assets = catalog.instruments || [];
    instruments = new Map(assets.map(asset => [asset.symbol, asset]));
    const groups = [];
    function group(label, options) {
      if (!options.length) return;
      const node = document.createElement('optgroup');
      node.label = label;
      node.append(...options);
      groups.push(node);
    }
    group('数字货币', supported.map(coin => new Option(coin + ' / USDT', coin)));
    const option = a => new Option(a.symbol + ' · ' + a.name, a.symbol);
    group('独立现货行情', assets.filter(a => a.kind !== 'equity').map(option));
    group('美股', assets.filter(a => a.kind === 'equity').map(option));
    byId('chart-symbol').replaceChildren(...groups);
    render();
  } catch {
    setTimeout(loadSymbols, 15000);
  }
}
loadSymbols();
setInterval(render, 1000);
