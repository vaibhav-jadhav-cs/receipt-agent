/**
 * Lightweight stale-while-revalidate cache + request deduplication for instant route switches.
 */

const _cache = new Map();
const _inflight = new Map();

export function getCached(key) {
  const entry = _cache.get(key);
  return entry ? entry.data : undefined;
}

export function setCached(key, data) {
  _cache.set(key, { data, ts: Date.now() });
}

export function invalidateCache(prefix = "") {
  if (!prefix) {
    _cache.clear();
    return;
  }
  for (const k of _cache.keys()) {
    if (String(k).startsWith(prefix)) _cache.delete(k);
  }
}

export async function swrFetch(key, fetcher, { maxAgeMs = 30000 } = {}) {
  const entry = _cache.get(key);
  const now = Date.now();
  if (entry && now - entry.ts < maxAgeMs) {
    return entry.data;
  }
  if (_inflight.has(key)) {
    return _inflight.get(key);
  }
  const p = Promise.resolve()
    .then(() => fetcher())
    .then((data) => {
      setCached(key, data);
      _inflight.delete(key);
      return data;
    })
    .catch((err) => {
      _inflight.delete(key);
      throw err;
    });
  _inflight.set(key, p);
  return p;
}
