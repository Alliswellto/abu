export function startFeed(onUpdate, venue = "gate") {
  const events = new EventSource("/api/events?venue=" + encodeURIComponent(venue) + "&compact=1");
  let previous = {};
  events.onmessage = event => {
    const data = JSON.parse(event.data);
    // Compact frames omit only unchanged close arrays. Empty arrays on a reconnect reset the series.
    for (const [market, quotes] of Object.entries(data)) {
      for (const [symbol, quote] of Object.entries(quotes)) {
        quote.closed ??= previous[market]?.[symbol]?.closed ?? [];
      }
    }
    previous = data;
    onUpdate(data);
  };
  return () => events.close();
}

export function pollInstrument(symbol, onUpdate, onError) {
  return pollJson('/api/instrument?symbol=' + encodeURIComponent(symbol), onUpdate, onError);
}

export function pollJson(url, onUpdate, onError, interval = 30000) {
  let timer, controller, stopped = false;
  async function poll() {
    controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(url, { signal: controller.signal, cache: 'no-store' });
      const data = await response.json();
      if (!response.ok || data.error) throw new Error(data.error || '行情服务暂不可用');
      if (!stopped) onUpdate(data);
    } catch (error) {
      if (!stopped) onError(error.name === 'AbortError' ? '请求超时' : error.message);
    } finally {
      clearTimeout(timeout);
      if (!stopped) timer = setTimeout(poll, interval);
    }
  }
  poll();
  return () => {
    stopped = true;
    clearTimeout(timer);
    controller.abort();
  };
}
