/** 5.2s, 1m 24s, 1h 2m; nothing if it isn't known. */
export function seconds(ms: number | undefined): string {
  if (ms == null) return "";
  return ms < 60_000 ? `${(ms / 1000).toFixed(1)}s` : elapsed(ms);
}

/** 5s, 1m 24s, 1h 2m */
export function elapsed(ms: number): string {
  const s = Math.floor(ms / 1000);
  const m = Math.floor(s / 60);
  if (m === 0) return `${s}s`;
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}
