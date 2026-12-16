import React, { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, pollJob, getMe, currentChat, fileClick } from "./api.js";
import BotIcon from "./BotIcon.jsx";

const MODEL_NAME = (m = "") => (m.includes("haiku") ? "Haiku 5.5" : m.includes("sonnet") ? "Sonnet 5.5" : m.includes("opus") ? "Opus 5.5"
  : m.includes("ergo") ? "Ergo 1.0" : m);
const kTok = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${n || 0}`);
const usd = (x) => `$${(x || 0) < 0.01 ? (x || 0).toFixed(4) : (x || 0).toFixed(3)}`;

// ChatGPT-style overlay: launcher bottom-right -> side panel; ⤢ -> full screen with the chat list on the left.
export default function Chat({ context }) {
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState(false);
  const [conf, setConf] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sid, setSid] = useState(null);
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  const [spend, setSpend] = useState(null);
  const [perm, setPerm] = useState(null);
  useEffect(() => { getMe().then((m) => setPerm(m.permissions?.deep_analysis || null)); }, []);
  const endRef = useRef(null);
  const sendingRef = useRef(false);
  useEffect(() => { sendingRef.current = sending; }, [sending]);

  const refresh = async () => {
    const [c, s, u] = await Promise.all([api.chatConfig(), api.chatSessions(), api.usage(1, true).catch(() => null)]);
    setConf(c); setSessions(s.sessions); setSpend(u);
    return s.sessions;
  };
  useEffect(() => { if (open) refresh().then((s) => { const want = window.__augChatSid || sid; const hit = s.find((x) => x.id === want) || s[0]; if (hit) select(hit.id); }).catch((e) => setErr(e.message)); }, [open]);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs, sending]);
  useEffect(() => {   // answers posted by the server (approved deep analysis) appear without a reload
    if (!open || !sid) return;
    const t = setInterval(() => {
      if (sendingRef.current) return;
      api.chatGet(sid).then((d) => setMsgs((m) => (d.messages.length > m.filter((x) => x.role !== "system").length ? d.messages : m))).catch(() => {});
    }, 8000);
    return () => clearInterval(t);
  }, [open, sid]);
  useEffect(() => {   // opened from the RCA panel ("Ask the RCA Agent", deep analysis ready)
    const h = (e) => { setOpen(true); const want = e.detail?.sid || window.__augChatSid; if (want) select(want).catch(() => {}); };
    window.addEventListener("aug-chat", h);
    return () => window.removeEventListener("aug-chat", h);
  }, []);

  async function select(id) { setErr(""); const d = await api.chatGet(id); setSid(id); window.__augChatSid = id; setMsgs(d.messages); }
  async function newChat() {
    setErr("");
    try { const d = await api.chatNew(context); await refresh(); setSid(d.id); window.__augChatSid = d.id; setMsgs([]); }
    catch (e) { setErr(e.message); }
  }
  async function deep() {
    setErr("");
    try {
      const id = sid || (await currentChat(context));
      if (id !== sid) { setSid(id); }
      const r = await api.deepRequest({ inferenceid: Math.round(Number(context.inferenceid)), session_id: id, context });
      setMsgs((m) => [...m, { role: "system", text: r.approval.status === "approved"
        ? `Deep analysis **${r.approval.id}** approved by your role. Running on Claude Opus 5.5 (about 30 s); the answer appears in this chat.`
        : `Deep analysis request **${r.approval.id}** sent for approval. It runs on Claude Opus 5.5 after approval; the answer appears in this chat.` }]);
    } catch (e) { setErr(e.message); }
  }
  async function del(id) {
    await api.chatDelete(id); const s = await refresh();
    if (id === sid) { setSid(null); window.__augChatSid = null; setMsgs([]); if (s[0]) select(s[0].id); }
  }

  async function send(q) {
    const t = (q ?? text).trim();
    if (!t || sending) return;
    setErr(""); setText("");
    let id = sid;
    try {
      if (!id) { const d = await api.chatNew(context); id = d.id; setSid(id); window.__augChatSid = id; }
      setMsgs((m) => [...m, { role: "user", text: t }]);
      setSending(true);
      const a = await api.chatSend(id, t, context);
      setMsgs((m) => [...m, a]);
      refresh();
      for (const j of a.jobs || []) watchJob(j, id);
    } catch (e) { setErr(e.message); setMsgs((m) => m.slice(0, -1)); setText(t); }
    finally { setSending(false); }
  }

  async function watchJob(j) {
    const note = (s) => setMsgs((m) => [...m, { role: "system", text: s }]);
    try {
      const r = await pollJob(j.job_id, null, 4000, 1200000);
      if (r.status === "failed") return note(`Job failed: ${r.error}`);
      if (r.kind === "report") note(`Report ready: [Open HTML](${r.result.html}) · [Download PDF](${r.result.pdf})`);
      else note(`Diagnosis ready (${r.card?.badge}, ${r.card?.rca?.severity}). Likely cause (unverified): ${r.card?.rca?.likely_cause?.cause || "-"}`);
    } catch (e) { note(`Job status unknown: ${e.message}`); }
  }

  const hasAlarm = !!context?.inferenceid;
  const sug = conf?.suggestions || {};
  const limits = conf?.limits || {};

  const models = conf?.models || {};
  const b = spend?.budgets || {};
  if (!open) {
    return (
      <button className="chat-fab" onClick={() => setOpen(true)} aria-label="Open the Diagnostics Assistant">
        <BotIcon size={62} animated /><span className="fab-tip">Ask the Diagnostics Assistant</span>
      </button>
    );
  }

  return (
    <div className={`chat ${full ? "full" : "side"}`}>
      {full && (
        <aside className="chat-list">
          <button className="btn new" onClick={newChat}>+ New chat</button>
          <div className="muted small">Chats {sessions.length}/{limits.max_active_sessions_per_user ?? 3} · kept 1 day</div>
          {sessions.map((s) => (
            <div key={s.id} className={`sess ${s.id === sid ? "on" : ""}`} onClick={() => select(s.id)}>
              <span>{s.title}</span><span className="del" onClick={(e) => { e.stopPropagation(); del(s.id); }}>🗑</span>
            </div>
          ))}
        </aside>
      )}
      <section className="chat-main">
        <header className="chat-head">
          <BotIcon size={30} />
          <div className="ttl"><b>Diagnostics Assistant</b><span className="muted small">AI answers from your data · your team decides</span></div>
          {hasAlarm && <span className="ctx">{context.machine} · {context.alarmname}</span>}
          <span className="sp" />
          {!full && <button className="icon" onClick={newChat} title="New chat">＋</button>}
          <button className="icon" onClick={() => setFull(!full)} title={full ? "Side panel" : "Full screen"}>{full ? "⤡" : "⤢"}</button>
          <button className="icon" onClick={() => setOpen(false)} title="Close">✕</button>
        </header>

        <div className="chat-thread">
          {!msgs.length && (
            <div className="welcome">
              <div className="hero"><BotIcon size={64} animated /></div>
              <h3>How can I help?</h3>
              <p className="muted">Answers use the RCA cards, alarm data, machine masters and the knowledge base, and name their sources.</p>
              {hasAlarm ? (
                <>
                  <div className="sug-title">5 Why + 1 How for {context.alarmname} on {context.machine}</div>
                  <div className="chips col">
                    {(sug.five_why_one_how || []).map((s) => <button key={s.id} className="chip" onClick={() => send(s.ask)}>{s.label}</button>)}
                    {sug.five_why_all && <button className="chip strong" onClick={() => send(sug.five_why_all.ask)}>{sug.five_why_all.label}</button>}
                  </div>
                  {context.inferenceid && perm && <button className="chip deep" onClick={deep}>Deep analysis with Claude Opus 5.5{perm === "run" ? "" : " (needs approval)"}</button>}
                  <div className="sug-title">RCA</div>
                  <div className="chips">{(sug.rca_strategy || []).map((s) => <button key={s} className="chip" onClick={() => send(s)}>{s}</button>)}</div>
                </>
              ) : (
                <>
                  <div className="sug-title">Try</div>
                  <div className="chips">{(sug.general || []).map((s) => <button key={s} className="chip" onClick={() => send(s)}>{s}</button>)}</div>
                  <p className="muted small">Open an alarm on the screen to get the 5 Why + 1 How questions.</p>
                </>
              )}
            </div>
          )}
          {msgs.map((m, i) => (
            <div key={i} className={`msg ${m.role}`}>
              {m.role === "assistant" && <div className="avatar"><BotIcon size={30} /></div>}
              <div className="bubble">
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ a: ({ href, children }) => <a href={href} target="_blank" rel="noreferrer" onClick={fileClick(href)}>{children}</a> }}>{m.text}</ReactMarkdown>
                {m.role === "assistant" && (
                  <div className="meta">
                    {m.deep_analysis && <span className="deepb">Deep analysis · approved by {m.route?.approved_by}</span>}
                    <span className="model">{MODEL_NAME(m.model)}{m.route?.escalated ? " (escalated)" : ""}</span>
                    {(m.tools || []).filter((t) => t.source).map((t, j) => <span key={j} className="src">{t.source}</span>)}
                    {m.check && m.check.ok === false && <span className="warn">Some numbers could not be matched to a source: {m.check.unsupported_numbers?.join(", ")}</span>}
                    <span className="muted">{m.seconds}s</span>
                    {m.usage && <span className="muted" title={`input ${m.usage.input} · output ${m.usage.output} · cache read ${m.usage.cache_read || 0} · cache write ${m.usage.cache_write || 0} tokens, ${m.usage.calls || 1} model call(s)`}>
                      {kTok((m.usage.input || 0) + (m.usage.output || 0) + (m.usage.cache_read || 0) + (m.usage.cache_write || 0))} tokens · {usd(m.usage.usd)}</span>}
                    <button className="copy" onClick={() => navigator.clipboard?.writeText(m.text)}>Copy</button>
                  </div>
                )}
              </div>
            </div>
          ))}
          {sending && <div className="msg assistant"><div className="avatar"><BotIcon size={30} animated /></div><div className="bubble typing"><span /><span /><span /></div></div>}
          <div ref={endRef} />
        </div>

        {msgs.length > 0 && hasAlarm && (
          <div className="chips row">{(sug.five_why_one_how || []).map((s) => <button key={s.id} className="chip sm" onClick={() => send(s.ask)}>{s.label.split(":")[0]}</button>)}</div>
        )}
        {err && <div className="err">{err}{/open chats/.test(err) && !full && <button className="btn sm err-act" onClick={() => { setFull(true); setErr(""); }}>Show my chats</button>}</div>}
        <div className="composer">
          <textarea rows={1} value={text} placeholder="Ask about an alarm or a machine..." onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
          <button className="send" onClick={() => send()} disabled={sending || !text.trim()}>➤</button>
        </div>
        <div className="foot muted small">
          {conf ? `${conf.usage_today?.message ?? 0}/${limits.max_messages_per_user_per_day} messages · ${conf.usage_today?.report_machines ?? 0}/${limits.max_report_machines_per_user_per_day ?? 30} report machines today · ` : ""}
          {spend ? `AI spend today ${usd(spend.spent_today?.me?.usd)}${b.max_usd_per_user_per_day != null ? ` of $${b.max_usd_per_user_per_day}` : ""} · ` : ""}
          Basic: {MODEL_NAME(models.basic)} · chat: {MODEL_NAME(models.chat)} · reports, diagnoses, deep analysis: {MODEL_NAME(models.report)}. Check important steps on the machine.
        </div>
      </section>
    </div>
  );
}


