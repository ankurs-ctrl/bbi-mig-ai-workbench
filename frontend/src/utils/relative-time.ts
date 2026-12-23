/** "just now", "5m ago", "3h ago" or "9d ago" for an ISO date; "—" when unknown. */
export function relativeTimeFrom(value?: string | null, now = Date.now()): string {
  if (!value) return "—";
  const deltaMs = now - new Date(value).getTime();
  if (Number.isNaN(deltaMs)) return "—";
  const minutes = Math.max(0, Math.floor(deltaMs / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}
