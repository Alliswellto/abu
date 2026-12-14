import assert from 'node:assert/strict';
import { test } from 'node:test';
import { startFeed } from '../feed.js';

test('stream restores per-symbol histories, including empty history on reconnection', t => {
  const sources = [];
  const original = globalThis.EventSource;
  globalThis.EventSource = class {
    constructor(url) { this.url = url; sources.push(this); }
    close() { this.closed = true; }
    send(data) { this.onmessage({data: JSON.stringify(data)}); }
  };
  t.after(() => { globalThis.EventSource = original; });
  const frames = [];
  const stop = startFeed(data => frames.push(data), 'okx');
  const [source] = sources;
  assert.match(source.url, /venue=okx&compact=1/);
  source.send({spot: {BTC: {closed: [[1, 100]]}, ADA: {closed: [[1, 2]]}}, perp: {BTC: {closed: [[1, 101]]}}});
  source.send({spot: {BTC: {price: 105}, ADA: {price: 3}}, perp: {BTC: {price: 99}}});
  assert.deepEqual(frames[1].spot.BTC, {price: 105, closed: [[1, 100]]});
  assert.deepEqual(frames[1].perp.BTC.closed, [[1, 101]]);
  assert.deepEqual(frames[1].spot.ADA.closed, [[1, 2]]);
  source.send({spot: {BTC: {closed: []}}});
  assert.deepEqual(frames[2].spot.BTC.closed, []);
  stop();
  assert.equal(source.closed, true);
  const cancel = startFeed(data => frames.push(data), 'gate');
  sources[1].send({perp: {BTC: {price: 111}}});
  assert.deepEqual(frames[3].perp.BTC.closed, []);
  cancel();
});
