/**
 * Quick-add for tasks: read who, when and how urgent from what's typed, the way people write it
 * ("Fix the flaky login test @rahul friday !high"). Plain rules, no model: it runs as you type.
 */

export type Priority = "low" | "normal" | "high";

export interface Parsed {
  /** The title with the recognised words taken out. */
  title: string;
  due?: string; // YYYY-MM-DD
  dueText?: string;
  priority?: Priority;
  priorityText?: string;
  assigneeId?: string;
  assigneeText?: string;
}

const DAYS = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"];
const SHORT_DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

export function iso(d: Date): string {
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

export function addDays(base: Date, n: number): Date {
  const d = new Date(base);
  d.setDate(d.getDate() + n);
  return d;
}

/** The next given weekday, never today (0 = Sunday). */
export function nextWeekday(base: Date, day: number, skipWeek = false): Date {
  let diff = (day - base.getDay() + 7) % 7 || 7;
  if (skipWeek) diff += 7;
  return addDays(base, diff);
}

function dayIndex(word: string): number {
  const w = word.toLowerCase();
  const full = DAYS.indexOf(w);
  return full >= 0 ? full : SHORT_DAYS.indexOf(w.slice(0, 3)) >= 0 && w.length <= 4 ? SHORT_DAYS.indexOf(w.slice(0, 3)) : -1;
}

/** Every way of writing a date we understand, tried in order. Each returns [date, matched text]. */
function findDue(text: string, now: Date): [string, string] | null {
  const rules: [RegExp, (m: RegExpMatchArray) => Date | null][] = [
    [/\b(?:by |due |on )?(\d{4}-\d{2}-\d{2})\b/i, (m) => new Date(`${m[1]}T00:00:00`)],
    [/\b(?:by |due )?(today|tonight|eod)\b/i, () => now],
    [/\b(?:by |due )?(tomorrow|tmrw|tmr)\b/i, () => addDays(now, 1)],
    [/\b(?:by |due )?(?:the )?(end of (?:the )?week|eow|this week)\b/i, () => nextWeekday(addDays(now, -1), 5)],
    [/\b(?:by |due )?next week\b/i, () => nextWeekday(now, 1)],
    [/\bin (\d{1,2}) (day|days|week|weeks)\b/i, (m) => addDays(now, Number(m[1]) * (m[2].startsWith("week") ? 7 : 1))],
    [/\b(?:by |due |on )?(next )?(mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b/i,
      (m) => { const d = dayIndex(m[2]); return d < 0 ? null : nextWeekday(now, d); }],
    [/\b(?:by |due |on )?(\d{1,2}) (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b/i,
      (m) => monthDay(now, MONTHS.indexOf(m[2].toLowerCase()), Number(m[1]))],
    [/\b(?:by |due |on )?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (\d{1,2})(?:st|nd|rd|th)?\b/i,
      (m) => monthDay(now, MONTHS.indexOf(m[1].toLowerCase()), Number(m[2]))],
  ];
  for (const [re, toDate] of rules) {
    const m = text.match(re);
    if (!m) continue;
    const d = toDate(m);
    if (d && !Number.isNaN(d.getTime())) return [iso(d), m[0]];
  }
  return null;
}

/** That day this year, or next year if it has passed. */
function monthDay(now: Date, month: number, day: number): Date | null {
  if (month < 0 || day < 1 || day > 31) return null;
  const d = new Date(now.getFullYear(), month, day);
  if (iso(d) < iso(now)) d.setFullYear(d.getFullYear() + 1);
  return d;
}

function findPriority(text: string): [Priority, string] | null {
  const high = text.match(/(?:^|\s)(!high|!urgent|!!|urgent|asap|p0|p1|critical)\b/i);
  if (high) return ["high", high[1]];
  const low = text.match(/(?:^|\s)(!low|p3|low priority|whenever)\b/i);
  if (low) return ["low", low[1]];
  return null;
}

function findAssignee(text: string, people: { id: string; name: string }[]): [string, string] | null {
  const m = text.match(/@([\w.-]+(?: [\w.-]+)?)/);
  if (!m) return null;
  const typed = m[1].toLowerCase();
  // Longest match first: "@rahul verma" before "@rahul".
  const ranked = [...people].sort((a, b) => b.name.length - a.name.length);
  for (const p of ranked) {
    const name = p.name.toLowerCase();
    const first = name.split(" ")[0];
    if (typed.startsWith(name)) return [p.id, `@${m[1].slice(0, name.length)}`];
    if (typed.split(" ")[0] === first || typed.split(" ")[0] === name.replace(/\s+/g, "")) return [p.id, `@${m[1].split(" ")[0]}`];
  }
  return null;
}

export function parseQuick(text: string, people: { id: string; name: string }[], now = new Date()): Parsed {
  let title = text;
  const out: Parsed = { title };
  const take = (piece: string) => {
    title = title.replace(piece, " ");
  };
  const who = findAssignee(title, people);
  if (who) {
    [out.assigneeId, out.assigneeText] = who;
    take(who[1]);
  }
  const pr = findPriority(title);
  if (pr) {
    [out.priority, out.priorityText] = pr;
    take(pr[1]);
  }
  const due = findDue(title, now);
  if (due) {
    [out.due, out.dueText] = due;
    take(due[1]);
  }
  out.title = title.replace(/\s+/g, " ").replace(/\s+([,.;:])/g, "$1").trim().replace(/[,;:-]$/, "").trim();
  return out;
}

const STOP = new Set(["the", "a", "an", "to", "for", "of", "and", "in", "on", "with", "fix", "add", "update", "check"]);

function words(text: string): Set<string> {
  return new Set(text.toLowerCase().split(/[^a-z0-9]+/).filter((w) => w.length > 2 && !STOP.has(w)));
}

/** How alike two titles are (shared words over all words), 0 to 1. */
export function similarity(a: string, b: string): number {
  const x = words(a);
  const y = words(b);
  if (!x.size || !y.size) return 0;
  let shared = 0;
  x.forEach((w) => { if (y.has(w)) shared += 1; });
  return shared / (x.size + y.size - shared);
}

/** A message turned into a task title: its first sentence, without @mentions, kept short. */
export function titleFromMessage(body: string): string {
  const first = body.replace(/@[\w.-]+/g, "").split(/(?<=[.!?])\s|\n/)[0].replace(/\s+/g, " ").trim();
  return first.length > 120 ? `${first.slice(0, 117).trimEnd()}…` : first;
}
