import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { entryLedger, ledger } from '../swing-lab.js';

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
  find(id) {
    if (this.id === id) return this;
    for (const child of this.children) {
      const match = child.find?.(id);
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
