import React, { useState } from "react";

// Short text with the full text one click away (user review 2026-12-17: too many words in "Immediate actions").
// shorten(): the first sentence or clause (". " ": " "; ", at least 25 characters in) when it fits in `max` + 25 characters,
// otherwise cut at a word with "...". The tool / where-to-look is shown only after "more". Nothing is lost.
export function shorten(text, max = 90) {
  const t = String(text || "").replace(/\s+/g, " ").trim();
  if (t.length <= max) return t;
  let end = -1;
  const re = /[.:;]\s/g;
  for (let m = re.exec(t); m; m = re.exec(t)) { if (m.index >= 25) { end = m.index; break; } }
  if (end > 0 && end <= max + 25) return t.slice(0, end);              // a whole sentence reads better than a cut one
  let out = t.slice(0, Math.min(end > 0 ? end : t.length, max));
  out = out.slice(0, Math.max(out.lastIndexOf(" "), 20)).replace(/[,;:(\s]+$/, "");
  return out + "…";
}

export default function Clip({ text, max = 90, tool, strip }) {
  const [open, setOpen] = useState(false);
  let full = String(text || "").replace(/\s+/g, " ").trim();
  if (strip) full = full.replace(strip, "").trim();
  const short = shorten(full, max);
  const more = short !== full || !!tool;
  return (
    <>
      <span className="clip-text">{open ? full : short}</span>
      {open && tool && <span className="clip-tool"> Where: {tool}.</span>}
      {more && <> <a className="clip-more" role="button" tabIndex={0} aria-expanded={open}
        onClick={() => setOpen(!open)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(!open); } }}>{open ? "less" : "more"}</a></>}
    </>
  );
}
