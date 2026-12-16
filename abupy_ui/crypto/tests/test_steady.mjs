import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const january = Date.UTC(2025, 0, 3), february = Date.UTC(2025, 1, 1);
const trade = (entry, net, source, why) => ({
  entry, exit: entry + 3600000, symbol: 'ETH', direction: 'short', source, net, why,
  fees: 1.27, slip: .43, funded: -.55, price: 2000, stop: 2020, target: 1980, exitPrice: 1950
});
const core = trade(january, 4, 'breakout', '核心突破');
const extra = trade(february, 7, 'unwind', '波动回落 <测试>');
const pair = {
  n: 2, net: 11, dd: 17.87, daily: 2/710, w5: 0, trades: [core, extra],
  zeroDays: 708, multipleDays: 0,
  compare: {deltaN: 0, deltaNet: 2, extraN: 1, extraNet: 7, extraW3: 0, missedN: 1, missedNet: 5,
    newCoreN: 0, newCoreNet: 0, commonDelta: 0},
  months: [
    {month: '2025-01', net: 4, start: january, end: february, complete: false},
    {month: '2025-02', net: 7, start: february, end: Date.UTC(2025, 2, 1), complete: true}
  ]
};

function report() {
  const html = readFileSync(new URL('../steady_template.html', import.meta.url), 'utf8');
  const nodes = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id]) => [id, {}]));
  const data = {selected: 'pair', followups: ['follow'], labels: {follow:'双币跟进', original: '原策略', cap: '只限风险', pair: '双窗口', low:'低风险基准', blend:'低风险组合'},
    cases: {base: '正常', fee: '加费', late: '参考滞后'}, results: {
      follow: {base: {...pair, trades: [core, {...extra, source: 'follow', why:'双币跟进'}],
        compare: {...pair.compare, disjointN:1, disjointNet:7}}},
      original: {base: {net: 42, dd: 22}},
      cap: {base: {net: 9, dd: 15, n: 2, trades: [core, trade(february, 5, 'breakout', '基准交易')]}},
      low: {base: {net: 6, dd: 9, n: 1, reference: 'low'}},
      blend: {base: {...pair, reference: 'low', compare: {...pair.compare, deltaN: 1, deltaNet: 5}}},
      pair: {base: pair, fee: {net: -13, trades: [], months: []}, late: {unavailable: '标记价缺失'}}
    }};
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  vm.runInNewContext(script.replace('__STEADY__', JSON.stringify(data)), {
    document: {getElementById: id => nodes[id]}
  });
  return nodes;
}
function choose(node, value) { node.value = value; node.onchange(); }

test('account delta differs from added trades and both benchmarks are visible', () => {
  const ui = report();
  assert.match(ui.summary.innerHTML, /\+2\.00 U/);
  assert.match(ui.summary.innerHTML, /17\.87%/);
  assert.match(ui.contribution.innerHTML, /\+7\.00 U/);
  assert.match(ui.contribution.innerHTML, /\+5\.00 U/);
  assert.match(ui.benchmarks.innerHTML, /\+42\.00 U/);
  assert.match(ui.benchmarks.innerHTML, /\+9\.00 U/);
  choose(ui.plan, 'cap');
  assert.match(ui.summary.innerHTML, /\+9\.00 U/);
  assert.doesNotMatch(ui.contribution.innerHTML, /\+7\.00 U/);
});

test('lower-risk plan compares drawdown and returns to the matching reference', () => {
  const ui = report();
  choose(ui.plan, 'blend');
  assert.match(ui.summary.innerHTML, /低风险基准/);
  assert.match(ui.summary.innerHTML, /\+5\.00 U/);
  assert.match(ui.summary.innerHTML, /\+8\.87/);
});

test('month and source filters intersect at UTC boundaries and cost signs reconcile', () => {
  const ui = report();
  choose(ui.source, 'unwind');
  assert.match(ui.trades.innerHTML, /&lt;测试&gt;/);
  assert.match(ui.trades.innerHTML, /\+9\.25 U/); // gross = 7 + 1.27 + .43 - (-.55)
  assert.match(ui.trades.innerHTML, /-0\.55 U/);
  choose(ui.month, '2025-01');
  assert.doesNotMatch(ui.trades.innerHTML, /测试|核心突破/);
  choose(ui.source, '');
  assert.match(ui.trades.innerHTML, /核心突破/);
  assert.doesNotMatch(ui.trades.innerHTML, /测试/);
});

test('displaced fills show their reference P&L and exclude shared entries', () => {
  const ui = report();
  assert.match(ui.summary.innerHTML, /708/);
  choose(ui.source, 'missed');
  assert.match(ui.trades.innerHTML, /基准交易/);
  assert.match(ui.trades.innerHTML, /\+5\.00 U/);
  assert.doesNotMatch(ui.trades.innerHTML, /测试|核心突破/);
});

test('changing execution conditions clears unavailable or empty ledgers and comparisons', () => {
  const ui = report();
  choose(ui.scenario, 'fee');
  assert.match(ui.summary.innerHTML, /-13\.00 U/);
  assert.doesNotMatch(ui.trades.innerHTML + ui.benchmarks.innerHTML, /测试|42\.00 U|NaN|undefined/);
  choose(ui.scenario, 'late');
  assert.match(ui.summary.innerHTML, /标记价缺失/);
  assert.doesNotMatch(ui.contribution.innerHTML + ui.chart.innerHTML, /7\.00 U|NaN|undefined/);
});

test('exploratory peer-following fills use core risk and are included in the extra filter', () => {
  const ui = report();
  choose(ui.plan, 'follow');
  choose(ui.source, 'unwind');
  assert.match(ui.trades.innerHTML, /双币跟进/);
  assert.match(ui.risk.textContent, /补充 3%/);
  assert.match(ui.contribution.innerHTML, /独立时段/);
});

test('normal and stressed comparisons switch plans and reset previous source filter', () => {
  const ui = report();
  choose(ui.source, 'missed');
  ui.matrix.onclick({target: {closest: () => ({dataset: {plan: 'low'}})}});
  assert.equal(ui.plan.value, 'low');
  assert.equal(ui.source.value, '');
  assert.match(ui.summary.innerHTML, /低风险基准/);
});
