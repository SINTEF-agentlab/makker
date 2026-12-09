// Small display formatters shared across the UI.

/** A short, human relative time ("just now", "5m ago", "3d ago", else a date). */
export function timeAgo(iso: string): string {
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (Number.isNaN(seconds)) return "";
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  if (seconds < 7 * 86400) return `${Math.floor(seconds / 86400)}d ago`;
  return new Date(iso).toLocaleDateString();
}

/** Token counts as compact figures: 1500 -> "1.5k", 24000 -> "24k", 1050000 -> "1.05M".
 *  A power-of-two context size keeps the name it goes by: 65536 -> "64k". */
export function formatTokens(n: number): string {
  const millions = (m: number) => `${Number(m.toFixed(2))}M`;
  if (n >= 8192 && Number.isInteger(Math.log2(n))) {
    const k = n / 1024;
    return k >= 1024 ? millions(k / 1024) : `${k}k`;
  }
  if (n >= 1_000_000) return millions(n / 1_000_000);
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k`;
  return String(n);
}

/** How long something has been running: "12s", "1:05", "12:30". */
export function formatElapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds}s`;
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** Text as a sentence starts: its first letter capital. */
export function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A `%`-encoded name or path as it reads, or as written when it is not encoded. */
export function decoded(text: string): string {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

/** Round long floats to a few significant digits so a metrics grid stays readable. */
export function fmtNum(v: unknown): string {
  return typeof v === "number" && Number.isFinite(v)
    ? String(Number(v.toPrecision(4)))
    : String(v);
}
