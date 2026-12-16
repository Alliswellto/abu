// Frozen historical reports only. No feed, account, or order requests.
const usd = n => Number.isFinite(n) ? n.toFixed(2) : '—';
const sign = n => (n > 0 ? '+' : '') + usd(n);
const tone = n => n > 0 ? 'positive' : n < 0 ? 'negative' : '';
const spansYears = (start, end) => new Date(start).getUTCFullYear() !== new Date(end - 1).getUTCFullYear();
const day = (t, year = false) => new Date(t).toISOString().slice(year ? 0 : 5, 10);
const time = (t, year = false) => new Date(t).toISOString().slice(year ? 0 : 5, 16).replace('T', ' ');
const exitName = { target: '止盈', stop: '止损', timeout: '到时', target_gap: '跳空止盈',
  stop_gap: '跳空止损', window_end: '区间结束', abu_exit: 'ABU 离场', guard: '利润回吐',
  lock: '利润保护价', lock_gap: '跳空回补' };
function node(tag, text, cls) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text != null) item.textContent = text;
  return item;
}
function table(labels, items) {
  const t = node('table');
  const head = t.createTHead().insertRow();
  for (const label of labels) head.append(node('th', label));
  const body = t.createTBody();
  for (const cells of items) {
    const row = body.insertRow();
    for (const value of cells) row.insertCell().append(value);
  }
  return t;
}
const pnl = n => node('span', sign(n), tone(n));

export function swingInterval(w) {
  return w.symbols.join(' + ') + '　' + day(w.start, true) + ' 至 ' + day(w.end - 1, spansYears(w.start, w.end));
}

export function duration(minutes) {
  if (!Number.isFinite(minutes) || minutes < 0) return '—';
  if (minutes > 0 && minutes < 1) return '不足 1 分钟';
  const total = Math.round(minutes);
  if (total < 60) return total + ' 分钟';
  return Math.floor(total / 60) + ' 小时' + (total % 60 ? ' ' + total % 60 + ' 分钟' : '');
}

// Compare net outcomes only when the control used the same number of trades.
export function entryComparison({ trades, netPnl, random }, key) {
  if (!trades) return { reason: '无平仓' };
  if (key === 'trail') return { reason: '不适用 60 分钟对照' };
  if (!random || (random.trades != null && random.trades !== trades)) return { reason: '无法匹配同笔数' };
  return {
    median: random.medianPnl,
    delta: netPnl - random.medianPnl,
    beaten: random.strictlyBeaten + ' / ' + random.runs,
    description: '第 10 至 90 百分位为 ' + sign(random.p10Pnl) + ' 至 ' + sign(random.p90Pnl) +
      ' USDT，随机组 ' + random.runs + ' 轮中 ' + random.positiveCount + ' 轮盈利。'
  };
}

export function equityAt(curve, at) {
  let equity = curve[0][1];
  for (const [t, value] of curve) {
    if (t > at) break;
    equity = value;
  }
  return equity;
}

function plot(w, primary, comparison, primaryLabel) {
  const box = node('div', null, 'equity-plot');
  const curves = [comparison.closedCurve, primary.closedCurve];
  const balances = curves.flat().map(p => p[1]);
  const floor = Math.floor(Math.min(...balances) / 5) * 5;
  const cap = Math.max(floor + 5, Math.ceil(Math.max(...balances) / 5) * 5);
  const withYear = spansYears(w.start, w.end);
  const x = t => (t - w.start) / (w.end - w.start) * 1000;
  const y = value => (cap - value) / (cap - floor) * 200;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 1000 200');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  for (let i = 0; i <= 4; i++) {
    const tick = node('span', (cap - (cap - floor) * i / 4).toFixed(1), 'y-tick');
    tick.style.top = i * 25 + '%';
    box.append(tick);
  }
  for (const [index, points] of curves.entries()) {
    const path = document.createElementNS(svg.namespaceURI, 'path');
    const steps = points.slice(1).map(([t, v]) => 'H' + x(t) + 'V' + y(v));
    path.setAttribute('d', 'M0 ' + y(points[0][1]) + steps.join(''));
    path.setAttribute('class', index ? 'primary-path' : 'reference-path');
    path.setAttribute('vector-effect', 'non-scaling-stroke');
    svg.append(path);
  }
  const at = node('span', null, 'curve-marker');
  box.tabIndex = 0;
  box.setAttribute('role', 'slider');
  box.setAttribute('aria-label', '已平仓权益，左右键逐笔查看');
  const times = [...new Set(curves.flat().map(p => p[0]))].sort((a,b) => a-b);
  box.setAttribute('aria-valuemin', 0);
  box.setAttribute('aria-valuemax', times.length - 1);
  let index = times.length - 1;
  const values = node('div', null, 'curve-values');
  function inspect(stamp) {
    const t = Math.max(w.start, Math.min(w.end, stamp));
    at.style.left = x(t) / 10 + '%';
    index = times.findLastIndex(ts => ts <= t);
    box.setAttribute('aria-valuenow', index);
    values.replaceChildren(node('span', t === w.end ? '期末' : time(t, withYear)),
      node('b', primaryLabel + ' ' + usd(equityAt(primary.closedCurve, t)), 'curve-primary'),
      node('b', comparison.label + ' ' + usd(equityAt(comparison.closedCurve, t)), 'curve-reference'));
    box.setAttribute('aria-valuetext', Array.from(values.children, n => n.textContent).join('，'));
  }
  box.addEventListener('keydown', event => {
    if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
    event.preventDefault();
    if (event.key === 'Home') index = 0;
    else if (event.key === 'End') index = times.length - 1;
    else index += event.key === 'ArrowRight' ? 1 : -1;
    inspect(times[Math.max(0, Math.min(index, times.length - 1))]);
  });
  box.append(svg, at);
  const dates = node('div', null, 'curve-dates');
  const intervals = withYear ? 2 : 4;
  for (let i = 0; i <= intervals; i++) {
    dates.append(node('span', day(w.start + (w.end - w.start - 1) * i / intervals, withYear)));
  }
  box.addEventListener('pointermove', e => {
    const rect = box.getBoundingClientRect();
    inspect(w.start + (w.end - w.start) * (e.clientX - rect.left) / rect.width);
  });
  box.addEventListener('pointerleave', () => inspect(w.end));
  inspect(w.end);
  const root = node('div', null, 'curve-block');
  root.append(values, box, dates);
  return root;
}

export function performance(w, primaryKey, primaryLabel = '主方案') {
  const main = w.variants[primaryKey];
  const panel = node('section', null, 'study');
  const title = node('div', null, 'review-head');
  const select = node('select');
  select.setAttribute('aria-label', '选择对照规则');
  const options = Object.entries(w.variants).filter(([key]) => key !== primaryKey);
  select.append(...options.map(([key, v]) => new Option('对比 · ' + v.label, key)));
  title.append(node('h2', '已平仓权益 · USDT'));
  if (options.length > 1) title.append(select);
  const chart = node('div');
  const note = node('p');
  function draw() {
    const reference = w.variants[select.value];
    chart.replaceChildren(plot(w, main, reference, primaryLabel));
    note.textContent = primaryLabel + '相对「' + reference.label + '」净盈亏差额 ' +
      sign(main.netPnl - reference.netPnl) + ' USDT，最大回撤差额 ' +
      sign(main.maxDrawdownPct - reference.maxDrawdownPct) + ' 个百分点。';
  }
  select.addEventListener('change', draw);
  draw();
  panel.append(title, chart, note, node('small', '曲线在平仓时更新。最大回撤另含持仓期间的分钟估值。'));
  return panel;
}

function controls(w, primaryKey) {
  const panel = node('section', null, 'study');
  const t = table(['规则', '笔数', '净盈亏', '每笔', '回撤'], Object.entries(w.variants).map(([key,v]) =>
    [key === primaryKey ? node('strong', '主方案') : v.label, v.trades, pnl(v.netPnl), sign(v.perTrade), usd(v.maxDrawdownPct) + '%']));
  t.className = 'rules-grid';
  panel.append(node('h2', '五组对照 · USDT'), t, node('p',
    '基准沿用上轮过滤。新入场看小时通道突破和量能，新退出按小时波幅设止损，止盈距离为止损的两倍，最长持有 12 小时。'),
    node('p', '主方案在两项改动之上，限制每笔计划风险。所有组均计入手续费、滑点和资金费。', 'lab-note'));
  return panel;
}

function diagnostics(w, primary) {
  const panel = node('section', null, 'study');
  const selector = node('select');
  selector.setAttribute('aria-label', '选择入场信号来源');
  selector.append(new Option('小时突破', 'hourly'), new Option('上轮过滤', 'base'));
  const heading = node('div', null, 'review-head');
  heading.append(node('h2', '同一批入场，持有多久'), selector);
  const body = node('div');
  function render() {
    const rows = w.horizons[selector.value];
    body.replaceChildren(table(['固定持有', '方向正确', '扣费净赢', '毛均值', '净均值'],
      rows.map(h => [h.hours + ' 小时', h.grossWins + '/' + h.samples, h.netWins + '/' + h.samples,
        sign(h.grossBps), pnl(h.netBps)])));
  }
  selector.addEventListener('change', render);
  render();
  panel.append(heading, body, node('p', '均值以基点计，1 基点为 0.01%。每笔独立按 1 倍敞口测算，仅取后续满 12 小时的信号，允许重叠，忽略止盈止损和冷却。'));
  const exits = node('section', null, 'study');
  exits.append(node('h2', '主方案离场拆解'),
    table(['离场原因', '平仓', '净赢', '净盈亏 · USDT'],
      primary.exits.map(r => [exitName[r.reason], r.trades, r.wins, pnl(r.netPnl)])),
    node('p', '实际超预算 ' + primary.risk.breaches + ' 笔 · 单笔最大实际亏损 ' +
      primary.risk.maxLossPct.toFixed(4) + '%', primary.risk.breaches ? 'risk-breach' : ''),
    node('p', '手续费 ' + usd(primary.fees) + '，滑点及取整 ' + usd(primary.slippage) +
      '，资金费净收支 ' + primary.fundingCash.toFixed(4) + ' USDT。'));
  return [panel, exits];
}

function entryBreakdown(v) {
  const box = node('div', null, 'entry-breakdown');
  if (v.gate) {
    const gate = node('p', null, 'entry-gate');
    gate.append(node('strong', '前序成本检验'), ' · ', v.gate.reason);
    if (v.screened) {
      gate.append(node('strong', '本段筛选后 ' + v.screened.trades + ' 笔，净盈亏 ' + sign(v.screened.netPnl) + ' USDT。'));
    }
    box.append(gate);
  }
  if (!v.trades) return box;

  const summary = node('div');
  summary.append(node('h3', v.label + ' · 未筛选全部 ' + v.trades + ' 笔平仓的每笔平均值（USDT）'));
  const amounts = node('dl', null, 'entry-averages');
  for (const [label, total] of [['价差盈亏', v.grossPnl], ['手续费', -v.fees], ['滑点与取整', -v.slippage],
                                ['资金费收支', v.fundingCash], ['净盈亏', v.netPnl]]) {
    const item = node('div');
    const value = (total > 0 ? '+' : '') + (total / v.trades).toFixed(4);
    item.append(node('dt', label), node('dd', value, tone(total)));
    amounts.append(item);
  }
  summary.append(amounts);
  if (Number.isInteger(v.grossWins) && Number.isInteger(v.erased)) {
    summary.append(node('p', '扣费前价差盈利 ' + v.grossWins + ' 笔，其中 ' + v.erased +
      ' 笔计入成本后持平或亏损。全部平仓中净盈利 ' + v.wins + ' 笔。'));
  }
  box.append(summary);
  if (v.feeScenarios?.length) {
    const scenarios = node('div', null, 'entry-scenarios');
    scenarios.append(node('h3', '假设费率回放'),
      table(['手续费假设', '平仓笔数', '净盈亏 · USDT'],
        v.feeScenarios.map(s => [s.label, s.trades, pnl(s.netPnl)])),
      node('p', '各组按假设手续费重新计算仓位，未读取实际账户费率。'));
    box.append(scenarios);
  }
  return box;
}

export function entryLedger(variants) {
  return ledger(variants.pullback ?? variants.model, variants, 'entry-ledger', entryBreakdown);
}

export function ledger(main, variants, selectorId = 'timing-ledger', breakdown = null) {
  const panel = node('section', null, 'study fill-review');
  if (!variants) {
    panel.append(node('h2', '主方案逐笔复盘 · ' + main.fills.length + ' 笔'), fillList(main));
    return panel;
  }
  const heading = node('div', null, 'review-head');
  const select = node('select');
  select.id = selectorId;
  select.setAttribute('aria-label', '选择逐笔复盘方案');
  for (const [key, v] of Object.entries(variants)) {
    select.append(new Option(v.label + ' · ' + v.trades + ' 笔', key, false, v === main));
  }
  heading.append(node('h2', '逐笔复盘'), select);
  const content = node('div', null, 'timing-fills');
  function refresh() {
    const selected = variants[select.value];
    content.replaceChildren();
    if (breakdown) content.append(breakdown(selected));
    if (!selected.trades) {
      content.append(node('p', '当前方案本段无模拟平仓，可切换到其他方案查看逐笔成交与理由。'));
      return;
    }
    const direction = (name, side) => name + ' ' + side.trades + ' 笔，净额 ' + sign(side.netPnl);
    const stats = node('p', direction('多单', selected.byDirection.long) + '。' +
      direction('空单', selected.byDirection.short) + '。');
    if (!breakdown) stats.append('手续费和滑点合计 ' + usd(selected.fees + selected.slippage) +
      '，资金费收支 ' + sign(selected.fundingCash) + ' USDT。');
    content.append(stats, fillList(selected));
  }
  select.addEventListener('change', refresh);
  refresh();
  panel.append(heading, content);
  return panel;
}

// A reference-price profit is before slippage, fees and signed funding.
function grossFromFill(f) {
  return f.netPnl + f.fees + f.slippage - f.fundingCash;
}

function fillList(main) {
  if (!main.fills.length) return node('p','本段无模拟平仓。');
  const curve = main.closedCurve;
  const withYear = curve?.length && spansYears(curve[0][0], curve.at(-1)[0]);
  const panel = node('div');
  const filters = node('div', null, 'fill-filters');
  const side = node('select'), result = node('select'), list = node('div', null, 'fills');
  side.setAttribute('aria-label', '选择成交方向');
  result.setAttribute('aria-label', '选择盈亏');
  side.append(new Option('全部方向', ''), new Option('多单', 'long'), new Option('空单', 'short'));
  result.append(new Option('全部结果', ''), new Option('盈利', 'positive'), new Option('亏损', 'negative'), new Option('超预算', 'breach'));
  const showGross = Number.isInteger(main.erased);
  if (showGross) result.append(new Option('扣费后转亏或持平', 'erased'));
  const summary = node('span');
  filters.append(side, result, summary);
  function render() {
    const fills = main.fills.filter(f => {
      if (side.value && f.direction !== side.value) return false;
      if (result.value === 'erased') return grossFromFill(f) > 1e-8 && f.netPnl <= 0;
      if (result.value === 'breach') return f.overBudget;
      return !result.value || tone(f.netPnl) === result.value;
    }).reverse();
    summary.textContent = fills.length + ' 笔 · 合计 ' + sign(fills.reduce((total,f) => total + f.netPnl, 0)) + ' USDT';
    list.replaceChildren(...fills.map(f => {
      const details = node('details');
      const title = node('summary');
      title.append(node('span', time(f.entryTime, withYear)), node('b', f.symbol + (f.direction === 'long' ? ' 多' : ' 空')),
        node('span', exitName[f.exitReason] + (f.overBudget ? ' · 超额' : '')), pnl(f.netPnl));
      details.append(title);
      if (showGross) {
        details.append(node('p', '参考价差 ' + sign(grossFromFill(f)) + '　扣费净额 ' + sign(f.netPnl) + ' USDT'));
      }
      if (Number.isFinite(f.signalTime) && Number.isFinite(f.reference)) {
        details.append(node('p', '信号生效 ' + time(f.signalTime, withYear) + '　入场参考价 ' + Number(f.reference.toPrecision(9)) +
          '　持仓 ' + duration((f.exitTime - f.entryTime) / 60000)));
      }
      details.append(node('p', '开仓 ' + time(f.entryTime, withYear) + ' @ ' + f.entryPrice +
        '　平仓 ' + time(f.exitTime, withYear) + ' @ ' + f.exitPrice + '　' + f.contracts + ' 张'),
        node('p', '止损参考价 ' + usd(f.stopPrice) + (f.targetPrice === null ? '　不设固定止盈' : '　止盈参考价 ' + usd(f.targetPrice)) +
          '　计划风险 ' + f.plannedRisk.toFixed(4) + ' USDT'),
        node('p', '预算 ' + f.budget.toFixed(4) + ' USDT　实际亏损 ' +
          Math.max(0, -f.netPnl).toFixed(4) + ' USDT（' + f.actualLossPct.toFixed(4) + '%）' +
          (f.overBudget ? '　已超预算' : ''), f.overBudget ? 'risk-breach' : ''),
        node('p', '手续费 ' + usd(f.fees) + '　滑点及取整 ' + usd(f.slippage) +
          '　资金费收支 ' + f.fundingCash.toFixed(4) + ' USDT'));
      const reasons = node('ul');
      reasons.append(...f.reasons.map(r => node('li',r)));
      details.append(reasons);
      return details;
    }));
    if (!fills.length) list.append(node('p','没有符合筛选条件的成交。'));
    else list.firstElementChild.open = true;
  }
  side.addEventListener('change', render);
  result.addEventListener('change', render);
  render();
  panel.append(filters, list);
  return panel;
}

export function showSwing(root, w, report) {
  const main = w.variants[report.primary];
  const header = node('dl', null, 'lab-comparison');
  const add = (label, value, hint, cls) => {
    const block = node('div');
    block.append(node('dt', label), node('dd', value, cls), node('span', hint));
    header.append(block);
  };
  add('主方案净盈亏 · USDT', sign(main.netPnl), '期末权益 ' + usd(main.equity), tone(main.netPnl));
  add('最大回撤', usd(main.maxDrawdownPct) + '%', '单笔风险预算 ' + report.riskPct + '%');
  for (const [key, label] of [['long', '多单'], ['short', '空单']]) {
    const m = main.byDirection[key];
    add(label + '净盈亏 · USDT', sign(m.netPnl), '净赢 ' + m.wins + ' / 平仓 ' + m.trades, tone(m.netPnl));
  }
  const grid = node('div', null, 'lab-grid');
  grid.append(performance(w, report.primary), controls(w, report.primary), ...diagnostics(w, main));
  const intro = node('p', null, 'scope-note');
  intro.textContent = (w.symbols.length === 1 ? 'ETH 单币复核，与同段双币组合共享 ETH 行情。' :
    'BTC 与 ETH 共用一仓。') + '主方案为小时突破、波幅退出和风险预算。跳空及资金费可能扩大实际损失。本实验未接入前向模拟或实盘。';
  root.replaceChildren(header, intro, grid, ledger(main));
}
