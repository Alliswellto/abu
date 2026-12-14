import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { duration, entryComparison, equityAt, swingInterval } from '../swing-lab.js';

test('outperforming matched entries does not turn a loss into a profit', () => {
  const v = { trades: 6, netPnl: -3, random: { runs: 100, medianPnl: -10, p10Pnl: -15,
    p90Pnl: 4, positiveCount: 17, strictlyBeaten: 68 } };
  const result = entryComparison(v);
  assert.equal(result.delta, 7);
  assert.equal(result.beaten, '68 / 100');
  assert.equal(result.median, -10);
  assert.equal(v.netPnl, -3);
  assert.match(result.description, /-15\.00.*\+4\.00.*17/);
});

test('missing matched runs and no trades remain distinct from a zero return', () => {
  const random = { runs: 100, medianPnl: 0, p10Pnl: 0, p90Pnl: 0, positiveCount: 0, strictlyBeaten: 0 };
  assert.equal(entryComparison({ trades: 0, random }).reason, '无平仓');
  assert.equal(entryComparison({ trades: 42, random: null }).reason, '无法匹配同笔数');
  assert.equal(entryComparison({ trades: 42, random: null }, 'trail').reason, '不适用 60 分钟对照');
  assert.equal(entryComparison({ trades: 42, random: { ...random, trades: 41 } }).reason, '无法匹配同笔数');
  const tied = entryComparison({ trades: 3, netPnl: 0, random });
  assert.equal(tied.delta, 0);
  assert.equal(tied.beaten, '0 / 100');
});

test('holding duration handles missing trades, subminute averages and day-spanning positions', () => {
  assert.equal(duration(null), '—');
  assert.equal(duration(0), '0 分钟');
  assert.equal(duration(.25), '不足 1 分钟');
  assert.equal(duration(15.4), '15 分钟');
  assert.equal(duration(59.7), '1 小时');
  assert.equal(duration(60 * 104 + 16), '104 小时 16 分钟');
});

test('closed capital is stepwise, including simultaneous closes and right-open date labels', () => {
  const curve = [[1,700],[5,703],[8,699],[8,697],[10,697]];
  assert.equal(equityAt(curve, 4), 700);
  assert.equal(equityAt(curve, 5), 703);
  assert.equal(equityAt(curve, 7), 703);
  assert.equal(equityAt(curve, 8), 697);
  const report = JSON.parse(readFileSync(new URL('../reports/swing-study.json', import.meta.url)));
  assert.match(swingInterval(report.windows[0]), /12-07.*12-13/);
  assert.match(swingInterval(report.windows[3]), /ETH/);
  for (const w of report.windows) {
    for (const v of Object.values(w.variants)) {
      assert.equal(equityAt(v.closedCurve, w.start), report.initial);
      assert.ok(Math.abs(equityAt(v.closedCurve, w.end) - v.equity) < 0.00001);
    }
  }
});
