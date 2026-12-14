const MINUTE = 60_000;
const FAST_PERIOD = 5;
const SLOW_PERIOD = 20;

export function analyzeTrend(closed) {
  const averages = [];
  const signals = [];
  let window = [];
  let previousTime = null;
  let previousSide = null;
  let bias = null;

  for (const [openTime, price] of closed ?? []) {
    if (openTime !== previousTime + MINUTE) {
      window = [];
      previousSide = null;
      bias = null;
    }
    previousTime = openTime;
    window.push(price);
    if (window.length > SLOW_PERIOD) window.shift();
    if (window.length < SLOW_PERIOD) continue;

    const fast = window.slice(-FAST_PERIOD).reduce((sum, value) => sum + value, 0) / FAST_PERIOD;
    const slow = window.reduce((sum, value) => sum + value, 0) / SLOW_PERIOD;
    const time = openTime + MINUTE;
    averages.push({ time, fast, slow });

    const difference = fast - slow;
    bias = Math.abs(difference) <= Math.max(fast, slow) * 1e-12 ? 'flat' : difference > 0 ? 'long' : 'short';
    if (previousSide !== null && bias !== 'flat' && bias !== previousSide) {
      signals.push({ time, price, direction: bias });
    }
    previousSide = bias;
  }
  return { averages, signals, bias };
}
