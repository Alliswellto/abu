import { averages, liveBar, chartWindow, closedTrend, nativeLayers, timingLayers, timingObservation } from './chart-data.js';
import { pollJson } from './feed.js';
import { showQualification, showResults, suspendResults } from './evaluation.js';

const el = id => document.getElementById(id);
const canvas = el('chart');
const intervals = { '1m': '1 分钟', '3m': '3 分钟', '5m': '5 分钟', '15m': '15 分钟', '30m': '30 分钟',
  '1h': '1 小时', '2h': '2 小时', '4h': '4 小时', '6h': '6 小时', '12h': '12 小时', '1d': '1 天', '1w': '1 周' };
const dateTime = { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
const local = new Intl.DateTimeFormat('zh-CN', dateTime);
const newYork = new Intl.DateTimeFormat('zh-CN', { ...dateTime, timeZone: 'America/New_York' });
const daily = new Intl.DateTimeFormat('zh-CN', { year: '2-digit', month: '2-digit', day: '2-digit' });
const dailyNY = new Intl.DateTimeFormat('zh-CN', { year: '2-digit', month: '2-digit', day: '2-digit', timeZone: 'America/New_York' });
const volume = new Intl.NumberFormat('zh-CN', { maximumSignificantDigits: 6 });

let selection, selectionKey, cancel, generation = 0, interval = '5m', previousInterval, formatPrice;
let packet = null, error = '', bars = [], signals = [], barByTime = new Map();
let offset = 0, inspected = null, selectedSignal = null, view = null;
let zoom = 1, quote, drag, diagnostics = [], selectedReview;
let timingData, currentTouch, expiryTimer;
const fast = { id: 'ma-fast', color: '#e99a28' }, slow = { id: 'ma-slow', color: '#735fd4' };
const sameSignal = (a, b) => a && b && a.t === b.t && a.direction === b.direction && a.type === b.type;
const showSignals = () => el('signal-toggle').checked;
const isNative = () => el('chart-profile').value === 'native';
const isTiming = () => el('chart-profile').value === 'timing';
function stamp(t) {
  return Number.isFinite(t) && t > 0 ? (selection.equity ? newYork : local).format(t) : '—';
}

function signalLabel(s) {
  const short = s.direction === 'short';
  if (isTiming()) return short ? '空向触价' : '多向触价';
  if (el('chart-profile').value === 'dual90') return short ? '空头候选' : '多头候选';
  if (s.type === 'exit') return short ? '平空' : '平多';
  if (s.type === 'entry') return short ? '开空' : '开多';
  return short ? '看空观察' : '看多观察';
}

function setIntervals(values) {
  const select = el('chart-interval');
  select.disabled = isNative() || isTiming();
  const options = [...new Set([...values, interval])];
  if ([...select.options].map(o => o.value).join('/') !== options.join('/')) {
    select.replaceChildren(...options.map(value => new Option(intervals[value] || value, value)));
  }
  select.value = interval;
  const quick = el('quick-intervals');
  if (quick.dataset.periods !== options.join('/')) {
    quick.dataset.periods = options.join('/');
    quick.replaceChildren(...options.map(period => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = period;
      button.title = intervals[period] || period;
      button.value = period;
      button.addEventListener('click', () => {
        if (interval === period) return;
        select.value = period;
        select.dispatchEvent(new Event('change'));
      });
      return button;
    }));
  }
  for (const button of quick.children) {
    button.hidden = select.disabled && button.value !== interval;
    button.setAttribute('aria-pressed', String(interval === button.value));
  }
}

function showNativeContext(info) {
  const context = el('native-context');
  context.hidden = !isNative();
  if (context.hidden) return;
  const scope = '仅限 OKX 的 BTC、ETH 永续合约' + (info?.available && info.note ? '' : ' · 30 分钟');
  let status;
  if (error) status = '刷新失败，已隐藏观察点。';
  else if (!info) status = '正在读取原版因子…';
  else if (info.note) status = info.note;
  else if (!info.inScope) status = '当前选择超出研究范围。';
  else if (!info.available) status = '原版因子暂不可用。';
  else {
    const trained = Number.isInteger(info.trained) ? ' · 训练样本 ' + info.trained + ' 笔' : '';
    status = (info.enabled ? '主裁已启用' : '主裁未启用') + trained + '。仅供研究，不自动下单。';
  }
  const message = (info?.inScope === false && info.note ? '' : scope + ' · ') + status;
  if (context.textContent !== message) context.textContent = message;
}

function resetTiming() {
  clearTimeout(expiryTimer);
  timingData = currentTouch = null;
  const context = el('timing-context');
  if (!context) return;
  context.hidden = !isTiming();
  context.replaceChildren();
  if (!context.hidden) showTimingContext(null);
}

function showTimingContext(observation) {
  const context = el('timing-context');
  const plan = timingData?.plan;
  let message;
  if (error) message = '研究不可用 · 刷新失败，触价记录已隐藏。';
  else if (!timingData) message = '正在读取 5 分钟触价条件…';
  else if (!timingData.available) message = '研究不可用 · ' + (timingData.note || '请检查所选市场和行情。');
  else if (!plan) message = timingData.note || '本窗口未满足触价条件。';
  else if (!observation) message = '当前计划已失效，等待新窗口。';
  else {
    message = (plan.direction === 'long' ? '多向观察' : '空向观察') +
      (observation.point ? ' · 本窗口已触发' : ' · 尚未触发') +
      '　触发价 ' + formatPrice(plan.level) + ' USDT　有效至 ' + stamp(plan.validUntil);
  }
  if (!context.childElementCount) {
    const distance = document.createElement('span');
    distance.setAttribute('aria-live', 'off');
    const caution = document.createElement('small');
    caution.textContent = '5 分钟盘中模拟 · 15 分钟趋势 · 历史整组扣费后亏损，未通过交易验证，仅供观察。';
    context.append(document.createElement('strong'), distance, caution);
  }
  const [status, gap] = context.children;
  context.dataset.state = observation ? (observation.point ? 'triggered' : 'watch') : 'inactive';
  if (status.textContent !== message) status.textContent = message;
  const distance = observation ? '现价距触发价 ' + formatPrice(observation.distance) + ' USDT' : '';
  if (gap.textContent !== distance) gap.textContent = distance;
}

function updateTiming(refresh = false) {
  if (!timingData || error || !selectionKey) return;
  const observation = timingObservation(timingData, bars.at(-1), currentTouch, Date.now());
  showTimingContext(observation);
  const point = observation?.point ?? null;
  if (!refresh && point === currentTouch) return;
  currentTouch = point;
  signals = point ? [...timingData.signals, point] : timingData.signals;
  if (refresh) {
    clearTimeout(expiryTimer);
    if (observation) {
      expiryTimer = setTimeout(() => { updateTiming(); draw(); },
        Math.max(0, timingData.plan.validUntil - Date.now()) + 1);
    }
  } else {
    selectedSignal = signals.find(s => sameSignal(s, selectedSignal)) || null;
    listSignals();
  }
}

function inspectBar(bar) {
  const guide = el('candle-guide');
  const i = barByTime.get(bar?.t);
  guide.hidden = !view || !bar || inspected !== bar.t || i < view.start || i >= view.start + view.count;
  if (!guide.hidden) guide.style.left = view.left + (i - view.start + .5) * view.step + 'px';
  for (const line of [fast, slow]) {
    const value = line.values?.[i];
    const label = el(line.id);
    label.hidden = !el('ma-toggle').checked;
    label.textContent = bar ? 'MA' + line.length + '  ' + (value == null ? '—' : formatPrice(value)) : '';
  }
  if (!bar) {
    el('ohlc').textContent = '—';
    return;
  }
  const values = [['开', bar.o], ['高', bar.h], ['低', bar.l], ['收', bar.c]];
  el('ohlc').textContent = stamp(bar.t) + (bar.closed ? ' · 已收盘' : ' · 形成中') + '　' +
    values.map(([name, value]) => name + ' ' + formatPrice(value)).join('　') +
    '　量 ' + volume.format(bar.v) + (packet.volumeUnit ? ' ' + packet.volumeUnit : '');
}

function showTrend() {
  const trend = error || isNative() || isTiming() ? null : closedTrend(bars, selection.equity);
  el('trend-strip').hidden = !trend;
  if (!trend) return;
  const pct = value => (value > 0 ? '+' : '') + value.toFixed(2) + '%';
  el('trend-label').textContent = { up: '均线偏强', down: '均线偏弱', mixed: '均线方向分歧' }[trend.slope];
  el('trend-spread').textContent = 'MA20 相对 MA60  ' + pct(trend.spreadPct);
  el('trend-slope').textContent = 'MA60 近 6 根  ' + pct(trend.slowPct);
  el('trend-range').textContent = 'ATR14 / 收盘价  ' + pct(trend.atrPct);
  el('trend-at').textContent = '收盘于 ' + stamp(trend.time);
}

function reviewPoints() {
  const select = el('review-select');
  const count = diagnostics.length;
  const canReview = isNative() ? packet?.native?.inScope && packet.native.available : packet?.qualification?.inScope;
  el('blocked-key').hidden = !canReview || Boolean(error);
  el('blocked-toggle').disabled = !count;
  el('blocked-count').textContent = '○ 拦截 ' + count;
  el('review-panel').hidden = !count || !el('blocked-toggle').checked;
  if (el('review-panel').hidden) { selectedReview = null; return; }
  selectedReview = diagnostics.find(s => sameSignal(s, selectedReview)) || diagnostics.at(-1);
  const points = [...diagnostics].reverse();
  const key = points.map(item => item.t + item.direction).join('/');
  if (select.dataset.points !== key) {
    select.dataset.points = key;
    select.replaceChildren(...points.map(item => new Option(
      stamp(item.time) + (item.direction === 'long' ? ' · 多' : ' · 空'), item.t)));
  }
  select.value = selectedReview.t;
  const detail = el('review-detail');
  const heading = document.createElement('strong');
  heading.textContent = (selectedReview.direction === 'long' ? '多头' : '空头') +
    '形态已拦截 · 收盘 ' + formatPrice(selectedReview.price) +
    (isNative() ? ' · 触发 ' + selectedReview.score + ' 项原版因子' : ' · 评分 ' + selectedReview.score + '/3');
  const list = document.createElement('ul');
  for (const why of selectedReview.reasons) {
    const item = document.createElement('li');
    item.textContent = why;
    list.append(item);
  }
  const reason = document.createElement('p');
  reason.textContent = selectedReview.blockedReasons.join(' ');
  detail.replaceChildren(heading, reason, list);
}

function pickReview(item) {
  selectedReview = item;
  inspected = item.t;
  const i = barByTime.get(inspected);
  if (view && (i < view.start || i >= view.start + view.count)) {
    offset = Math.max(0, bars.length - i - Math.ceil(view.count / 2));
  }
  reviewPoints();
  draw();
  el('review-panel').scrollIntoView({block: 'nearest'});
}

el('review-select').addEventListener('change', event => {
  const point = diagnostics.find(s => s.t === Number(event.target.value));
  if (point) pickReview(point);
});
el('blocked-toggle').addEventListener('change', () => {
  reviewPoints();
  if (selectedReview) pickReview(selectedReview);
  else { inspected = null; draw(); }
});
el('ma-toggle').addEventListener('change', () => { draw(); });

function signalDetail() {
  const box = el('signal-detail');
  const s = selectedSignal || (isNative() || isTiming() ? null : packet?.latest);
  const q = packet?.qualification;
  const waiting = !error && s?.direction === 'neutral' && q?.inScope === true &&
    (q.long?.passed === true || q.short?.passed === true);
  if (error || !s || (!waiting && !permittedSignal(s))) {
    box.replaceChildren();
    return;
  }
  const title = document.createElement('strong');
  const label = s.type ? signalLabel(s) : waiting ? '观望' : ({long:'偏多', short:'偏空', neutral:'中性'}[s.direction] || '观察');
  title.textContent = (selectedSignal ? '' : '最近收盘 · ') + label + (isTiming() ? ' · 区间起点 ' : ' · ') + stamp(s.time);
  if (isNative()) title.textContent += ' · 触发 ' + s.score + ' 项原版因子';
  box.replaceChildren(title);
  if (Number.isFinite(s.price)) {
    const price = document.createElement('span');
    price.textContent = (isTiming() ? '触发价 ' : '确认价 ') + formatPrice(s.price) + ' ' + selection.currency;
    box.append(price);
  }
  if (s.reasons?.length) {
    const list = document.createElement('ul');
    for (const reason of s.reasons) {
      const li = document.createElement('li');
      li.textContent = reason;
      list.append(li);
    }
    box.append(list);
  }
}

function permittedSignal(signal) {
  if (el('chart-profile').value !== 'dual90') return true;
  const q = packet?.qualification;
  return !error && q?.inScope === true && ['short', 'long'].includes(signal.direction) &&
    q[signal.direction]?.passed === true;
}

function pickSignal(signal, jump) {
  selectedSignal = signal;
  inspected = signal.t;
  if (jump && view) {
    const index = barByTime.get(signal.t);
    if (index !== undefined && (index < view.start || index >= view.start + view.count)) {
      offset = Math.max(0, bars.length - index - Math.ceil(view.count / 2));
    }
  }
  signalDetail();
  draw();
  el('signal-detail').focus({preventScroll: true});
  el('signal-detail').scrollIntoView({block: 'nearest', inline: 'nearest'});
}

function listSignals() {
  reviewPoints();
  const enabled = showSignals();
  el('signal-panel').hidden = !enabled;
  for (const key of document.querySelectorAll('.marker-key')) key.hidden = !enabled;
  const dual = el('chart-profile').value === 'dual90';
  el('long-key').textContent = '▲ 多';
  el('short-key').textContent = '▼ 空';
  el('exit-key').hidden = !enabled || dual || isNative() || isTiming();
  if (!enabled) {
    el('signal-detail').replaceChildren();
    el('signal-rows').replaceChildren();
    return;
  }
  el('signal-count').textContent = (isTiming() ? '触价区间 · ' : isNative() ? '历史观察点 · ' : '历史信号 · ') + signals.length;
  el('signal-list').hidden = signals.length === 0;
  el('no-signals').hidden = signals.length > 0;
  el('signal-rows').replaceChildren(...[...signals].reverse().map(s => {
    const row = document.createElement('tr');
    row.dataset.direction = s.direction;
    row.insertCell().textContent = stamp(s.time);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = signalLabel(s);
    btn.setAttribute('aria-label', stamp(s.time) + ' ' + signalLabel(s) + '，查看理由');
    btn.addEventListener('click', () => pickSignal(s, true));
    row.insertCell().append(btn);
    row.insertCell().textContent = formatPrice(s.price);
    return row;
  }));
  signalDetail();
}

function timeLabel(bar, days, mixed) {
  const text = stamp(bar.t);
  if (days) return (selection.equity ? dailyNY : daily).format(bar.t);
  return mixed ? text.slice(5) : text.slice(-5);
}

function draw() {
  if (!selection || !selectionKey) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const ratio = devicePixelRatio || 1;
  const width = Math.round(w * ratio), height = Math.round(h * ratio);
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width; canvas.height = height;
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const markers = el('chart-markers');
  const oldMarkers = new Map([...markers.children].map(button => [button.dataset.key, button]));
  const base = Math.min(118, Math.floor((w - 70) / 8));
  const windowBars = chartWindow(bars.length, base, zoom, offset);
  const { start, count } = windowBars;
  offset = windowBars.offset;
  el('zoom-in').disabled = count <= 14 || zoom >= 4;
  el('zoom-out').disabled = count === bars.length || zoom <= .4;
  if (!count || drag) el('price-guide').hidden = true;
  el('chart-prev').disabled = start === 0;
  el('chart-next').disabled = el('chart-last').disabled = offset === 0;
  el('empty-chart').hidden = count > 0;
  if (!count) {
    markers.replaceChildren();
    view = null;
    el('high').textContent = el('low').textContent = '—';
    el('empty-chart').textContent = error ? 'K 线暂不可用' : packet ? '所选周期暂无 K 线' : '正在读取 K 线';
    inspectBar(null);
    return;
  }
  const visible = bars.slice(start, start + count);
  const high = Math.max(...visible.map(b => b.h));
  const low = Math.min(...visible.map(b => b.l));
  el('high').textContent = formatPrice(high);
  el('low').textContent = formatPrice(low);
  const lines = el('ma-toggle').checked ? [fast, slow] : [];
  const maValues = lines.flatMap(line => line.values.slice(start, start + count)).filter(Number.isFinite);
  const peak = Math.max(high, ...maValues), floor = Math.min(low, ...maValues);
  const pad = Math.max((peak - floor) * .07, high * .00005);
  ctx.font = '11px -apple-system, Arial, sans-serif';
  const left = 6, right = w - Math.max(58, ctx.measureText(formatPrice(peak + pad)).width + 17);
  const volH = Math.round(h * .16), volY = h - 26;
  const top = 13, bottom = volY - volH - 15, step = (right - left) / count;
  const minY = floor - pad, maxY = peak + pad;
  const y = price => bottom - (price - minY) / (maxY - minY) * (bottom - top);
  const x = i => left + (i + .5) * step;
  view = {start, count, left, right, step, top, bottom, price: py => minY + (bottom - py) * (maxY - minY) / (bottom - top)};
  const priceGuide = el('price-guide');
  if (!priceGuide.hidden) priceGuide.firstElementChild.textContent = formatPrice(view.price(parseFloat(priceGuide.style.top)));
  const last = visible[count - 1], lastY = y(last.c);
  const color = bar => bar.c >= bar.o ? '#069a7a' : '#e14b63';
  ctx.textAlign = 'left';
  ctx.strokeStyle = '#e8edf5';
  ctx.lineWidth = 1;
  for (let i = 0; i <= 5; i++) {
    const p = minY + i / 5 * (maxY - minY), py = Math.round(y(p)) + .5;
    ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(right, py); ctx.stroke();
    ctx.fillStyle = '#748198';
    if (offset || Math.abs(py - lastY) > 17) ctx.fillText(formatPrice(p), right + 6, py + 4);
  }
  const bodyWidth = Math.max(1, Math.min(15, step * .7));
  const maxVolume = Math.max(1, ...visible.map(b => b.v));
  visible.forEach((bar, i) => {
    const px = x(i);
    ctx.strokeStyle = ctx.fillStyle = color(bar);
    ctx.beginPath(); ctx.moveTo(px, y(bar.h)); ctx.lineTo(px, y(bar.l)); ctx.stroke();
    ctx.fillRect(px - bodyWidth / 2, y(Math.max(bar.c, bar.o)), bodyWidth, Math.max(1.2, Math.abs(y(bar.c) - y(bar.o))));
    ctx.globalAlpha = .52;
    ctx.fillRect(px - bodyWidth / 2, volY, bodyWidth, -volH * bar.v / maxVolume);
    ctx.globalAlpha = 1;
  });
  ctx.fillStyle = '#748198';
  ctx.fillText('VOL', right + 7, volY - volH / 2);
  for (const line of lines) {
    ctx.strokeStyle = line.color;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    let gap = true;
    line.values.slice(start, start + count).forEach((price, i) => {
      if (price == null) { gap = true; return; }
      if (gap) ctx.moveTo(x(i), y(price));
      else ctx.lineTo(x(i), y(price));
      gap = false;
    });
    ctx.stroke();
  }
  if (!offset) {
    ctx.fillStyle = ctx.strokeStyle = color(last);
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath(); ctx.moveTo(left, lastY); ctx.lineTo(right, lastY); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillRect(right, lastY - 10, w - right, 20);
    ctx.fillStyle = '#fff';
    ctx.fillText(formatPrice(last.c), right + 6, lastY + 4);
  }
  const multiDay = stamp(visible[0].t).slice(0,10) !== stamp(visible[count-1].t).slice(0,10);
  const days = /[dDwWM]$/.test(interval);
  const ticks = Math.min(count, w < 480 ? (multiDay && !days ? 2 : 3) : w > 700 ? 6 : 4);
  for (let i = 0; i < ticks; i++) {
    const n = ticks === 1 ? 0 : Math.round(i * (count - 1) / (ticks - 1));
    ctx.textAlign = i === 0 ? 'left' : i === ticks-1 ? 'right' : 'center';
    ctx.fillStyle = '#748198';
    ctx.fillText(timeLabel(visible[n], days, multiDay), x(n), h - 6);
  }
  const points = [...(showSignals() ? signals : []), ...(el('blocked-toggle').checked ? diagnostics : [])];
  for (const s of points) {
    const n = barByTime.get(s.t) - start;
    if (n < 0 || n >= count || !Number.isFinite(n)) continue;
    const long = s.direction === 'long', blocked = s.type === 'blocked';
    const key = [s.t, s.type, s.direction].join('-');
    let b = oldMarkers.get(key);
    if (b) oldMarkers.delete(key);
    else {
      b = document.createElement('button');
      b.type = 'button';
      b.className = blocked ? 'review-marker' : 'signal-marker ' + (long ? 'long' : 'short');
      b.dataset.type = s.type || 'watch';
      b.textContent = blocked ? '○' : s.type === 'exit' ? '平' : long ? '▲' : '▼';
      b.dataset.key = key;
      b.title = (isTiming() ? '区间起点 ' : '') + stamp(s.time) + ' · ' + (blocked ? '已拦截' : signalLabel(s)) + ' · 查看理由';
      b.setAttribute('aria-label', b.title);
      b.onclick = () => blocked ? pickReview(b.point) : pickSignal(b.point, false);
      markers.append(b);
    }
    b.point = s;
    b.setAttribute('aria-pressed', String(Boolean(sameSignal(s, blocked ? selectedReview : selectedSignal))));
    b.style.left = x(n) + 'px';
    b.style.top = y(long ? visible[n].l : visible[n].h) + (long ? 10 : -10) + 'px';
  }
  for (const b of oldMarkers.values()) b.remove();
  const selectedIndex = barByTime.get(inspected);
  const bar = selectedIndex >= start && selectedIndex < start + count ? bars[selectedIndex] : visible[count - 1];
  inspectBar(bar);
}

function chartPointer(event) {
  if (!view) return;
  if (drag && event.type === 'pointermove') {
    offset = drag.offset + Math.round((event.clientX - drag.x) / view.step);
    inspected = null;
    draw();
    return;
  }
  const rect = canvas.getBoundingClientRect();
  const px = event.clientX - rect.left, py = event.clientY - rect.top;
  const guide = el('price-guide');
  guide.hidden = py < view.top || py > view.bottom || px >= view.right;
  if (!guide.hidden) {
    guide.style.top = py + 'px';
    guide.firstElementChild.textContent = formatPrice(view.price(py));
  }
  if (px < view.left || px >= view.right) return;
  const bar = bars[view.start + Math.floor((px - view.left) / view.step)];
  if (bar) { inspected = bar.t; inspectBar(bar); }
}
canvas.addEventListener('pointermove', chartPointer);
canvas.addEventListener('pointerdown', e => {
  if (!view || !e.isPrimary) return;
  chartPointer(e);
  drag = { x: e.clientX, offset };
  canvas.setPointerCapture(e.pointerId);
});
canvas.addEventListener('lostpointercapture', () => { drag = null; });
canvas.addEventListener('pointerleave', () => {
  el('price-guide').hidden = true;
  if (!drag) { inspected = null; draw(); }
});
function resizeBars(factor) {
  zoom = Math.max(.4, Math.min(4, zoom * factor));
  inspected = null;
  draw();
}
el('zoom-in').addEventListener('click', () => resizeBars(1.3));
el('zoom-out').addEventListener('click', () => resizeBars(1 / 1.3));
canvas.addEventListener('focus', () => el('ohlc').setAttribute('aria-live', 'polite'));
canvas.addEventListener('blur', () => el('ohlc').setAttribute('aria-live', 'off'));
canvas.addEventListener('keydown', e => {
  if (!view || !['ArrowLeft','ArrowRight','Home','End'].includes(e.key)) return;
  e.preventDefault();
  let index = barByTime.get(inspected) ?? (view.start + view.count - 1);
  if (e.key === 'Home') index = 0;
  else if (e.key === 'End') index = bars.length - 1;
  else index += e.key === 'ArrowLeft' ? -1 : 1;
  index = Math.max(0, Math.min(bars.length - 1, index));
  inspected = bars[index].t;
  if (index < view.start) offset += view.start - index;
  if (index >= view.start + view.count) offset -= index - (view.start + view.count - 1);
  draw();
});
el('chart-prev').addEventListener('click', () => { offset += view?.count || 0; inspected = null; draw(); });
el('chart-next').addEventListener('click', () => { offset -= view?.count || 0; inspected = null; draw(); });
el('chart-last').addEventListener('click', () => { offset = 0; inspected = null; draw(); });
el('signal-toggle').addEventListener('change', () => { listSignals(); draw(); });
window.addEventListener('resize', draw);

function reload() {
  const seq = ++generation;
  const profileSelect = el('chart-profile');
  const profile = profileSelect.value;
  const dual = profile === 'dual90';
  const native = profile === 'native';
  const timing = profile === 'timing';
  if (native || timing) {
    previousInterval ??= interval;
    interval = timing ? '5m' : '30m';
  } else if (previousInterval) {
    interval = selection.equity && ['3m', '4h'].includes(previousInterval) ? '5m' : previousInterval;
    previousInterval = null;
  }
  const review = {...selection, profile, profileLabel: profileSelect.selectedOptions[0].textContent};
  cancel?.();
  diagnostics = []; selectedReview = null; drag = null;
  el('blocked-toggle').checked = false;
  fast.length = native || profile === 'baseline' ? 5 : 20;
  slow.length = native || profile === 'baseline' ? 20 : 60;
  packet = null; bars = []; signals = []; barByTime = new Map();
  selectedSignal = null; inspected = null; offset = 0; error = '';
  el('analysis-error').hidden = true;
  el('price-guide').hidden = true;
  el('trend-strip').hidden = true;
  el('signal-bias').textContent = '';
  setIntervals([...el('chart-interval').options].map(option => option.value));
  showNativeContext(null);
  resetTiming();
  const headers = el('signal-list').querySelectorAll('th');
  headers[0].textContent = timing ? '区间起点' : '确认时间';
  headers[2].firstChild.nodeValue = timing ? '触发价 / ' : '确认价 / ';
  el('signal-note').textContent = timing
    ? '三角表示该 5 分钟区间内触及预设价位，时间按区间起点标注。点击查看理由。触价不代表成交。'
    : native
    ? '仅供研究，不自动下单。均线和观察点仅使用已收盘 K 线。点击三角查看原版因子的触发理由，勾选「拦截」查看灰圈及否决理由。'
    : dual
    ? '三角标记表示通过验证的候选。灰圈仅用于复盘被拦截的形态。'
    : '图上标记与历史回测使用选定的复核策略。点击标记可查看触发理由。收盘确认后，历史回测最早按下一根开盘价模拟入场。';
  el('no-signals').textContent = native || timing ? '当前暂无可显示的观察点。' : dual ? '观望 · 暂无通过验证的信号。' : '暂无信号';
  el('research-note').hidden = dual || native || timing;
  showQualification(dual, null);
  el('analysis-clock').textContent = selection.equity ? '美东时间' : '本地时间';
  listSignals(); draw(); showResults(review, null, stamp, formatPrice);
  const params = new URLSearchParams({ symbol: selection.symbol, interval, profile });
  if (selection.venue) params.set('venue', selection.venue);
  if (selection.market) params.set('market', selection.market);
  cancel = pollJson('/api/analysis?' + params, data => {
    if (seq !== generation) return;
    if (data.symbol !== selection.symbol || data.interval !== interval || data.profile !== profile ||
        (selection.venue && data.venue !== selection.venue) || (selection.market && data.market !== selection.market)) {
      throw new Error('行情服务返回的标的、周期或策略与当前选择不符');
    }
    const q = data.qualification;
    if (dual && (!q || typeof q.inScope !== 'boolean' || (q.inScope &&
        (q.symbol !== selection.symbol || q.market !== selection.market || q.venue !== selection.venue || q.interval !== interval)))) {
      throw new Error('当前标的的验证结果缺失或与所选市场不符');
    }
    const layers = native ? nativeLayers(data) : null;
    if (timing) timingData = timingLayers(data, Date.now());
    error = '';
    el('analysis-error').hidden = true;
    packet = data;
    setIntervals(data.intervals || [interval]);
    const anchor = offset > 0 && bars[bars.length - 1 - offset]?.t;
    bars = [...(data.bars || [])];
    barByTime = new Map(bars.map((bar, i) => [bar.t, i]));
    if (anchor && barByTime.has(anchor)) offset = bars.length - 1 - barByTime.get(anchor);
    if (native) {
      fast.values = layers.fast;
      slow.values = layers.slow;
      diagnostics = layers.diagnostics;
      signals = layers.signals;
      showNativeContext(data.native);
    } else if (!timing) {
      diagnostics = dual && q.inScope ? (data.diagnostics || []).filter(s => s.type === 'blocked' &&
        bars[barByTime.get(s.t)]?.closed && s.blockedReasons?.length) : [];
      signals = (data.signals || []).filter(s => bars[barByTime.get(s.t)]?.closed && permittedSignal(s));
    }
    updateLastBar(true);
    if (timing) updateTiming(true);
    showTrend();
    selectedSignal = signals.find(s => sameSignal(s, selectedSignal)) || null;
    const closed = bars.filter(b => b.closed);
    el('signal-bias').textContent = timing ? '盘中观察' :
      closed.length ? '截至 ' + stamp(closed[closed.length - 1].end) : '等待已收盘 K 线';
    showQualification(dual, q);
    listSignals(); draw(); showResults(review, data, stamp, formatPrice);
  }, msg => {
    if (seq !== generation) return;
    error = msg;
    el('trend-strip').hidden = true;
    el('analysis-error').hidden = false;
    el('analysis-error').textContent = (timing ? '盘中研究刷新失败 · ' : native ? 'K 线与原版因子刷新失败 · ' : 'K 线与评测刷新失败 · ') +
      msg + (packet ? ' · 显示上次数据' : '');
    if (native) showNativeContext(null);
    if (timing) resetTiming();
    signals = []; diagnostics = [];
    selectedSignal = null;
    listSignals();
    if (dual) showQualification(true, null, '暂时无法核对验证结果。');
    draw();
  }, timing ? 5000 : 12000);
}

el('chart-interval').addEventListener('change', e => { interval = e.target.value; reload(); });
el('chart-profile').addEventListener('change', reload);

function updateLastBar(refresh = false) {
  if (!bars.length) return;
  const current = bars.at(-1);
  const updated = !error && quote?.ts >= packet.fetchedAt && (!isTiming() || quote.ts <= Date.now())
    ? liveBar(current, quote) : current;
  if (!refresh && current === updated) return;
  bars[bars.length - 1] = updated;
  if (!isNative()) {
    for (const line of [fast, slow]) line.values = averages(bars, line.length, selection.equity);
  }
  if (!refresh) {
    if (isTiming()) updateTiming();
    draw();
  }
}

export function suspendChart() {
  ++generation;
  cancel?.();
  cancel = null;
  selectionKey = null;
  resetTiming();
  suspendResults();
}

export function selectChart(next, priceFormatter, tick) {
  quote = tick;
  const key = [next.symbol, next.market, next.venue, next.equity].join('|');
  if (key === selectionKey) return updateLastBar();
  selectionKey = key;
  selection = next;
  formatPrice = priceFormatter;
  // Equity feeds omit the three-minute and four-hour periods available on crypto.
  if (next.equity && ['3m', '4h'].includes(interval)) interval = '5m';
  setIntervals(next.equity ? ['1m','5m','15m','30m','1h','1d'] : ['1m','3m','5m','15m','30m','1h','4h','1d']);
  reload();
}
