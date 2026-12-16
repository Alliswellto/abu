// The laboratory reads an offline, versioned comparison. It has no order or forward endpoints.
import { showSwing, swingInterval, performance, ledger, duration, entryComparison, entryLedger } from './swing-lab.js';

const el = id => document.getElementById(id);
const node = (tag, text, style) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (style) n.className = style;
  return n;
};
const amount = n => Number.isFinite(n) ? n.toFixed(2) : '—';
const signed = n => (n > 0 ? '+' : '') + amount(n);
const color = n => n < 0 ? 'negative' : n > 0 ? 'positive' : '';
const wins = m => m.trades ? [m.wins, m.trades].join(' / ') + '  (' + amount(m.winRate) + '%)' : '无平仓';
const beforeCosts = m => m.netPnl + m.fees + m.slippage - m.fundingCash;
let report, study = document.querySelector('[data-lab][aria-pressed="true"]')?.dataset.lab || 'entry', generation = 0;
let cycleRound;
const cache = new Map();
const index = { entry: 0, cycle: 0, validation: 0, timing: 0, abu: 0, swing: 0, cost: 0 };

function currentReport() {
  if (study !== 'cycle') return report;
  return { third: report.refinement, fourth: report.rotation, fifth: report.confirmation }[cycleRound] ?? report;
}

function updateWindows() {
  const select = el('lab-window');
  select.replaceChildren(...currentReport().windows.map((sample, i) => {
    if (['entry', 'cycle', 'validation', 'timing'].includes(study)) return new Option(sample.label, i);
    if (study !== 'cost') return new Option(swingInterval(sample), i);
    const last = new Date(Date.parse(sample.end) - 86400000).toISOString().slice(0, 10);
    return new Option(sample.start + ' 至 ' + last, i);
  }));
  select.value = index[study];
  select.disabled = false;
  render();
}

function render() {
  index[study] = Number(el('lab-window').value);
  const selected = currentReport().windows[index[study]];
  if (study === 'entry') return showEntry(selected);
  if (study === 'cycle') return showCycle(selected);
  if (study === 'validation') return showValidation(selected);
  if (study === 'timing') return showTiming(selected);
  if (study === 'abu') return showAbu(selected);
  if (study === 'swing') return showSwing(el('lab-body'), selected, report);
  const { baseline: a, filtered: b, qualified, counts } = selected;
  const header = node('dl', null, 'lab-comparison');
  for (const [label, get, paint] of [
    ['过滤后净盈亏 · USDT', m => signed(m.netPnl), color(b.netPnl)],
    ['期末权益 · USDT', m => amount(m.equity)],
    ['手续费 + 滑点 · USDT', m => amount(m.fees + m.slippage)],
    ['最大回撤', m => amount(m.maxDrawdownPct) + '%'],
  ]) {
    const pair = node('div');
    pair.append(node('dt', label), node('dd', get(b), paint), node('span', '原规则  ' + get(a)));
    header.append(pair);
  }
  const grid = node('div', null, 'lab-grid');
  const performance = node('section', null, 'study');
  performance.append(node('h2', '成交与成本拆解'), node('p', '每组独立使用 ' + report.initial +
    ' USDT，两个合约共用资金，1 倍敞口，同时最多持有一仓。'));
  const table = node('table');
  const head = table.createTHead().insertRow();
  for (const name of ['指标', '原规则', '过滤后']) head.append(node('th', name));
  const body = table.createTBody();
  for (const [label, get, format] of [
    ['平仓笔数', m => m.trades, String],
    ['多单胜 / 平仓', m => m.byDirection.long, wins],
    ['空单胜 / 平仓', m => m.byDirection.short, wins],
    ['参考价盈亏', beforeCosts, signed],
    ['手续费', m => -m.fees, signed],
    ['滑点与报价取整', m => -m.slippage, signed],
    ['资金费收支', m => m.fundingCash, n => n.toFixed(4)],
    ['扣费净盈亏', m => m.netPnl, signed],
    ['平均每笔净盈亏', m => m.trades ? m.netPnl / m.trades : null, signed],
  ]) {
    const row = body.insertRow();
    row.insertCell().textContent = label;
    for (const metric of [a, b]) {
      const cell = row.insertCell();
      cell.textContent = format(get(metric));
      if (get === beforeCosts || label === '扣费净盈亏') cell.className = color(get(metric));
    }
  }
  performance.append(table, node('small', '金额单位为 USDT。参考价盈亏按相同持仓数量还原开平仓参考价。净盈亏已计入手续费、滑点和资金费。'));
  const filters = node('section', null, 'study');
  filters.append(node('h2', '信号筛选过程'), node('p', '以冻结的多空候选为起点，逐步加入波幅、小时趋势和离场冷却条件。'));
  for (const [label, n] of [
    ['原规则候选', counts.candidates],
    ['前一根 5m 波幅达标', counts.atrPassed],
    ['同时符合 1h 趋势', counts.trendPassed],
    ['实际模拟平仓', b.trades],
  ]) {
    const group = node('div', null, 'filter-bar');
    const caption = node('div');
    caption.append(node('span', label), node('strong', n));
    const meter = node('meter');
    meter.max = Math.max(1, counts.candidates);
    meter.value = n;
    meter.setAttribute('aria-label', label);
    group.append(caption, meter);
    filters.append(group);
  }
  filters.append(node('p', '要求前一根已收盘 5 分钟线的 ATR14 / 收盘价至少为 ' + amount(report.minAtrRatio * 100) +
    '%。最近完整小时的 MA5 与 MA20 排列、MA20 斜率都要与方向一致。'),
    node('p', '同币离场后冷却 ' + report.cooldownMinutes + ' 分钟，本段因此跳过 ' + counts.skippedCooldown +
    ' 次。持仓期间和同一时刻的其他候选也可能被跳过。'));
  const note = node('p', null, 'lab-note');
  note.append(node('strong', '按当前 90% 门槛回放'), document.createElement('br'),
    '获准信号 ' + counts.qualifiedSignals + ' 个，平仓 ' + qualified.trades + ' 笔，期末权益 ' + amount(qualified.equity) + ' USDT。',
    document.createElement('br'), '每段从 700 USDT 开始。过滤规则仅用于研究，未接入前向模拟或实盘。');
  filters.append(note);
  grid.append(performance, filters);
  el('lab-body').replaceChildren(header, grid);
}

function selectStudy(key) {
  study = key;
  for (const tab of document.querySelectorAll('[data-lab]')) {
    tab.setAttribute('aria-pressed', String(tab.dataset.lab === study));
  }
}

el('lab-window').addEventListener('change', render);
for (const button of document.querySelectorAll('[data-lab]')) {
  button.addEventListener('click', () => {
    if (button.dataset.lab === study) return;
    selectStudy(button.dataset.lab);
    loadStudy();
  });
}

export function openLab() {
  if (globalThis.location?.hash === '#lab' && new URLSearchParams(location.search).get('study') === 'cycle') {
    selectStudy('cycle');
  }
  return loadStudy();
}

async function loadStudy() {
  const seq = ++generation;
  const current = study;
  const select = el('lab-window');
  select.disabled = true;
  select.replaceChildren();
  el('lab-body').textContent = '正在读取研究结果…';
  try {
    let data = cache.get(current);
    if (!data) {
      const response = await fetch('/reports/' + current + '-study.json');
      if (!response.ok) throw Error();
      data = await response.json();
    }
    if (seq !== generation) return;
    const venue = { validation: 'multi', entry: 'Binance / OKX', cycle: 'Binance' }[current] || 'okx';
    const market = current === 'entry' ? data.market ?? 'perp' : data.market;
    if (data.venue !== venue || market !== 'perp' || !data.windows?.length) throw Error();
    report = data;
    if (current === 'cycle' && !cycleRound) {
      cycleRound = report.rotation?.windows?.length ? 'fourth' : report.refinement?.windows?.length ? 'third' : 'second';
      const query = new URLSearchParams(globalThis.location?.search);
      if (query.get('study') === 'cycle') {
        const requested = query.get('round');
        const available = { third: report.refinement, fourth: report.rotation, fifth: report.confirmation };
        if (available[requested]?.windows?.length) cycleRound = requested;
        const i = currentReport().windows.findIndex(w => String(w.year) === query.get('window'));
        if (i >= 0) index.cycle = i;
      }
    }
    updateWindows();
    cache.set(current, data);
    if (current === 'entry') await loadFlow(data, seq);
  } catch {
    if (seq !== generation) return;
    cache.delete(current);
    const retry = node('button', '重新读取');
    retry.onclick = loadStudy;
    el('lab-body').replaceChildren('研究结果暂不可用。', retry);
  }
}

async function loadFlow(data, seq) {
  const host = el('flow-study');
  host.replaceChildren(node('div', '正在读取币安独立回放…', 'study'));
  try {
    let flow = data.flow;
    if (!flow) {
      const response = await fetch('/reports/flow-study.json');
      if (!response.ok) throw Error();
      flow = await response.json();
    }
    if (seq !== generation) return;
    if (!flow.windows?.length) throw Error();
    host.replaceChildren(flowPanel(flow));
    data.flow = flow;
  } catch {
    if (seq !== generation) return;
    delete data.flow;
    const message = node('div', '币安独立回放暂不可用。', 'study');
    const retry = node('button', '重新读取币安回放');
    retry.onclick = () => loadFlow(data, seq);
    message.append(retry);
    host.replaceChildren(message);
  }
}

function fundingNote(w) {
  const days = (w.end - w.start) / 86400000;
  const source = w.source ? w.source + ' · ' : '';
  return node('p', source + swingInterval(w) + '（' + days + ' 天）。每段、每组独立从 ' + report.initial +
    ' USDT 开始，组内所有交易共用这笔本金。金额均为 USDT。', 'scope-note');
}

function compareQuarters(current) {
  const samples = report.windows.filter(w => w.source === 'Binance' && w.end - w.start <= 92 * 86400000)
    .sort((a,b) => a.start - b.start);
  if (!samples.length) return null;
  const box = node('section', null, 'study quarters');
  const heading = node('div', null, 'review-head');
  const toggle = node('input');
  toggle.type = 'checkbox';
  const check = node('label');
  check.append(toggle, ' 每季去掉最大一笔盈利');
  heading.append(node('h2', '币安季度净盈亏 · USDT'), check);
  const result = node('div');
  const compare = () => {
    const field = toggle.checked ? 'withoutBest' : 'netPnl';
    result.replaceChildren(...Object.keys(current.variants).map(key => {
      const group = node('div', null, 'quarter-row');
      const label = node('div');
      const positives = samples.filter(sample => sample.variants[key][field] > 0).length;
      label.append(node('strong', current.variants[key].label),
        node('small', positives + ' / ' + samples.length + ' 季盈利'));
      group.append(label);
      for (const sample of samples) {
        const date = new Date(sample.start);
        const period = date.getUTCFullYear() + ' Q' + (1 + Math.floor(date.getUTCMonth()/3));
        const net = sample.variants[key][field];
        const btn = node('button');
        btn.type = 'button';
        btn.append(node('small', period), node('b', signed(net), color(net)));
        btn.setAttribute('aria-pressed', String(sample === current));
        btn.setAttribute('aria-label', '查看 ' + period + ' ' + sample.variants[key].label + ' 复盘 ' + signed(net));
        btn.onclick = () => {
          const omitted = toggle.checked;
          el('lab-window').value = report.windows.indexOf(sample);
          render();
          const input = el('lab-body').querySelector('.quarters input');
          input.checked = omitted;
          input.dispatchEvent(new Event('change'));
          const select = el('validation-ledger');
          select.value = key;
          select.dispatchEvent(new Event('change'));
          select.scrollIntoView({ block: 'center' });
        };
        group.append(btn);
      }
      return group;
    }));
  };
  toggle.onchange = compare;
  compare();
  box.append(heading, node('p', '点击季度查看逐笔成交。各季度独立使用 700 USDT，剔除盈利仅改变本表，原始账本保留全部成交。'), result);
  return box;
}

function showValidation(w) {
  const entries = Object.entries(w.variants);
  const [firstKey, first] = entries[0];
  const intro = fundingNote(w);
  intro.append(' 以下为历史模拟扣费净盈亏，重叠区间不可相加。');
  const cards = node('dl', null, 'lab-comparison validation-cards');
  function add(label, m) {
    const card = node('div');
    card.append(node('dt', label), node('dd', signed(m.netPnl), color(m.netPnl)),
      node('span', '期末 ' + amount(report.initial + m.netPnl) + ' · 回撤 ' + amount(m.maxDrawdownPct) + '%'));
    cards.append(card);
  }
  for (const [, v] of entries) add(v.label, v);
  add('空仓', { netPnl: 0, maxDrawdownPct: 0 });
  add('等额持有 ' + w.symbols.join(' 和 '), w.hold);

  const panel = node('section', null, 'study validation-compare');
  const table = node('table');
  const head = table.createTHead().insertRow();
  for (const name of ['指标', ...entries.map(([, v]) => v.label)]) head.append(node('th', name));
  const body = table.createTBody();
  for (const [label, get, format] of [
    ['平仓笔数', v => v.trades, String],
    ['平均持仓', v => v.trades ? v.avgHoldMinutes : null, duration],
    ['每笔净盈亏', v => v.trades ? v.perTrade : null, signed],
    ['手续费与滑点', v => v.fees + v.slippage, amount],
    ['资金费收支', v => v.fundingCash, signed],
    ['累计净盈亏', v => v.netPnl, signed],
    ['剔除最大盈利后', v => v.withoutBest, signed],
  ]) {
    const row = body.insertRow();
    row.insertCell().textContent = label;
    for (const [, v] of entries) {
      const value = get(v);
      const cell = row.insertCell();
      cell.textContent = format(value);
      if (format === signed) cell.className = color(value);
    }
  }
  panel.append(node('h2', '去掉最赚钱的一笔，还能盈利吗？'), table,
    node('p', '最后一行从净盈亏中扣除最大一笔盈利，其余成交保持不变。'),
    node('p', w.note, 'lab-note'));
  const grid = node('div', null, 'lab-grid');
  grid.append(performance(w, firstKey, first.label), panel);
  const quarters = compareQuarters(w);
  el('lab-body').replaceChildren(intro, cards, grid, ...(quarters ? [quarters] : []),
    ledger(first, w.variants, 'validation-ledger'));
}

function resultCards(variants, primary, showCosts = false, badge = '主方案') {
  const cards = node('dl', null, 'lab-comparison timing-cards');
  for (const v of variants) {
    const card = node('div');
    const label = node('dt', v.label);
    if (v === primary) label.append(node('b', badge));
    card.append(label, node('dd', signed(v.netPnl), color(v.netPnl)),
      node('span', '期末 ' + amount(v.equity) + ' · 回撤 ' + amount(v.maxDrawdownPct) + '%'),
      node('span', '平仓 ' + v.trades + ' 笔 · 每笔 ' + (v.trades ? signed(v.perTrade) : '—')),
      node('span', '手续费与滑点 ' + amount(v.fees + v.slippage)));
    if (showCosts) {
      card.append(node('span', '价差盈亏 ' + signed(v.grossPnl) + ' · 资金费 ' + signed(v.fundingCash)),
        node('span', v.gate.passed ? '通过前序检验 · 仅供研究' : '未通过前序检验 · 已拦截'));
    } else {
      card.append(node('span', '平均持仓 ' + (v.trades ? duration(v.avgHoldMinutes) : '—')));
    }
    cards.append(card);
  }
  return cards;
}

function changeRound(round, current) {
  if (round === cycleRound) return;
  cycleRound = round;
  const windows = currentReport().windows;
  // Match an unavailable period by the nearest start, including the extra December window.
  const distance = w => Math.abs(w.start - current.start);
  const match = windows.find(w => w.year === current.year) ??
    windows.reduce((a, b) => distance(b) < distance(a) ? b : a);
  index.cycle = windows.indexOf(match);
  updateWindows();
  el('cycle-' + round).focus?.({ preventScroll: true });
}

function showCycle(w) {
  const intro = fundingNote({ symbols: ['BTC', 'ETH'], source: report.venue, ...w });
  if (currentReport() !== report) intro.append(' ', w.note);
  intro.append(' 卡片显示历史模拟累计净盈亏，未接入交易账户。');
  const results = node('div');
  if (report.primary === 'cycle') {
    renderCycle(results, w, report.primary);
    el('lab-body').replaceChildren(intro, results);
    return;
  }
  const heading = node('div', null, 'lab-picker cycle-picker');
  const picker = node('div', null, 'switch');
  picker.setAttribute('role', 'group');
  picker.setAttribute('aria-label', '选择持仓量研究轮次');
  const rounds = {
    first: { label: '第一轮 · 增减仓', keys: ['cycle', 'control', 'build', 'unwind'] },
    second: { label: '第二轮 · 双币同向', keys: [report.primary, 'cycle', 'alignedPrice', 'exit'] },
  };
  if (report.refinement?.windows?.length) {
    rounds.third = { label: '第三轮 · 多空分开', keys: [report.refinement.primary, 'baseline', 'guard', 'longOnly'] };
  }
  if (report.rotation?.windows?.length) {
    rounds.fourth = { label: '第四轮 · 滚动筛选', keys: ['fast', 'pulse', 'quiet', 'volume', 'baseline'] };
  }
  if (report.confirmation?.windows?.length) {
    rounds.fifth = { label: '第五轮 · 放量复核', keys: ['rising', 'agree', 'cool', 'pulse', 'baseline'] };
  }
  for (const [round, { label }] of Object.entries(rounds)) {
    const button = node('button', label);
    button.type = 'button';
    button.id = 'cycle-' + round;
    button.setAttribute('aria-pressed', String(round === cycleRound));
    button.addEventListener('click', () => changeRound(round, w));
    picker.append(button);
  }
  heading.append(picker, intro);
  const order = rounds[cycleRound].keys;
  const keys = w.primary ? [w.primary, ...order.filter(key => key !== w.primary)] : order;
  if (cycleRound === 'third' && w.variants.lock) {
    keys.push('lock');
    intro.append(' 查看原回放结果后追加了「' + w.variants.lock.label + '」作对照，仍需独立验证。');
  }
  if (keys.length > 4) results.className = 'cycle-extra';
  const variants = Object.fromEntries(keys.map(key => [key, w.variants[key]]));
  const first = cycleRound === 'first';
  renderCycle(results, { ...w, variants, note: first ? w.firstNote : w.note,
    stress: first ? w.firstStress : w.stress }, keys[0]);
  el('lab-body').replaceChildren(heading, results);
}

function cycleSelection(w) {
  const { years, scores, selected, counts } = w.selection;
  const box = node('div', null, 'cycle-selection');
  const list = node('dl');
  for (const [key, v] of Object.entries(w.variants)) {
    if (!Number.isFinite(scores[key])) continue;
    const item = node('div');
    const title = node('dt', v.label);
    const count = counts?.[key];
    if (Number.isInteger(count)) {
      title.append(node('small', '多单 ' + count + ' 笔' + (count < 30 ? ' · 样本不足' : '')));
    }
    item.append(title, node('dd', signed(scores[key]), color(scores[key])));
    list.append(item);
  }
  box.append(node('h3', years.join('、') + ' 年保守评分 · USDT'),
    node('p', '本期选用「' + w.variants[selected].label + '」。逐年取去掉最大盈利单、提高手续费、延迟数据、' +
      '交换同分钟优先顺序四项中最低净额，再算三年平均值。只在累计多单 ≥ 30 笔的组里选最高分。'), list);
  return box;
}

function cycleStress(w) {
  const box = node('div', null, 'cycle-stress');
  const table = node('table');
  const head = table.createTHead().insertRow();
  head.append(node('th', '方案'), node('th', '费率 0.15%'), node('th', '滞后 15 分钟'));
  const body = table.createTBody();
  const rows = w.stresses ? Object.entries(w.variants).map(([key, v]) => [v.label, w.stresses[key]]) :
    [['主方案', w.stress]];
  if (w.variants.lock && w.lockStress) rows.push([w.variants.lock.label, w.lockStress]);
  const tests = ['fee', 'delay'];
  if (w.stresses) {
    tests.push('reverse');
    head.append(node('th', 'ETH 优先'));
  }
  const joint = w.stresses?.[w.primary]?.joint;
  if (joint) {
    tests.push('joint');
    head.append(node('th', '增费与滞后'));
  }
  for (const [label, runs] of rows) {
    const row = body.insertRow();
    row.insertCell().textContent = label;
    for (const key of tests) {
      const run = runs[key];
      const cell = row.insertCell();
      cell.append(run.trades + ' 笔 · ', node('span', signed(run.netPnl), color(run.netPnl)));
      if (w.stresses) cell.append(node('small', '回撤 ' + amount(run.maxDrawdownPct) + '%'));
    }
  }
  let note = w.stresses ?
    '依次测试单边手续费升至 0.15%、参考数据改用 15 分钟前的记录、同一分钟两币同类触价时改为 ETH 优先。开盘触价仍先于盘中触价。' :
    '每次只改变一项。单边手续费从 0.10% 升至 0.15%，或改用 15 分钟前的持仓量和同期价格。';
  if (joint) note += '最后一列同时采用 0.15% 单边手续费和 15 分钟数据滞后。';
  box.append(node(w.stresses ? 'h2' : 'h3', '压力测试 · 扣费净盈亏（USDT）'), node('p', note), table);
  return box;
}

function quarterTable(w) {
  const panel = node('section', null, 'study rotation-stress');
  panel.id = 'cycle-quarters';
  const box = node('div', null, 'cycle-quarters');
  const table = node('table');
  const keys = Object.keys(w.variants);
  const header = table.createTHead().insertRow();
  header.append(node('th', '平仓季度'), ...keys.map(k => node('th', w.variants[k].label)));
  const body = table.createTBody();
  const first = new Date(w.start).getUTCFullYear();
  for (const i of w.quarters[keys[0]].keys()) {
    const row = body.insertRow();
    row.insertCell().textContent = (first + Math.floor(i / 4)) + ' Q' + (1 + i % 4);
    for (const k of keys) {
      const value = w.quarters[k][i];
      const cell = row.insertCell();
      cell.textContent = signed(value);
      cell.className = color(value);
    }
  }
  box.append(table);
  panel.append(node('h2', '跨年账户 · 季度已实现盈亏（USDT）'),
    node('p', '按 UTC 平仓时间计入整笔净收益，未计季末浮盈浮亏。首季从 1 月 3 日起，末季截至 12 月 13 日。'), box);
  return panel;
}

function renderCycle(results, w, primary) {
  const main = w.variants[primary];
  const variants = Object.values(w.variants);
  const chart = performance(w, primary, main.label);
  if (currentReport() === report) {
    const benchmark = v => signed(v.netPnl) + ' USDT，最大回撤 ' + amount(v.maxDrawdownPct) + '%';
    chart.append(node('p', '同期' + w.previous.label + '平仓 ' + w.previous.trades + ' 笔，净盈亏 ' +
      benchmark(w.previous) + '。等额持有净盈亏 ' + benchmark(w.hold) + '。空仓收益为 0。', 'lab-note'),
      node('p', w.note));
  }
  const details = node('details');
  details.append(node('summary', '回放方法与限制'), ...currentReport().notes.map(note => node('p', note)));
  if (w.selection) chart.append(cycleSelection(w));
  if (w.stress && !w.stresses) chart.append(cycleStress(w));
  chart.append(details);

  const panel = node('section', null, 'study validation-compare cycle-compare');
  const table = node('table');
  const head = table.createTHead().insertRow();
  head.append(node('th', '指标 · USDT'), ...variants.map(v => node('th', v.label)));
  const body = table.createTBody();
  for (const [name, get, format = signed] of [
    ['多单胜 / 平仓', v => v.byDirection.long, wins],
    ['多单净盈亏', v => v.byDirection.long.netPnl],
    ['空单胜 / 平仓', v => v.byDirection.short, wins],
    ['空单净盈亏', v => v.byDirection.short.netPnl],
    ['价差盈亏', v => v.grossPnl ?? beforeCosts(v)],
    ['手续费', v => -v.fees],
    ['滑点与取整', v => -v.slippage],
    ['资金费收支', v => v.fundingCash, n => (n > 0 ? '+' : '') + n.toFixed(4)],
    ['扣费净盈亏', v => v.netPnl],
    ['剔除最大盈利后', v => v.withoutBest],
  ]) {
    const row = body.insertRow();
    row.insertCell().textContent = name;
    for (const v of variants) {
      const value = get(v);
      const cell = row.insertCell();
      cell.textContent = format(value);
      if (format === signed) cell.className = color(value);
    }
  }
  const comparison = node('div', null, 'cycle-table');
  comparison.append(table);
  panel.append(node('h2', '多空表现与交易成本'), comparison,
    node('small', '最后一行从扣费净盈亏中减去最大一笔盈利，其余成交保持不变。'));
  const grid = node('div', null, 'lab-grid');
  grid.append(chart, panel);
  const badge = cycleRound === 'fifth' ? '探索组' : cycleRound === 'fourth' && !w.selection ? '参考组' : '主方案';
  results.replaceChildren(resultCards(variants, main, false, badge), grid);
  if (w.stresses) {
    const stress = node('section', null, 'study rotation-stress');
    stress.append(cycleStress(w));
    results.append(stress);
  }
  if (w.quarters) results.append(quarterTable(w));
  results.append(ledger(main, w.variants, 'cycle-ledger'));
}

function showEntry(w) {
  const main = w.variants.model;
  const keys = ['model', ...Object.keys(w.variants).filter(k => k !== 'model')];
  const intro = node('p', w.source + ' · ' + swingInterval(w) + '。每组每段从 ' + report.initial +
    ' USDT 开始。同期等额持有 ' + signed(w.hold.netPnl) + ' USDT，空仓为 0。卡片和逐笔记录按原规则扣费回放，未应用前序拦截。', 'scope-note');
  const panel = node('section', null, 'study entry-control');
  const table = node('table');
  const header = table.createTHead().insertRow();
  for (const title of ['入场方案', '随机中位数', '净额差', '胜出轮数']) header.append(node('th', title));
  const body = table.createTBody();
  const details = node('details');
  details.append(node('summary', '随机入场分布与研究说明'));
  for (const key of keys) {
    const v = w.variants[key];
    const result = entryComparison(v, key);
    const row = body.insertRow();
    row.insertCell().textContent = v.label;
    if (result.reason) {
      const cell = row.insertCell();
      cell.colSpan = 3;
      cell.textContent = result.reason;
      continue;
    }
    row.insertCell().textContent = signed(result.median);
    row.insertCell().textContent = signed(result.delta);
    row.insertCell().textContent = result.beaten;
    details.append(node('p', v.label + ' · ' + result.description));
  }
  for (const note of report.notes || []) details.append(node('p', note));
  panel.append(node('h2', '与同笔数随机入场比较'), table,
    node('p', '净额差按扣费净额减去随机中位数计算。胜过随机组仍可能亏损。'),
    node('p', w.note, 'lab-note'), details);
  const grid = node('div', null, 'lab-grid');
  grid.append(performance(w, 'model', main.label), panel);
  // Switching the main comparison must not reset the independent Binance year or its open trade.
  const flow = el('flow-study') ?? node('div');
  flow.id = 'flow-study';
  el('lab-body').replaceChildren(intro, resultCards(keys.map(k => w.variants[k]), main, true), grid, flow, entryLedger(w.variants));
}

function flowPanel({ windows, notes = [], passed, initial = report.initial }) {
  const panel = node('details', null, 'study flow-panel');
  panel.id = 'flow-panel';
  panel.open = true;
  const heading = node('div', null, 'review-head');
  const year = node('select');
  year.id = 'flow-window';
  year.setAttribute('aria-label', '选择币安回放年份');
  year.append(...windows.map((w, i) => new Option(w.label, i)));
  heading.append(node('p', '币安独立历史回放，每组从 ' + initial + ' USDT 开始。收益不可与上方窗口相加。'), year);
  if (passed === false) heading.firstElementChild.append(' 两期检验未通过，未启用交易。');
  const results = node('div', null, 'flow-results');
  const note = node('p', null, 'lab-note');
  const review = node('details');
  review.id = 'flow-review';
  const trades = node('div');
  review.append(node('summary', '查看币安逐笔成交与理由'), trades);
  function mountLedger() {
    if (!review.open || trades.firstElementChild) return;
    const { variants } = windows[year.value];
    trades.append(ledger(variants.flow, variants, 'flow-ledger'));
  }
  review.addEventListener('toggle', mountLedger);
  function refresh() {
    const w = windows[year.value];
    const table = node('table');
    const head = table.createTHead().insertRow();
    const variants = [w.variants.public, w.variants.price, w.variants.flow];
    head.append(node('th', '指标 · USDT'), ...variants.map(v => node('th', v.label)));
    const body = table.createTBody();
    for (const [label, get, format] of [
      ['放行 / 反向', v => v.armed + ' / ' + v.flips, String],
      ['模拟成交笔数', v => v.trades, String],
      ['扣费净盈亏', v => v.netPnl, signed],
      ['平均每笔净额', v => v.trades ? v.perTrade : null, signed],
      ['最大回撤', v => v.maxDrawdownPct, n => amount(n) + '%'],
      ['剔除最大盈利后', v => v.withoutBest, signed],
    ]) {
      const row = body.insertRow();
      row.insertCell().textContent = label;
      for (const v of variants) {
        const n = get(v);
        const cell = row.insertCell();
        cell.textContent = format(n);
        if (format === signed) cell.className = color(n);
      }
    }
    const { count, flips, publicMean, flowMean, delta } = w.paired;
    const paired = node('div', null, 'flow-paired');
    const reverse = Number.isInteger(flips) ? '，其中反向 ' + flips + ' 个' : '';
    paired.append(node('h3', '同一批点位 · 单次平均净额（USDT）'),
      node('p', '加入主动成交后，模型放行且后续数据完整的点位有 ' + count + ' 个' + reverse +
        '。每次独立用 ' + initial + ' USDT 试单，未触发计 0。点位可能重叠，均值不能累加为账户收益。'));
    const means = node('dl');
    for (const [label, n] of [['参考方向', publicMean], ['成交数据模型', flowMean], ['模型减参考', delta]]) {
      const value = Number.isFinite(n) ? (n > 0 ? '+' : '') + n.toFixed(4) : '—';
      const item = node('div');
      item.append(node('dt', label), node('dd', value, color(n)));
      means.append(item);
    }
    paired.append(means);
    const comparison = node('div');
    comparison.append(node('p', swingInterval(w) + ' · ' + w.observations + ' 个候选信号'), table,
      node('p', '反向指放行后选择与原信号相反的方向。放行后仍需触价才可能成交。'));
    results.replaceChildren(comparison, paired);
    note.textContent = w.note;
    if (w.directionAudit?.count) {
      const { count, means, disagreements } = w.directionAudit;
      note.append(' 另测全部 ' + count + ' 个时点，忽略观望建议时，两个模型有 ' + disagreements +
        ' 次方向不同。逐次独立试单均值（U）为原方向 ' + signed(means.public) + '、价量 ' +
        signed(means.price) + '、加入主动成交 ' + signed(means.flow) + '。');
    }
    trades.replaceChildren();
    mountLedger();
  }
  year.addEventListener('change', refresh);
  refresh();
  panel.append(node('summary', '参考信号再判断 · 币安独立回放'), heading, results, note);
  if (notes.length) {
    const methodology = node('details');
    methodology.append(node('summary', '回放方法与限制'), ...notes.map(text => node('p', text)));
    panel.append(methodology);
  }
  panel.append(review);
  return panel;
}

function showTiming(w) {
  const main = w.variants[report.primary];
  const variants = [main, ...Object.values(w.variants).filter(v => v !== main)];
  const cards = resultCards(variants, w.training === null ? null : main);
  const comparison = node('section', null, 'study');
  const winners = variants.filter(v => v.netPnl > 0).map(v => v.label);
  comparison.append(node('h2', '哪些方案跑赢了空仓？'),
    node('p', winners.length ? '扣费后盈利的方案有' + winners.join('、') + '。' : '所有方案均未超过空仓收益。'));
  const refs = node('table');
  const head = refs.createTHead().insertRow();
  for (const label of ['基准', '累计净盈亏', '最大回撤']) head.append(node('th', label));
  const body = refs.createTBody();
  const holdLabel = w.symbols.length === 1 ? '持有 ' + w.symbols[0] : '等额持有';
  for (const [name, pnl, dd] of [['空仓', 0, 0], [holdLabel, w.hold.netPnl, w.hold.maxDrawdownPct]]) {
    const row = body.insertRow();
    row.insertCell().textContent = name;
    row.insertCell().append(node('span', signed(pnl), color(pnl)));
    row.insertCell().textContent = amount(dd) + '%';
  }
  const {touch, close} = w.variants;
  const timing = node('p', '5 分钟触价相对收盘确认的净盈亏差额为 ');
  const delta = touch.netPnl - close.netPnl;
  timing.append(node('span', signed(delta), color(delta)), ' USDT。');
  comparison.append(refs, timing, node('p', w.selector), node('p', w.note, 'lab-note'));
  const grid = node('div', null, 'lab-grid');
  grid.append(performance(w, report.primary, main.label), comparison);
  const intro = fundingNote(w);
  intro.append(' 卡片显示累计净盈亏，已计手续费、滑点和资金费。重叠区间不可相加。');
  const caution = node('p', '历史模拟按预设价位检查盘中触发。1 分钟 K 线无法还原分钟内的价格先后顺序，实际成交可能不同。', 'scope-note');
  el('lab-body').replaceChildren(intro, cards, grid, caution, ledger(main, w.variants));
}

function showAbu(w) {
  const main = w.variants.ump, old = w.variants.previous;
  const cards = node('dl', null, 'lab-comparison');
  for (const [label, value, detail] of [
    ['原版组合累计净盈亏', main.netPnl, '期末权益 ' + amount(main.equity)],
    ['上版小时突破', old.netPnl, '组合相对上版 ' + signed(main.netPnl - old.netPnl)],
    ['等额持有 BTC 和 ETH', w.hold.netPnl, '最大回撤 ' + amount(w.hold.maxDrawdownPct) + '%'],
    ['随机方向中位数', w.random.medianPnl, '随机对照 ' + w.random.runs + ' 轮，' + w.random.positiveCount + ' 轮盈利'],
  ]) {
    const card = node('div');
    card.append(node('dt', label), node('dd', signed(value), color(value)), node('span', detail));
    cards.append(card);
  }
  const comparison = node('section', null, 'study');
  const rules = node('table', null, 'rules-grid');
  const head = rules.createTHead().insertRow();
  for (const label of ['规则', '笔数', '净盈亏', '每笔', '回撤']) head.append(node('th', label));
  const body = rules.createTBody();
  for (const m of Object.values(w.variants)) {
    const row = body.insertRow();
    row.insertCell().textContent = m.label;
    row.insertCell().textContent = m.trades;
    row.insertCell().append(node('span', signed(m.netPnl), color(m.netPnl)));
    row.insertCell().textContent = signed(m.perTrade);
    row.insertCell().textContent = amount(m.maxDrawdownPct) + '%';
  }
  comparison.append(node('h2', '每加一层，收益怎么变？'), node('p',
    '用 ABU ' + report.runtime.abupy + ' 的 20 根突破与 5/20 双均线寻找入场。合并后依次加入均线、MACD 和 RSI 确认，再用主裁过滤。'),
    rules, node('p', '最后一行为主方案。参考价盈亏 ' + signed(beforeCosts(main)) + '，手续费 ' + amount(main.fees) +
    '，滑点与取整 ' + amount(main.slippage) + '，资金费收支 ' + signed(main.fundingCash) + '。空仓净盈亏为 0。'));
  const judge = node('section', null, 'study');
  const stats = w.ump;
  const control = node('table');
  const cols = control.createTHead().insertRow();
  for (const label of ['随机对照', '中位数', '主方案胜出']) cols.append(node('th', label));
  const results = control.createTBody();
  for (const [name, series] of [['随机多空', w.random], ['随机筛选', w.randomFilter]]) {
    const row = results.insertRow();
    row.insertCell().textContent = name;
    row.insertCell().textContent = signed(series.medianPnl);
    row.insertCell().textContent = series.strictlyBeaten + ' / ' + series.runs + ' 轮';
  }
  const side = (label, m) => label + ' ' + m.wins + ' 胜 / ' + m.trades + ' 笔，净额 ' + signed(m.netPnl);
  judge.append(node('h2', '主裁选出的信号有优势吗？'),
    node('p', stats.enabled ? '主裁使用此前 ' + stats.trained + ' 笔完结交易作为训练样本。指标确认 ' + stats.candidates +
      ' 个候选，主裁否决 ' + stats.blocked + ' 个。持仓与冷却也会限制入场。' :
      '历史训练样本不足，本段只使用指标确认。'),
    control, node('p', '随机多空保留入场时点并随机选方向。随机筛选按币种和方向保留同样数量的候选，再逐分钟回放。胜出轮数只用于事后比较。'),
    node('p', side('多单', main.byDirection.long) + '。' + side('空单', main.byDirection.short) +
      '。仅为历史研究，未接入交易。', 'lab-note'));
  const grid = node('div', null, 'lab-grid');
  grid.append(comparison, judge);
  const intro = fundingNote(w);
  const minutes = main.fills.reduce((sum, f) => sum + (f.exitTime - f.entryTime) / 60000, 0);
  intro.append(' 原版组合平仓 ' + main.trades + ' 笔，平均每笔净盈亏 ' + signed(main.perTrade) +
    '，累计持仓 ' + duration(minutes) + '，手续费与滑点合计 ' + amount(main.fees + main.slippage) + '。');
  el('lab-body').replaceChildren(cards, intro, grid, performance(w, 'ump'), ledger(main));
}
