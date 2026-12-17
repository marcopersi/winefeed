// Shared by AdminUsers.jsx/AdminSearchLog.jsx/AdminAuditLog.jsx (Phase 3a/
// 3c): every admin timestamp column is a full ISO timestamp, not just a
// date, and is rendered in UTC (not the admin's own local time, which
// Intl would pick by default) so it reads the same for every admin
// regardless of where they are -- timeZoneName makes that explicit
// instead of silently showing "a" time with no zone label an admin
// could misread as local.
export function formatTimestamp(isoDate, locale) {
  const date = new Date(isoDate);
  if (Number.isNaN(date.getTime())) return isoDate;
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  }).format(date);
}
