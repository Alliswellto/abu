export function startFeed(onUpdate, venue = "gate") {
  const events = new EventSource("/api/events?venue=" + encodeURIComponent(venue));
  events.onmessage = event => onUpdate(JSON.parse(event.data));
  return () => events.close();
}
