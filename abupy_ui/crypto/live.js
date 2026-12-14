// The server persists the client UUID before contacting an exchange.
const storageKey = 'abu.live.pending-order.v1';
const venues = { okx: 'OKX', binance: 'Binance' };
const marketNames = { spot: '现货', perp: 'USDT 永续' };
const actions = { spot: ['buy', 'sell'], perp: ['open_long', 'open_short', 'close_long', 'close_short'] };
const verbs = { buy: '买入', sell: '卖出', open_long: '开多', open_short: '开空', close_long: '平多', close_short: '平空' };
const statuses = {
  unknown: '待确认', submitted: '已受理', rejected: '已拒绝', live: '挂单中', new: '挂单中',
  partially_filled: '部分成交', filled: '已成交', canceled: '已撤销', expired: '已过期',
};
const byId = id => document.getElementById('live-' + id);
const labelStatus = s => statuses[String(s).toLowerCase()] || String(s);
const unit = o => o.market === 'perp' && o.venue === 'okx' ? '张' : o.symbol;
const positive = s => /^\d{1,12}(?:\.\d{1,8})?$/.test(s) && Number(s) > 0;
let current, venue = 'okx', action = 'buy', available = null, pending = null, reviewed = null;
let busy = false, revision = 0;

function instrument(o) {
  return venues[o.venue] + ' · ' + o.symbol + '/USDT · ' + marketNames[o.market];
}

function terms(o) {
  if (o.market === 'spot') return '现货限价单';
  return o.venue === 'okx' ? '全仓 · 使用账户现有杠杆，数量按合约张数' : '使用账户现有保证金模式和杠杆';
}

export function exchangeLink(exchange, symbol, market) {
  const pair = symbol.toLowerCase() + '-usdt';
  if (exchange === 'gate') return 'https://www.gate.com/' +
    (market === 'spot' ? 'trade/' : 'futures/USDT/') + symbol + '_USDT';
  if (exchange === 'okx') return 'https://www.okx.com/' +
    (market === 'spot' ? 'trade-spot/' + pair : 'trade-swap/' + pair + '-swap');
  return 'https://www.binance.com/en/' +
    (market === 'spot' ? 'trade/' + symbol + '_USDT' : 'futures/' + symbol + 'USDT');
}

function draft() {
  return { venue, market: current.market, symbol: current.symbol, action,
    price: byId('price').value.trim(), quantity: byId('quantity').value.trim() };
}

function sync() {
  const o = draft();
  const ready = available?.[venue] === true;
  byId('form').hidden = !current.tradable;
  byId('title').textContent = current.tradable ? '限价委托' : '交易账户';
  byId('unit').textContent = unit(o);
  byId('pair').textContent = o.symbol + ' · ' + marketNames[o.market];
  byId('preview').disabled = !current.tradable || busy || !!pending || !ready || !positive(o.price) || !positive(o.quantity);
  byId('setup').hidden = !current.tradable || !available || ready;
  byId('setup-venue').textContent = venues[venue] + ' 尚未配置';
  byId('command').textContent = 'python3 -m abupy_ui.crypto --connect ' + venue + ' --port 8878';
  byId('pending').hidden = !pending;
  if (pending) {
    byId('pending-label').textContent = '上笔实盘提交结果待确认 · ' + instrument(pending) + ' · ' +
      verbs[pending.action] + ' ' + pending.quantity + ' ' + unit(pending) + ' @ ' + pending.price + ' USDT';
  }
  byId('query').disabled = busy;
  byId('dismiss').disabled = busy;
  byId('retry').disabled = !current.tradable || busy || !available?.[pending?.venue];
  for (const button of byId('actions').children) button.setAttribute('aria-pressed', String(button.value === action));
}

function setSelection() {
  if (byId('dialog').open) byId('dialog').close();
  action = actions[current.market][0];
  byId('price').value = '';
  byId('quantity').value = '';
  byId('actions').replaceChildren(...actions[current.market].map(value => {
    const b = document.createElement('button');
    b.type = 'button'; b.value = value; b.textContent = verbs[value];
    b.addEventListener('click', () => { action = value; sync(); });
    return b;
  }));
  for (const key of Object.keys(venues)) {
    document.getElementById(key + '-link').href = exchangeLink(key, current.symbol, current.market);
  }
  sync();
}

function summary(record) {
  return instrument(record) + ' · ' + verbs[record.action] + ' ' + record.quantity + ' ' +
    unit(record) + ' @ ' + record.price + ' USDT';
}

function renderOrders(orders) {
  byId('orders').replaceChildren(...orders.map(o => {
    const row = document.createElement('li');
    const title = document.createElement('b');
    title.textContent = summary(o);
    const status = document.createElement('small');
    const when = new Date(o.ts).toLocaleString('zh-CN', { hour12: false });
    status.textContent = when + ' · ' + labelStatus(o.status) + (o.orderId ? ' · ' + o.orderId : '');
    const msg = document.createElement('span');
    msg.textContent = o.message || '';
    const query = document.createElement('button');
    query.type = 'button'; query.textContent = '查询状态';
    query.addEventListener('click', () => lookup(o.id));
    row.append(title, status, msg, document.createElement('br'), query);
    return row;
  }));
  if (!orders.length) byId('orders').textContent = '暂无实盘委托';
}

function received(record) {
  if (record.id === pending?.id && record.status !== 'unknown') {
    sessionStorage.removeItem(storageKey);
    pending = null;
    byId('quantity').value = '';
  }
  byId('message').textContent = labelStatus(record.status) + ' · ' + summary(record) +
    (record.orderId ? ' · ' + record.orderId : '') + (record.message ? ' · ' + record.message : '');
}

async function refresh() {
  const seq = ++revision;
  try {
    const response = await fetch('/api/live', { cache: 'no-store' });
    if (!response.ok) throw Error();
    const state = await response.json();
    if (seq !== revision) return;
    available = state.venues;
    renderOrders(state.orders);
    const known = pending && state.orders.find(o => o.id === pending.id);
    if (known) received(known);
    byId('connection').textContent = '';
  } catch {
    if (seq !== revision) return;
    available = null;
    byId('connection').textContent = '实盘服务暂未连接，正在重试。';
  }
  sync();
}

async function lookup(id) {
  if (busy) return;
  busy = true; ++revision; sync();
  try {
    const response = await fetch('/api/live/status', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }) });
    const record = await response.json();
    if (!response.ok) throw Error(record.error || '查询失败，请稍后重试。');
    received(record);
    await refresh();
  } catch (error) {
    byId('message').textContent = error.message || '查询失败，请稍后重试。';
  } finally {
    busy = false; sync();
  }
}

function review(order) {
  if (!current.tradable || document.getElementById('live').hidden || busy || !available?.[order.venue]) return;
  reviewed = order;
  const rows = [
    ['交易所', venues[order.venue]], ['交易对', order.symbol + '/USDT · ' + marketNames[order.market]],
    ['方向', verbs[order.action]], ['限价', order.price + ' USDT'], ['数量', order.quantity + ' ' + unit(order)],
  ];
  if (order.market === 'perp') {
    rows.push(['保证金', terms(order)]);
    if (order.action.startsWith('open_')) rows.push(['单向持仓', '反向开仓会先抵销已有持仓']);
  }
  if (order.id) rows.push(['原委托编号', order.id]);
  byId('review').replaceChildren(...rows.map(([name, value]) => {
    const row = document.createElement('div');
    const key = document.createElement('dt'); key.textContent = name;
    const val = document.createElement('dd'); val.textContent = value;
    row.append(key, val); return row;
  }));
  byId('dialog').showModal();
}

async function confirm() {
  if (!current.tradable || document.getElementById('live').hidden || busy || !reviewed || !byId('dialog').open) return;
  const o = { ...reviewed, id: reviewed.id || crypto.randomUUID(), confirmed: true };
  reviewed = null;
  byId('dialog').close();
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(o));
  } catch {
    byId('message').textContent = '请允许浏览器保存本次会话的订单编号后重试。';
    return;
  }
  busy = true; ++revision; pending = o;
  byId('message').textContent = '正在提交至 ' + venues[o.venue] + '…';
  sync();
  try {
    const response = await fetch('/api/live/orders', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(o) });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 400 && result.error) {
        sessionStorage.removeItem(storageKey); pending = null;
        throw Error(result.error);
      }
      throw Error('提交结果待确认。请查询原委托。');
    }
    if (result.id !== o.id || !result.status) throw Error('提交结果待确认。请查询原委托。');
    received(result);
    await refresh();
  } catch (error) {
    byId('message').textContent = pending ? '提交结果待确认。请查询原委托，重试将沿用原编号。' : error.message;
  } finally {
    busy = false; sync();
  }
}

function initialize() {
  try { pending = JSON.parse(sessionStorage.getItem(storageKey)); } catch { pending = null; }
  byId('venue').addEventListener('change', () => { venue = byId('venue').value; setSelection(); });
  byId('use-price').addEventListener('click', () => {
    if (!current.tradable || current.state !== 'live' || Date.now() - current.quote.ts > 60000) return;
    const price = String(current.quote.price);
    if (!positive(price)) return;
    byId('price').value = price;
    sync();
  });
  byId('form').addEventListener('input', sync);
  byId('form').addEventListener('submit', e => { e.preventDefault(); if (!byId('preview').disabled) review(draft()); });
  byId('confirm').addEventListener('click', confirm);
  byId('cancel').addEventListener('click', () => byId('dialog').close());
  byId('dialog').addEventListener('close', () => { reviewed = null; });
  byId('query').addEventListener('click', () => { if (pending) lookup(pending.id); });
  byId('retry').addEventListener('click', () => { if (pending) review(pending); });
  byId('dismiss').addEventListener('click', () => {
    if (busy || !pending) return;
    const description = summary(pending);
    if (!window.confirm(description + '\n已在交易所核对这笔委托？关闭提示不会撤销订单。')) return;
    sessionStorage.removeItem(storageKey);
    pending = null;
    byId('quantity').value = '';
    byId('message').textContent = '已关闭待确认提示，可在交易所查看原委托。';
    sync();
  });
  refresh();
  setInterval(() => { if (!document.hidden && !busy && document.getElementById('live').offsetWidth) refresh(); }, 15000);
}

export function renderLive(selection) {
  const initial = !current;
  const changed = initial || selection.market !== current.market || selection.symbol !== current.symbol ||
    selection.tradable !== current.tradable;
  current = selection;
  if (initial) initialize();
  if (changed) setSelection();
  byId('use-price').disabled = selection.state !== 'live' || !selection.tradable;
  const note = selection.state === 'live' ? '' : venues[byId('venue').value] + ' 当前缺少实时报价，可手动输入限价。';
  byId('terms').textContent = note + terms({ ...selection, venue: byId('venue').value }) + '。';
}
