import assert from 'node:assert/strict';
import { test } from 'node:test';
import { analyzeTrend } from '../signals.js';

const minute = 60_000;
const start = 1_800_000_000_000;
const data = values => values.map((price, index) => [start + index * minute, price]);

test('reports a bullish crossover at the close of the triggering minute', () => {
  const points = data([...Array(20).fill(100).map((value, index) => index < 15 ? value : 90), 200]);
  const result = analyzeTrend(points);
  assert.equal(result.bias, 'long');
  assert.deepEqual(result.averages[0], {time: start + 20 * minute, fast: 90, slow: 97.5});
  assert.deepEqual(result.signals, [{time: start + 21 * minute, price: 200, direction: 'long'}]);
  assert.deepEqual(analyzeTrend(points.slice(0, 20)).signals, []);
});

test('reports a bearish crossover and ignores further closes on the same side', () => {
  const points = data([...Array(15).fill(100), ...Array(5).fill(110), 30, 30]);
  const result = analyzeTrend(points);
  assert.equal(result.bias, 'short');
  assert.deepEqual(result.signals, [{time: start + 21 * minute, price: 30, direction: 'short'}]);
});

test('requires contiguous history and never crosses a missing minute', () => {
  const before = data([...Array(15).fill(100), ...Array(5).fill(90)]);
  const after = data(Array(19).fill(200)).map(([time, price]) => [time + 21 * minute, price]);
  const result = analyzeTrend([...before, ...after]);
  assert.equal(result.bias, null);
  assert.equal(result.averages.length, 1);
  assert.deepEqual(result.signals, []);
});

test('equal averages stay neutral and a first move away is deterministic', () => {
  const equal = analyzeTrend(data(Array(30).fill(0.1)));
  assert.equal(equal.bias, 'flat');
  assert.deepEqual(equal.signals, []);
  const apart = analyzeTrend(data([...Array(20).fill(100), 200]));
  assert.equal(apart.bias, 'long');
  assert.deepEqual(apart.signals, [{time: start + 21 * minute, price: 200, direction: 'long'}]);
});

test('a crossover after a flat period stays visible when the history window rolls', () => {
  const points = data([...Array(15).fill(110), ...Array(50).fill(100), ...Array(30).fill(105)]);
  const signal = {time: start + 66 * minute, price: 105, direction: 'long'};
  assert.deepEqual(analyzeTrend(points.slice(0, 80)).signals, [signal]);
  assert.deepEqual(analyzeTrend(points.slice(15)).signals, [signal]);
});
