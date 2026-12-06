// Abbreviation expansion before the question is embedded ("DRS" -> "driver adjustable
// bodywork"): the regulations spell these out, so the abbreviation alone matches poorly.
// Same table and rules as backend/app/ask/terms.py, which expands the keyword-search text;
// keep both in step (backend/tests/test_query_understanding.py checks the table copies).
import table from "./acronyms.json";

type Entry = { abbr: string[]; full: string; anycase?: boolean };

function escape(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// Upper-case forms ("SC", "PU") match case-sensitively unless the entry sets anycase; other
// forms ignore case. Whole words only.
function has(text: string, form: string, anycase = false): boolean {
  const upper = form.toUpperCase() === form && /[A-Za-z]/.test(form);
  const flags = upper && !anycase ? "" : "i";
  return new RegExp(`(^|[^A-Za-z0-9])${escape(form)}($|[^A-Za-z0-9])`, flags).test(text);
}

export function expandAbbreviations(text: string): string {
  const extra: string[] = [];
  for (const e of (table as { entries: Entry[] }).entries) {
    const hasAbbr = e.abbr.some((a) => has(text, a, e.anycase));
    if (hasAbbr && !has(text, e.full)) extra.push(e.full);
  }
  const unique = [...new Set(extra)];
  return unique.length ? `${text} (${unique.join("; ")})` : text;
}
