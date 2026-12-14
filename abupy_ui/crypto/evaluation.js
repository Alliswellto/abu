import { pollJson } from './feed.js';

const number = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fmt = value => Number.isFinite(value) ? number.format(value) : '—';
const pct = value => Number.isFinite(value) ? fmt(value) + '%' : '—';
const byId = id => document.getElementById(id);
const create = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
};
let stopForward, lastForward, ledger, chosenTab, qualificationKey, forwardGeneration = 0;
const fStamp = t => Number.isFinite(t) && t > 0 ? new Date(t).toLocaleString('zh-CN', {hour12: false}) : '—';

export function suspendResults() {
  ++forwardGeneration;
  stopForward?.();
  stopForward = null;
  ledger = null;
}

function selectResult(tabName) {
  for (const tab of document.querySelectorAll('[data-result]')) {
    const selected = tab.dataset.result === tabName;
    tab.setAttribute('aria-pressed', String(selected));
    byId(tab.dataset.result + '-result').hidden = !selected;
  }
  stopForward?.();
  stopForward = null;
  const seq = ++forwardGeneration;
  if (tabName !== 'forward') return;
  showForward(lastForward);
  const dual = ledger === 'dual90';
  stopForward = pollJson(dual ? '/api/dual-forward' : '/api/forward', data => {
    if (seq !== forwardGeneration) return;
    if (data.symbol !== 'BTC' || data.market !== 'perp' || data.venue !== 'okx' || data.profile !== ledger ||
        data.interval !== (dual ? '5m' : '1m') || (!dual && data.archived !== true)) {
      throw new Error('返回的账本与当前选择不符。');
    }
    lastForward = data;
    showForward(lastForward);
  }, message => { if (seq === forwardGeneration) showForward(lastForward, message); });
}

for (const button of document.querySelectorAll('[data-result]')) {
  button.addEventListener('click', () => { chosenTab = button.dataset.result; selectResult(chosenTab); });
}

function tradeList(trades, stamp, formatPrice) {
  const details = create('details', null, 'result-trades');
  details.append(create('summary', '平仓记录 · ' + trades.length));
  if (!trades.length) {
    details.append(create('p', '暂无已平仓交易。'));
    return details;
  }
  const list = create('ol');
  for (const tr of [...trades].reverse()) {
    const row = create('li');
    const title = create('b', (tr.direction === 'short' ? '空头' : '多头') + ' · 净盈亏 ' + fmt(tr.netPnl) + ' USDT');
    row.append(title, create('div', '入场 ' + stamp(tr.entryTime) + ' @ ' + formatPrice(tr.entryPrice)),
      create('div', '离场 ' + stamp(tr.exitTime) + ' @ ' + formatPrice(tr.exitPrice)),
      create('div', '数量 ' + tr.quantity + ' · 手续费 ' + fmt(tr.fees) + ' USDT'));
    if (tr.contracts != null) row.append(create('div', '合约 ' + tr.contracts + ' 张 · 资金费收支 ' +
      Number(tr.fundingCash || 0).toFixed(4) + ' USDT'));
    if (tr.entryReasons?.length) row.append(create('p', '入场理由 · ' + tr.entryReasons.join('、')));
    if (tr.reasons?.length) row.append(create('p', '离场理由 · ' + tr.reasons.join('、')));
    list.append(row);
  }
  details.append(list);
  return details;
}

function summaryMetrics(summary) {
  const dl = create('dl', null, 'result-metrics');
  const win = summary.tradeCount ? pct(summary.winRate) + '（' + summary.wins + '/' + summary.tradeCount + '）' : '暂无平仓（0 笔）';
  const values = [
    ['账户权益', fmt(summary.equity)], ['净盈亏', fmt(summary.pnl)], ['最大回撤', pct(summary.maxDrawdownPct)],
    ['胜率（胜 / 平仓）', win], ['已实现盈亏', fmt(summary.realizedPnl)], ['未实现盈亏', fmt(summary.unrealizedPnl)],
    ['手续费', fmt(summary.fees)], ['可用资金', fmt(summary.cash)], ['持仓敞口', fmt(summary.exposure)],
    ['累计滑点成本', fmt(summary.slippage)], ['收益率', pct(100 * summary.pnl / summary.initial)],
  ];
  if (Number.isFinite(summary.fundingCash)) values.push(['已结算资金费收支', summary.fundingCash.toFixed(4)]);
  if (summary.skippedMinSize) values.push(['不足最小张数', summary.skippedMinSize + ' 次']);
  for (const [direction, label] of [['long','多头'],['short','空头']]) {
    const side = summary.byDirection?.[direction];
    if (side) values.push([label + '胜率', side.tradeCount ? pct(side.winRate) + '（' + side.wins + '/' + side.tradeCount + '）' : '暂无平仓（0 笔）']);
  }
  for (const [label, value] of values) {
    const item = create('div');
    item.append(create('dt', label), create('dd', value));
    dl.append(item);
  }
  return dl;
}

function resultPanel(root, title, note, summary, trades, stamp, formatPrice) {
  const expanded = root.querySelector('details')?.open;
  root.replaceChildren(create('h4', title), create('p', note, 'result-note'));
  if (!summary) return;
  root.append(summaryMetrics(summary));
  const pos = summary.position;
  const holding = pos ? (pos.direction === 'short' ? '空头' : '多头') +
    (pos.entryTime ? ' · ' + stamp(pos.entryTime) : '') + ' · 入场价 ' + formatPrice(pos.entryPrice) +
    ' · 数量 ' + Number(pos.quantity.toPrecision(7)) + (pos.contracts == null ? '' : ' · ' + pos.contracts + ' 张') : '空仓';
  root.append(create('p', '当前持仓 · ' + holding, 'result-note'));
  const list = tradeList(trades, stamp, formatPrice);
  list.open = Boolean(expanded);
  root.append(list);
}

function qualificationSide(label, side, inScope, expanded) {
  const card = create('article', null, 'qualification-side');
  const heading = create('div', null, 'qualification-side-head');
  const passed = inScope && side?.passed === true;
  const status = passed ? '通过验证' : !inScope ? '观望 · 未验证'
    : side?.validation ? '观望 · 未达到 90% 门槛' : '观望 · 暂缺验证数据';
  heading.append(create('h4', label), create('strong', status, passed ? 'qualified' : 'observing'));
  card.append(heading);
  const reason = side?.reason?.replace(/^观望\s*·\s*/, '') || (passed ? '已满足样本外门槛。' : '暂无足够验证证据。');
  if (inScope) card.append(create('p', reason));
  const validation = inScope && side?.validation;
  if (validation) {
    const details = create('details');
    const summary = create('summary','验证明细');
    summary.setAttribute('aria-label', label + '验证明细');
    const metrics = create('dl');
    const samples = Number.isInteger(validation.trades) && Number.isInteger(validation.wins)
      ? validation.wins + ' / ' + validation.trades + ' 笔' : '—';
    for (const [name, value] of [
      ['扣费胜率', pct(validation.winRate)], ['胜 / 平仓', samples],
      ['单侧 95% 置信下限', pct(validation.lower95)], ['净盈亏 (USDT)', fmt(validation.netPnl)],
    ]) {
      const pair = create('div');
      pair.append(create('dt', name), create('dd', value));
      metrics.append(pair);
    }
    details.append(summary, create('p', '冻结候选独立回放 · 最终样本外检验'), metrics);
    details.open = expanded;
    card.append(details);
  }
  return card;
}

export function showQualification(isDual, qualification, error = '') {
  const root = byId('qualification');
  root.hidden = !isDual;
  if (!isDual) return;
  const key = error || JSON.stringify(qualification);
  if (key === qualificationKey) return;
  qualificationKey = key;
  const context = byId('qualification-context');
  const cards = byId('qualification-sides');
  const expanded = [...cards.children].map(card => card.querySelector('details')?.open);
  cards.replaceChildren();
  if (!qualification || error) {
    context.textContent = error ? '观望 · ' + error : '正在读取样本外验证结果…';
    return;
  }
  const scope = 'OKX · BTC / USDT 永续 · 5 分钟';
  const inScope = qualification.inScope === true;
  context.textContent = (inScope ? '验证范围 · ' : '当前选择未验证。研究范围 · ') + scope +
    ' · 多、空各自目标 ' + (qualification.target ?? 90) + '%' +
    (qualification.asOf ? ' · 样本早于 ' + qualification.asOf + ' 00:00 UTC' : '');
  cards.append(qualificationSide('做多', qualification.long, inScope, expanded[0]),
    qualificationSide('做空', qualification.short, inScope, expanded[1]));
}

export function showResults(selection, packet, stamp, formatPrice) {
  const research = ['native', 'timing'].includes(selection.profile);
  document.querySelector('.evaluation').hidden = research;
  if (research) {
    if (ledger) suspendResults();
    return;
  }
  const dual = selection.profile === 'dual90';
  const nextLedger = dual ? 'dual90' : 'baseline';
  if (nextLedger !== ledger) {
    ledger = nextLedger;
    lastForward = null;
    byId('forward-result').replaceChildren();
    document.querySelector('[data-result="forward"]').textContent = dual ? '前向模拟' : '封存对照';
    byId('research-costs').hidden = dual;
    selectResult(chosenTab || (dual ? 'forward' : 'history'));
  }
  const history = dual ? null : packet?.evaluation;
  const name = packet?.source || selection.venue?.toUpperCase() || '';
  const product = selection.market === 'perp' ? '永续' : selection.equity ? '美股' : '现货';
  const heading = [selection.profileLabel, name, selection.symbol, product, packet?.interval].filter(Boolean).join(' · ');
  let note = '正在读取历史回测。';
  if (dual) note = '多空资格见「验证明细」。选择历史策略复核可查看当前周期的 700 USDT 回测。';
  else if (selection.equity) note = '美股提供美元行情与策略信号。700 USDT 回测适用于加密市场。';
  else if (history) note = '历史 K 线回放 · 初始 ' + fmt(history.initial) + ' USDT · ' + stamp(history.from) + ' 至 ' + stamp(history.to);
  else if (packet) note = '此标的暂无可用回测。';
  resultPanel(byId('history-result'), heading, note, history, history?.trades || [], stamp, formatPrice);
}

function showForward(forward, error) {
  const dual = ledger === 'dual90';
  let fNote = '等待前向模拟账户数据。';
  if (error || forward?.error) fNote = '账本刷新失败 · ' + (error || forward.error) + (forward?.summary ? ' · 显示上次结果' : '');
  else if (forward && dual) fNote = (forward.status || '等待符合资格的收盘信号') +
    ' · 启动 ' + fStamp(forward.startedAt) + ' · 最近观察 ' + fStamp(forward.lastObservedAt);
  else if (forward) fNote = '封存时的账户记录 · 最后观察 ' + fStamp(forward.lastObservedAt);
  const execution = forward?.execution;
  if (dual && execution?.detail) fNote += ' · ' + execution.detail;
  if (dual && execution?.instrument) {
    const spec = execution.instrument;
    fNote += ' · 最小 ' + spec.minSz + ' 张 · 数量步长 ' + spec.lotSz + ' 张 · 价格档距 ' + spec.tickSz + ' USDT';
  }
  const fHeading = forward ? [String(forward.venue || 'okx').toUpperCase(), forward.symbol || 'BTC',
    forward.market === 'spot' ? '现货' : '永续', forward.interval || '1m'].join(' · ') : '独立前向账户';
  const title = dual ? '双向验证 · 700 USDT 前向模拟' : '已封存的原三因子对照';
  resultPanel(byId('forward-result'), title + ' · ' + fHeading, fNote, forward?.summary,
    forward?.trades || [], fStamp, fmt);
}
