// Plain-language helpers for the RCA card (user review 2026-12-22: per-line "more / less" looked odd; steps must read
// like a planned checklist). No AI: the same knowledge-base text, laid out as headline + detail.

const clean = (t) => String(t || "").replace(/\s+/g, " ").trim();
const firstSentence = (t) => (clean(t).match(/^.*?[.!?](?=\s|$)/) || [clean(t)])[0];
const noParens = (t) => t.replace(/\s*\([^)]*\)/g, "").replace(/\s+([,.:;])/g, "$1");
const cutWords = (t, max) => {
  if (t.length <= max) return t;
  const s = t.slice(0, max);
  return s.slice(0, Math.max(s.lastIndexOf(" "), 30)).replace(/[,;:\s]+$/, "") + "…";
};

// One short line that says what to do: "Read the alarm time correctly", "If only one axis is red ...: check that axis".
export function stepTitle(action, max = 100) {
  let t = noParens(firstSentence(action)).replace(/[.]$/, "");
  const i = t.indexOf(": ");
  if (i > 0) {
    const head = t.slice(0, i), tail = t.slice(i + 2);
    if (/^(if|when|after|before)\b/i.test(head)) t = `${head}: ${tail.split(/,| by | for example| such as/)[0]}`;
    else if (head.length >= 12) t = head;
  }
  return cutWords(t, max);
}

// The rest of the step, shown only when the user opens the full instructions.
export function stepDetail(action) {
  const full = clean(action);
  const fs = firstSentence(full);
  const rest = full.slice(fs.length).trim();
  const i = fs.indexOf(": ");
  const head = i > 0 ? fs.slice(0, i) : "";
  // what the title left out of the first sentence: the part after "Read the alarm time correctly:"
  const tail = i > 0 && head.length >= 12 && !/^(if|when|after|before)\b/i.test(head) ? fs.slice(i + 2) : "";
  const title = stepTitle(full).replace(/…$/, "");
  const bare = noParens(fs).replace(/[.]$/, "");
  // a title that had to drop words (cut, or "If ...: ..." shortened): the detail repeats the whole first sentence
  const lost = !tail && title.length < bare.length;
  const out = [lost ? fs : tail, rest].filter(Boolean).join(" ").trim();
  return out.length > 8 ? out.charAt(0).toUpperCase() + out.slice(1) : "";
}

// "Rule does not fit the machine (false alarm): no ATC spindle, ..." -> head + why
export function splitCause(cause) {
  const t = clean(cause);
  const i = t.indexOf(": ");
  return i > 8 && i < 90 ? { head: t.slice(0, i), why: t.slice(i + 2) } : { head: t, why: "" };
}

export function minutesText(total) {
  if (!total) return "";
  if (total < 60) return `about ${total} min`;
  const h = Math.round((total / 60) * 2) / 2;
  return `about ${h} ${h === 1 ? "hour" : "hours"}`;
}

// "2026-12-18T17:58:00Z" -> "18 Dec, 11:28 pm" (plant time, IST)
export function istText(utc) {
  const s = String(utc || "").replace(" ", "T");
  const d = new Date(/Z|[+-]\d\d:?\d\d$/.test(s) ? s : `${s}Z`);
  if (Number.isNaN(d.getTime())) return "";
  const t = new Date(d.getTime() + 330 * 60000);
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][t.getUTCMonth()];
  let h = t.getUTCHours(); const ap = h >= 12 ? "pm" : "am"; h = h % 12 || 12;
  return `${t.getUTCDate()} ${mon}, ${h}:${String(t.getUTCMinutes()).padStart(2, "0")} ${ap}`;
}

export const sentence = firstSentence;
