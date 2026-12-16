import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { entryLedger, ledger, performance, swingInterval } from '../swing-lab.js';

// Minimal DOM for the lab's tables, charts, selects and change events.
class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tag = tag;
    this.children = [];
    this.text = '';
    this.style = {};
  }
  setAttribute(name, value) { this[name] = value; }
  find(value, attribute = 'id') {
    if (this[attribute] === value) return this;
    for (const child of this.children) {
      const match = child.find?.(value, attribute);
      if (match) return match;
    }
  }
  get firstElementChild() { return this.children[0]; }
  get textContent() { return this.text + this.children.map(n => n.textContent ?? n).join(' '); }
  set textContent(text) { this.text = text; this.children = []; }
  append(...nodes) {
    this.children.push(...nodes);
    if (this.tag === 'select') this.value = (this.children.find(n => n.selected) || this.children[0])?.value;
  }
  replaceChildren(...nodes) { this.textContent = ''; this.append(...nodes); }
  add(tag) { const item = new Element(tag); this.append(item); return item; }
  createTHead() { return this.add('thead'); }
  createTBody() { return this.add('tbody'); }
  insertRow() { return this.add('tr'); }
  insertCell() { return this.add('td'); }
}

function installDOM(t) {
  const body = new Element('div'), window = new Element('select');
  const find = id => id === 'lab-body' ? body : id === 'lab-window' ? window : body.find(id);
  globalThis.document = { createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag),
    querySelector: () => null, querySelectorAll: () => [], getElementById: find };
  globalThis.Option = class extends Element {
    constructor(label, value, _, selected) {
      super('option');
      Object.assign(this, { textContent: label, value, selected });
    }
  };
  t.after(() => { delete globalThis.document; delete globalThis.Option; });
  return find;
}

test('cross-year reviews include UTC years on the chart, signals and both fill times', t => {
  installDOM(t);
  const start = Date.UTC(2025, 0, 3), end = Date.UTC(2026, 11, 14);
  const year = Date.UTC(2026, 0, 1);
  const fill = { symbol: 'ETH', entryTime: year-60000, exitTime: year+60000, signalTime: year-300000,
    entryPrice: 100, exitPrice: 101, reference: 100, direction: 'long', contracts: 1, exitReason: 'timeout',
    plannedRisk: 1, budget: 2, actualLossPct: 0, fees: .1, slippage: .1, fundingCash: 0, netPnl: .8, reasons: ['模拟'] };
  const main = { label: '跨年', netPnl: .8, maxDrawdownPct: 0,
    closedCurve: [[start, 700], [fill.exitTime, 700.8], [end, 700.8]], fills: [fill] };
  const w = { start, end, symbols: ['BTC', 'ETH'], variants: { main, other: { ...main, label: '对照' } } };
  assert.match(swingInterval(w), /2025-01-03 至 2026-12-13/);
  assert.match(swingInterval({ ...w, end: year }), /2025-01-03 至 12-31/);
  const chart = performance(w, 'main');
  const dates = chart.find('curve-dates', 'className');
  assert.match(dates.textContent, /2025-01-03.*2026-12-13/);
  const slider = chart.find('slider', 'role');
  slider.dispatchEvent(Object.assign(new Event('keydown'), { key: 'ArrowLeft' }));
  assert.match(slider['aria-valuetext'], /2026-01-01 00:01/);
  const list = ledger(main).find('fills', 'className');
  assert.match(list.firstElementChild.firstElementChild.textContent, /2025-12-31 23:59/);
  assert.match(list.textContent, /信号生效 2025-12-31 23:55.*开仓 2025-12-31 23:59.*平仓 2026-01-01 00:01/);
});

test('entry selection defaults to pullback and refreshes costs, counts, scenarios and gates together', t => {
  installDOM(t);
  const sides = { long: { trades: 1, netPnl: 2 }, short: { trades: 1, netPnl: -3 } };
  const fill = { symbol: 'BTC', entryTime: 300000, exitTime: 600000, entryPrice: 100,
    exitPrice: 103, stopPrice: 96, targetPrice: 108, direction: 'long', contracts: 1, exitReason: 'timeout',
    plannedRisk: 1, budget: 2, actualLossPct: 0, fees: 1.5, slippage: 1, fundingCash: 0, netPnl: 2, reasons: ['试算'] };
  const pullback = { label: '顺势回踩', trades: 2, grossWins: 2, erased: 1, wins: 1,
    grossPnl: 4, fees: 3, slippage: 2, fundingCash: 0, netPnl: -1,
    byDirection: sides, fills: [fill, { ...fill, direction: 'short', netPnl: -3 }],
    gate: { passed: false, reason: '此前样本不足' }, screened: { trades: 0, netPnl: 0 },
    feeScenarios: [{ label: '测试费率', trades: 3, netPnl: 2.34 }] };
  const model = { ...pullback, label: '模型', grossPnl: 10, netPnl: 5, grossWins: 1, erased: 0,
    fills: [{ ...fill, netPnl: 8 }, { ...fill, direction: 'short', netPnl: -3 }],
    screened: { trades: 2, netPnl: 5 },
    feeScenarios: [], gate: { passed: true, reason: '达到研究门槛' } };
  const empty = { ...model, label: '零成交', trades: 0, fills: [], screened: { trades: 0, netPnl: 0 },
    gate: { passed: false, reason: '无样本' } };
  const variants = { model, pullback, empty };
  const root = entryLedger(variants);
  const select = root.children[0].children.find(n => n.id === 'entry-ledger');
  assert.equal(select.value, 'pullback');
  assert.match(root.textContent, /此前样本不足/);
  assert.match(root.textContent, /筛选后 0 笔，净盈亏 0\.00/);
  assert.match(root.textContent, /\+2\.0000.*-1\.5000.*-1\.0000.*-0\.5000/);
  assert.match(root.textContent, /价差盈利 2 笔.*1 笔.*净盈利 1 笔/);
  assert.match(root.textContent, /测试费率.*3.*\+2\.34/);
  select.value = 'model';
  select.dispatchEvent(new Event('change'));
  assert.match(root.textContent, /达到研究门槛/);
  assert.match(root.textContent, /筛选后 2 笔，净盈亏 \+5\.00/);
  assert.match(root.textContent, /\+5\.0000.*\+2\.5000/);
  assert.doesNotMatch(root.textContent, /此前样本不足|测试费率/);
  select.value = 'empty';
  select.dispatchEvent(new Event('change'));
  assert.match(root.textContent, /无样本/);
  assert.doesNotMatch(root.textContent, /每笔平均|NaN|Infinity/);
  const report = JSON.parse(readFileSync(new URL('../reports/entry-study.json', import.meta.url)));
  for (const w of report.windows) {
    for (const v of Object.values(w.variants)) {
      const review = entryLedger({ pullback: v });
      const panel = review.children[1].children.at(-1);
      const filter = panel.children[0].children[1];
      filter.value = 'erased';
      filter.dispatchEvent(new Event('change'));
      assert.equal(panel.children[1].children.filter(n => n.tag === 'details').length, v.erased);
      if (v.erased) assert.match(panel.textContent, /参考价差.*扣费净额/);
    }
  }
  const other = ledger(model, variants, 'validation-ledger');
  assert.equal(other.children[0].children[1].value, 'model');
  assert.doesNotMatch(other.textContent, /达到研究门槛|每笔平均/);
});

test('entry loads Binance separately, retries locally and opens only the selected year and ledger', async t => {
  const find = installDOM(t);
  const { openLab } = await import('../lab.js');
  const data = JSON.parse(readFileSync(new URL('../reports/entry-study.json', import.meta.url)));
  const sample = data.windows[0].variants.pullback;
  const one = { ...sample, trades: 1, armed: 4, flips: 1, netPnl: 1.25, perTrade: 1.25, withoutBest: 0,
    label: '成交模型', fills: [{ ...sample.fills[0], reasons: ['模型理由'] }] };
  const reference = { ...one, label: '参考', fills: [{ ...one.fills[0], reasons: ['参考理由'] }] };
  const empty = { ...one, trades: 0, netPnl: 0, fills: [] };
  const options = { public: reference, price: { ...one, label: '价格模型' }, flow: one };
  const first = { label: '2025', start: 0, end: 86400000, symbols: ['BTC', 'ETH'], note: '第一年', observations: 25,
    variants: options, paired: { count: 4, flips: 1, publicMean: -0.35, flowMean: 0.0012, delta: 0.3512 } };
  const second = { ...first, label: '2026', note: '第二年', variants: { ...options, flow: empty },
    paired: { count: 0, publicMean: null, flowMean: null, delta: null } };
  const flow = { windows: [first, second], notes: ['方法说明'] };
  const requests = [];
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  globalThis.fetch = async url => {
    requests.push(url);
    return { ok: requests.length !== 2, json: async () => url.includes('entry') ? data : flow };
  };
  await openLab();
  const originalLedger = find('entry-ledger');
  assert.equal(originalLedger.value, 'pullback');
  assert.match(find('flow-study').textContent, /暂不可用/);
  await find('flow-study').firstElementChild.firstElementChild.onclick();
  assert.equal(find('entry-ledger'), originalLedger);
  const panel = find('flow-panel');
  assert.equal(panel.open, true);
  assert.match(panel.textContent, /收益不可与上方窗口相加.*25 个候选.*4 \/ 1/);
  assert.match(panel.textContent, /4 个，其中反向 1 个.*-0\.3500.*\+0\.0012.*\+0\.3512.*第一年.*方法说明/);
  assert.equal(find('flow-ledger'), undefined);
  const review = find('flow-review');
  review.open = true;
  review.dispatchEvent(new Event('toggle'));
  assert.equal(find('flow-ledger').value, 'flow');
  assert.match(review.textContent, /模型理由/);
  assert.doesNotMatch(review.textContent, /参考理由/);
  function select(id, value) {
    const control = find(id);
    control.value = value;
    control.dispatchEvent(new Event('change'));
  }
  select('flow-ledger', 'public');
  assert.match(review.textContent, /参考理由/);
  select('flow-window', '1');
  assert.match(panel.textContent, /点位有 0 个.*—.*第二年.*无模拟平仓/);
  assert.doesNotMatch(panel.textContent, /第一年|参考理由|模型理由|NaN|null/);
  assert.equal(find('entry-ledger'), originalLedger);
  select('lab-window', '1');
  assert.equal(find('flow-window').value, '1');
  assert.equal(find('flow-panel'), panel);
  await openLab();
  assert.deepEqual(requests, ['/reports/entry-study.json', '/reports/flow-study.json', '/reports/flow-study.json']);
});

test('an outstanding Binance request does not block entry or update another study', async t => {
  const find = installDOM(t);
  const cost = new Element('button');
  cost.dataset = { lab: 'cost' };
  document.querySelectorAll = () => [cost];
  const { openLab } = await import('../lab.js?independent');
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  const requests = [];
  let release;
  globalThis.fetch = async url => {
    requests.push(url);
    if (url === '/reports/flow-study.json') return new Promise(resolve => { release = resolve; });
    return { ok: true, json: async () => JSON.parse(readFileSync(new URL('..' + url, import.meta.url))) };
  };
  const pending = openLab();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(find('entry-ledger').value, 'pullback');
  assert.match(find('flow-study').textContent, /正在读取/);
  cost.dispatchEvent(new Event('click'));
  await new Promise(resolve => setImmediate(resolve));
  release({ ok: false });
  await pending;
  assert.match(find('lab-body').textContent, /成交与成本拆解/);
  assert.equal(find('flow-study'), undefined);
  assert.deepEqual(requests, ['/reports/entry-study.json', '/reports/flow-study.json', '/reports/cost-study.json']);
});

test('cycle deep link defaults to the rolling study and scopes charts, stress and trades by round and year', async t => {
  const find = installDOM(t);
  const tabs = ['entry', 'cycle', 'cost'].map(lab => Object.assign(new Element('button'), { dataset: { lab } }));
  document.querySelectorAll = () => tabs;
  globalThis.location = new URL('http://localhost:8876/?study=cycle#lab');
  t.after(() => { delete globalThis.location; });
  const { openLab } = await import('../lab.js?cycle');
  const data = JSON.parse(readFileSync(new URL('../reports/cycle-study.json', import.meta.url)));
  const requests = [];
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  globalThis.fetch = async url => {
    requests.push(url);
    return { ok: true, json: async () => url.includes('cycle') ? data :
      JSON.parse(readFileSync(new URL('..' + url, import.meta.url))) };
  };
  await openLab();
  assert.deepEqual(tabs.map(tab => tab['aria-pressed']), ['false', 'true', 'false']);
  const select = find('lab-window');
  const body = find('lab-body');
  function checkRound(w, keys, note, stress) {
    const ledger = find('cycle-ledger');
    assert.equal(ledger.value, keys[0]);
    assert.deepEqual(ledger.children.map(option => option.value), keys);
    const cards = body.find('lab-comparison timing-cards', 'className').children;
    assert.equal(cards.length, keys.length);
    for (const [i, key] of keys.entries()) assert.ok(cards[i].textContent.includes(w.variants[key].label));
    const table = body.find('cycle-table', 'className').firstElementChild;
    const columns = table.firstElementChild.firstElementChild.children.slice(1);
    assert.deepEqual(columns.map(c => c.textContent), keys.map(key => w.variants[key].label));
    const chart = body.find('选择对照规则', 'aria-label');
    assert.deepEqual(chart.children.map(option => option.value), keys.slice(1));
    for (const key of keys.slice(1)) {
      chart.value = key;
      chart.dispatchEvent(new Event('change'));
      const comparison = w.variants[key];
      assert.ok(body.textContent.includes(comparison.label + ' ' + comparison.closedCurve.at(-1)[1].toFixed(2)));
    }
    const main = w.variants[keys[0]];
    const exploratory = keys[0] === 'rising';
    const context = exploratory ? [data.confirmation.notes[0]] :
      w.stresses ? [data.rotation.notes[0]] : keys[0] === 'split' ? [data.refinement.notes[0]] :
      [data.notes[0], '同期顺势回踩', w.hold.netPnl.toFixed(2)];
    for (const value of [note, ...context, main.withoutBest.toFixed(2), main.fundingCash.toFixed(4)]) {
      assert.ok(body.textContent.includes(value), value);
    }
    const sensitivity = body.find('cycle-stress', 'className');
    assert.match(sensitivity.textContent, /0\.15%.*15 分钟前/);
    const runs = w.stresses ? [] : [stress.fee, stress.delay];
    if (w.stresses) {
      assert.match(sensitivity.textContent, /同一分钟.*ETH 优先.*开盘/);
      const scenarios = ['fee', 'delay', 'reverse'];
      if (exploratory) {
        scenarios.push('joint');
        assert.match(sensitivity.textContent, /同时.*0\.15%.*15 分钟/);
        assert.doesNotMatch(sensitivity.textContent, /每次只改变一项/);
      } else {
        assert.doesNotMatch(sensitivity.textContent, /增费与滞后/);
      }
      const rows = sensitivity.find('tbody', 'tag').children;
      assert.equal(rows.length, keys.length);
      for (const [i, key] of keys.entries()) {
        const [name, ...cells] = rows[i].children;
        assert.equal(name.textContent, w.variants[key].label);
        assert.equal(cells.length, scenarios.length);
        for (const [j, scenario] of scenarios.entries()) {
          const run = w.stresses[key][scenario];
          const text = cells[j].textContent;
          for (const value of [run.trades + ' 笔', run.netPnl.toFixed(2), run.maxDrawdownPct.toFixed(2) + '%']) {
            assert.ok(text.includes(value), value);
          }
        }
      }
    }
    if (keys.includes('lock')) {
      assert.match(body.textContent, /查看原回放结果后追加.*仍需独立验证/);
      assert.ok(sensitivity.textContent.includes(w.variants.lock.label));
      runs.push(w.lockStress.fee, w.lockStress.delay);
    }
    for (const run of runs) {
      assert.ok(sensitivity.textContent.includes(run.trades + ' 笔'));
      assert.ok(sensitivity.textContent.includes(run.netPnl.toFixed(2)));
    }
    for (const key of keys) {
      ledger.value = key;
      ledger.dispatchEvent(new Event('change'));
      const { fills } = w.variants[key];
      if (fills.length) {
        const list = body.find('fills', 'className');
        assert.ok(list.textContent.includes(fills[0].reasons[0]));
        for (const [reason, label] of [['guard', '利润回吐'], ['lock', '利润保护价'], ['lock_gap', '跳空回补']]) {
          const marked = list.children.filter(row => row.firstElementChild.textContent.includes(label));
          assert.equal(marked.length, fills.filter(f => f.exitReason === reason).length);
        }
      } else {
        assert.match(body.textContent, /本段无模拟平仓/);
      }
      assert.doesNotMatch(body.textContent, /undefined|NaN|Infinity/);
    }
  }
  const third = data.refinement.windows;
  if (data.rotation) {
    const fourth = data.rotation.windows;
    assert.equal(find('cycle-fourth')['aria-pressed'], 'true');
    assert.equal(fourth[select.value].year, 202600);
    assert.deepEqual(select.children.map(option => option.textContent), fourth.map(w => w.label));
    if (data.confirmation) {
      const fifth = data.confirmation.windows;
      assert.equal(find('cycle-fifth')['aria-pressed'], 'false');
      assert.equal(find('cycle-fifth').textContent, '第五轮 · 放量复核');
      find('cycle-fifth').dispatchEvent(new Event('click'));
      assert.deepEqual(select.children.map(option => option.textContent), fifth.map(w => w.label));
      assert.deepEqual(fifth.map(w => w.year), [202600, 2025, 2024, 2023, 2022, 2021, 2020, 202526]);
      for (const [i, w] of fifth.entries()) {
        select.value = String(i);
        select.dispatchEvent(new Event('change'));
        assert.equal(find('cycle-fifth')['aria-pressed'], 'true');
        checkRound(w, ['rising', 'agree', 'cool', 'pulse', 'baseline'], w.note);
        assert.equal(body.find('cycle-selection', 'className'), undefined);
        const first = body.find('lab-comparison timing-cards', 'className').firstElementChild;
        assert.match(first.textContent, /探索组/);
        assert.doesNotMatch(first.textContent, /主方案|参考组/);
        find('cycle-fourth').dispatchEvent(new Event('click'));
        const matchingYear = w.year === 202526 ? 2025 : w.year;
        assert.equal(fourth[select.value].year, matchingYear);
        assert.equal(find('cycle-ledger').value, fourth[select.value].primary);
        find('cycle-fifth').dispatchEvent(new Event('click'));
        assert.equal(fifth[select.value].year, matchingYear);
      }
      find('cycle-fourth').dispatchEvent(new Event('click'));
    } else {
      assert.equal(find('cycle-fifth'), undefined);
    }
    for (const [i, w] of fourth.entries()) {
      select.value = String(i);
      select.dispatchEvent(new Event('change'));
      const keys = [w.primary, ...['fast', 'pulse', 'quiet', 'volume', 'baseline'].filter(key => key !== w.primary)];
      checkRound(w, keys, w.note);
      assert.doesNotMatch(body.textContent, /同期顺势回踩|等额持有净盈亏/);
      const scores = body.find('cycle-selection', 'className');
      const first = body.find('lab-comparison timing-cards', 'className').firstElementChild;
      if (w.selection) {
        assert.match(first.textContent, /主方案/);
        assert.ok(scores.textContent.includes(w.selection.years.join('、')));
        assert.ok(scores.textContent.includes(w.variants[w.selection.selected].label));
        assert.match(scores.textContent, /最低净额.*三年平均值.*多单.*30 笔/);
        for (const [key, value] of Object.entries(w.selection.scores)) {
          assert.ok(scores.textContent.includes(w.variants[key].label));
          assert.ok(scores.textContent.includes(value.toFixed(2)));
          const count = w.selection.counts?.[key];
          if (Number.isInteger(count)) {
            assert.ok(scores.textContent.includes('多单 ' + count + ' 笔' + (count < 30 ? ' · 样本不足' : '')));
          }
        }
      } else {
        assert.equal(scores, undefined);
        assert.match(first.textContent, /参考组/);
        assert.doesNotMatch(first.textContent, /主方案/);
      }
      find('cycle-third').dispatchEvent(new Event('click'));
      assert.equal(third[select.value].year, Math.max(w.year, 2021));
      find('cycle-fourth').dispatchEvent(new Event('click'));
      assert.equal(fourth[select.value].year, Math.max(w.year, 2021));
    }
    select.value = '0';
    select.dispatchEvent(new Event('change'));
    find('cycle-third').dispatchEvent(new Event('click'));
  }
  assert.equal(find('cycle-third')['aria-pressed'], 'true');
  assert.equal(third[select.value].year, 202600);
  assert.ok(body.textContent.includes(third[select.value].note));
  assert.deepEqual(select.children.map(option => option.textContent), third.map(w => w.label));
  for (const [i, w] of third.entries()) {
    select.value = String(i);
    select.dispatchEvent(new Event('change'));
    const keys = ['split', 'baseline', 'guard', 'longOnly'];
    if (w.variants.lock) keys.push('lock');
    checkRound(w, keys, w.note, w.stress);
    assert.doesNotMatch(body.textContent, /同期顺势回踩|等额持有净盈亏/);
    if (w.year === 2021) assert.match(body.textContent, /只交易 BTC，ETH 价格用于方向确认/);
    find('cycle-second').dispatchEvent(new Event('click'));
    assert.equal(select.children.length, data.windows.length);
    const selected = data.windows[select.value];
    assert.equal(selected.year, w.year > 9999 ? Math.floor(w.year / 100) : Math.max(2022, w.year));
    find('cycle-third').dispatchEvent(new Event('click'));
    assert.equal(third[select.value].year, selected.year);
  }
  // A window archived before the additional trial still has four strategies.
  const legacy = third.at(-1);
  delete legacy.variants.lock;
  delete legacy.lockStress;
  select.value = String(third.length - 1);
  select.dispatchEvent(new Event('change'));
  checkRound(legacy, ['split', 'baseline', 'guard', 'longOnly'], legacy.note, legacy.stress);
  assert.doesNotMatch(body.textContent, /查看原回放结果后追加/);
  find('cycle-second').dispatchEvent(new Event('click'));
  for (const [i, w] of data.windows.entries()) {
    assert.equal(select.children[i].textContent, w.label);
    select.value = String(i);
    select.dispatchEvent(new Event('change'));
    if (i) {
      assert.equal(find('cycle-ledger').value, 'cycle');
      find('cycle-second').dispatchEvent(new Event('click'));
    }
    checkRound(w, ['aligned', 'cycle', 'alignedPrice', 'exit'], w.note, w.stress);
    find('cycle-first').dispatchEvent(new Event('click'));
    assert.equal(find('cycle-first')['aria-pressed'], 'true');
    assert.equal(find('cycle-second')['aria-pressed'], 'false');
    checkRound(w, ['cycle', 'control', 'build', 'unwind'], w.firstNote, w.firstStress);
  }
  tabs[2].dispatchEvent(new Event('click'));
  await new Promise(resolve => setImmediate(resolve));
  assert.match(body.textContent, /成交与成本拆解/);
  location.search = '?study=other';
  await openLab();
  assert.equal(tabs[2]['aria-pressed'], 'true');
  assert.deepEqual(requests, ['/reports/cycle-study.json', '/reports/cost-study.json']);
});

for (const [available, missing] of [
  ['fourth', ['confirmation']],
  ['third', ['confirmation', 'rotation']],
  ['second', ['confirmation', 'rotation', 'refinement']],
]) {
  test('earlier cycle archive defaults to the ' + available + ' round', async t => {
    const find = installDOM(t);
    document.querySelector = () => ({ dataset: { lab: 'cycle' } });
    const original = globalThis.fetch;
    t.after(() => { globalThis.fetch = original; });
    const data = JSON.parse(readFileSync(new URL('../reports/cycle-study.json', import.meta.url)));
    const initial = { fourth: data.rotation.windows[0].primary, third: data.refinement.primary, second: 'aligned' };
    for (const key of missing) delete data[key];
    if (available === 'second') delete data.windows[0].stress;
    globalThis.fetch = async () => ({ ok: true, json: async () => data });
    const { openLab } = await import('../lab.js?' + available + '-cycle');
    await openLab();
    assert.equal(find('cycle-' + available)['aria-pressed'], 'true');
    assert.equal(find('cycle-ledger').value, initial[available]);
    assert.equal(find('cycle-fifth'), undefined);
    if (available !== 'fourth') assert.equal(find('cycle-fourth'), undefined);
    if (available === 'second') {
      assert.equal(find('cycle-third'), undefined);
      assert.equal(find('lab-body').find('cycle-stress', 'className'), undefined);
    }
  });
}

test('cross-year link selects the exploratory book and shows every UTC quarter', async t => {
  const find = installDOM(t);
  const data = JSON.parse(readFileSync(new URL('../reports/cycle-study.json', import.meta.url)));
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; delete globalThis.location; });
  globalThis.fetch = async url => {
    assert.equal(url, '/reports/cycle-study.json');
    return { ok: true, json: async () => data };
  };
  globalThis.location = new URL('http://localhost:8876/?study=cycle&round=fifth&window=202526#lab');
  const { openLab } = await import('../lab.js?cross-year');
  await openLab();
  assert.equal(find('cycle-fifth')['aria-pressed'], 'true');
  const select = find('lab-window');
  const w = data.confirmation.windows[select.value];
  assert.equal(w.year, 202526);
  const summary = find('cycle-quarters');
  assert.match(summary.textContent, /2025 Q1.*2026 Q4/);
  const rows = summary.find('tbody', 'tag').children;
  assert.equal(rows.length, 8);
  const keys = Object.keys(w.variants);
  for (const [i, row] of rows.entries()) {
    for (const [j, key] of keys.entries()) {
      assert.equal(Number(row.children[j+1].textContent), Number(w.quarters[key][i].toFixed(2)));
    }
  }
  select.value = '0';
  select.dispatchEvent(new Event('change'));
  assert.equal(find('cycle-quarters'), undefined);
});
