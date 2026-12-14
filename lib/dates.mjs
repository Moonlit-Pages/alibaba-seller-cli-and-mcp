// Date ranges for every period command. --start/--end are the query; --days/--max are presets
// turned into start/end here. Dates are calendar dates (YYYY-MM-DD) as the seller center takes them.

export const MAX_WINDOW_DAYS = 31; // conservative fallback; verified per-table limits live in pages.json
export const DEFAULT_DAYS = 30;

const DAY = 864e5;

export function parseDate(text, flag = "date") {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text ?? ""));
  const d = m && new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  if (!d || d.getUTCMonth() !== +m[2] - 1 || d.getUTCDate() !== +m[3]) throw new Error(`${flag}：不是 YYYY-MM-DD 格式： ${text}`);
  return d;
}

export const iso = (d) => d.toISOString().slice(0, 10);
const addDays = (d, n) => new Date(d.getTime() + n * DAY);

export function todayLocal(now = new Date()) {
  return new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()));
}

// Latest day the seller center reports settle for: yesterday in US Pacific time. The screens'
// "Last 7 days" seen 2026-11-17 (KST) = 2026-11-09..15, so --days / --all end here, not on the local date.
export function latestReportDay(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Los_Angeles", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
  return addDays(parseDate(parts), -1);
}

// Latest complete data advisor week (PST Sunday..Saturday) ends on the last Saturday before today (PST).
export function latestCompleteWeek(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Los_Angeles", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
  const today = parseDate(parts);
  const back = ((today.getUTCDay() - 6 + 7) % 7) || 7;
  const end = addDays(today, -back);
  return { start: addDays(end, -6), end };
}

// -> {start, end, warnings[]}; throws on bad input.
export function resolveRange({ start, end, days, all, max, weeks, earliestDate } = {}, today = latestReportDay(), now = new Date()) {
  const warnings = [];
  const presets = [start || end ? "start/end" : null, days != null ? "days" : null, all || max ? "max" : null, weeks != null ? "weeks" : null].filter(Boolean);
  if (presets.length > 1) throw new Error("仅使用 --start/--end、--days、--weeks、--max(--all) 之一");
  let s, e;
  if (weeks != null) {
    const n = Number(weeks);
    if (!Number.isInteger(n) || n < 1) throw new Error(`--weeks：不是大于或等于1的整数： ${weeks}`);
    const w = latestCompleteWeek(now);
    return { start: iso(addDays(w.start, -7 * (n - 1))), end: iso(w.end), warnings: [`--weeks ${n} = 最近完成 ${n}周 (PST 周日~周六)`] };
  }
  if (days != null || (!start && !end && !all && !max)) {
    const n = Number(days ?? DEFAULT_DAYS);
    if (!Number.isInteger(n) || n < 1) throw new Error(`--days：不是大于或等于1的整数： ${days}`);
    e = today;
    s = addDays(today, -(n - 1));
  } else if (all || max) {
    if (!earliestDate) throw new Error("--max：首次可用日期未确定；请注明--start/--end");
    e = today;
    s = parseDate(earliestDate, "earliestDate");
  } else {
    if (!start || !end) throw new Error("期间：--start YYYY-MM-DD --end YYYY-MM-DD（或--days N、--weeks N、--all）");
    s = parseDate(start, "--start");
    e = parseDate(end, "--end");
  }
  if (e > today) {
    warnings.push(`--end ${iso(e)} 尚未统计（美太平洋昨天） ${iso(today)} 直到） ${iso(today)} 切入`);
    e = today;
  }
  if (s > e) throw new Error(`--start ${iso(s)} 是--end ${iso(e)} 晚于`);
  return { start: iso(s), end: iso(e), warnings };
}

// Split start..end (inclusive) into consecutive windows of at most maxDays.
export function splitRange(start, end, maxDays = MAX_WINDOW_DAYS) {
  if (!Number.isInteger(maxDays) || maxDays < 1) throw new Error("maxDays must be a positive integer");
  const out = [];
  let s = parseDate(start, "start");
  const e = parseDate(end, "end");
  while (s <= e) {
    const w = addDays(s, maxDays - 1);
    const we = w < e ? w : e;
    out.push({ start: iso(s), end: iso(we) });
    s = addDays(we, 1);
  }
  return out;
}
