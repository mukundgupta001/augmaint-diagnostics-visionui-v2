// Thin client for /api/v2. In the Augmaint shell, `params.getToken()` provides the Cognito id_token;
// locally the user id goes in X-User-Id.
let _base = "";
let _user = "local-user";
let _getToken = null;
// Approval is at user role level. Locally everyone has the approved role (server: roles.local_default);
// ?role=diagnostics_viewer in the URL tests the other role. In the Augmaint shell the role comes from RBAC (P2).
let _role = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("role") || "" : "";
let _me = null;
export const getMe = async () => (_me ||= await req("GET", "/me").catch(() => ({ permissions: {} })));

export function configureApi({ baseUrl = "", user, getToken, role } = {}) {
  _base = baseUrl;
  if (user) _user = user;
  if (role != null) _role = role;
  if (getToken) _getToken = getToken;
}

async function authHeaders(extra = {}) {
  // In the shell only the token is sent: the server takes user and role from it, and the shared API Gateway's CORS
  // list need not allow custom headers. Locally (no token) the user id and test role go in headers.
  if (_getToken) return { ...extra, Authorization: await _getToken() };   // Cognito id_token, sent raw (JWT authorizer)
  const headers = { "X-User-Id": _user, ...extra };
  if (_role) headers["X-User-Role"] = _role;
  return headers;
}

// True inside the Augmaint shell: files (report, chart) then need the token, which a plain link or <img> cannot send.
export const needsAuthFetch = () => !!_getToken;
export async function fetchBlobUrl(path) {
  const r = await fetch(`${_base}${path}`, { headers: await authHeaders() });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return URL.createObjectURL(await r.blob());
}
export async function openFile(path) {
  const w = window.open("", "_blank");                          // opened in the click, so pop-up blockers allow it
  try { const u = await fetchBlobUrl(path); if (w) w.location.href = u; } catch (e) { if (w) w.close(); throw e; }
}

// onClick for report / file links: in the shell the file is fetched with the token; elsewhere the plain link works.
export const fileClick = (href) => (e) => {
  if (!needsAuthFetch() || !href || !href.startsWith("/api/")) return;
  e.preventDefault();
  openFile(href).catch((err) => alert(`Could not open the file: ${err.message}`));
};

async function req(method, path, body) {
  const headers = await authHeaders({ "Content-Type": "application/json" });
  const r = await fetch(`${_base}/api/v2${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
}

// Reuse the newest open chat (keeps the 3-chat limit free); start one only if none is open.
export async function currentChat(context) {
  if (window.__augChatSid) return window.__augChatSid;
  const s = await req("GET", "/chat/sessions");
  const id = s.sessions[0]?.id || (await req("POST", "/chat/sessions", { context })).id;
  window.__augChatSid = id;
  return id;
}

// Open the chat from anywhere (RCA panel buttons); Chat.jsx listens. detail: { ask?: string }
export const openChat = (detail = {}) => window.dispatchEvent(new CustomEvent("aug-chat", { detail }));

export const api = {
  filters: (shopId) => req("GET", `/filters${shopId != null ? `?shop_id=${shopId}` : ""}`),
  machines: (f) => req("POST", "/selfanalysis/machines", f),
  alarms: (f) => req("POST", "/selfanalysis/alarms", f),
  rca: (inferenceid, force = false) => req("POST", "/rca", { inferenceid, force }),
  job: (id) => req("GET", `/jobs/${id}`),
  report: (inferenceids, title, diagnose_missing = false) => req("POST", "/report", { inferenceids, title, diagnose_missing }),
  parameters: (eq, caseId) => req("GET", `/parameters/${encodeURIComponent(eq)}${caseId ? `?case_id=${caseId}` : ""}`),
  customTrend: (eq, body) => req("POST", `/parameters/${encodeURIComponent(eq)}/custom-trend`, body),
  explore: (eq, body) => req("POST", `/parameters/${encodeURIComponent(eq)}/explore`, body),
  cycles: (eq, body) => req("POST", `/parameters/${encodeURIComponent(eq)}/cycles`, body),
  trend: (eq, body) => req("POST", `/parameters/${encodeURIComponent(eq)}/trend`, body),
  lifecycle: (eq, caseId) => req("GET", `/lifecycle/${encodeURIComponent(eq)}${caseId ? `?case_id=${caseId}` : ""}`),
  thresholds: (eq, element) => req("GET", `/thresholds/${encodeURIComponent(eq)}${element ? `?element=${encodeURIComponent(element)}` : ""}`),
  thresholdChange: (body) => req("POST", "/threshold-change-request", body),
  chatConfig: () => req("GET", "/chat/config"),
  chatSessions: () => req("GET", "/chat/sessions"),
  chatNew: (context) => req("POST", "/chat/sessions", { context }),
  chatGet: (id) => req("GET", `/chat/sessions/${id}`),
  chatDelete: (id) => req("DELETE", `/chat/sessions/${id}`),
  chatSend: (id, text, context) => req("POST", `/chat/sessions/${id}/messages`, { text, context }),
  me: () => getMe(),
  usage: (days = 1, mine = true) => req("GET", `/usage?days=${days}&mine=${mine}`),
  deepRequest: (body) => req("POST", "/deep-analysis-request", body),
  approvals: (status) => req("GET", `/approvals${status ? `?status=${status}` : ""}`),
  approval: (id) => req("GET", `/approvals/${id}`),
  decide: (id, approve, note = "") => req("POST", `/approvals/${id}/decision`, { approve, note }),
  feedback: (caseId) => req("GET", `/rca/${encodeURIComponent(caseId)}/feedback`),
  sendFeedback: (caseId, body) => req("POST", `/rca/${encodeURIComponent(caseId)}/feedback`, body),
  chartUrl: (caseId) => `${_base}/api/v2/rca/${caseId}/chart`,
};

export async function pollJob(id, onTick, everyMs = 3000, maxMs = 300000) {
  const t0 = Date.now();
  for (;;) {
    const j = await api.job(id);
    onTick && onTick(j);
    if (j.status === "done" || j.status === "failed") return j;
    if (Date.now() - t0 > maxMs) throw new Error("timed out");
    await new Promise((r) => setTimeout(r, everyMs));
  }
}


