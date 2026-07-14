// ═══════════════════════════════════════════════════════════════════════
// AugMaint Diagnostics — frontend
// Talks to the FastAPI backend in main.py. The single-day/range toggle
// below maps directly onto:
//   /api/run       -> target_date (+ target_date_end when in range mode)
//   /api/backfill  -> start (+ end)
//   /api/report    -> start (+ end)
// Omitting the "end" field (or setting it equal to start) = single-day,
// exactly matching the backend contract.
// ═══════════════════════════════════════════════════════════════════════

const API = "";
let mode = "single";          // "single" | "range"
let currentRunId = null;
let lastResult = null;
let paretoChartInstance = null;

const $ = (id) => document.getElementById(id);
const todayStr = () => new Date().toISOString().slice(0, 10);

// ── init defaults ─────────────────────────────────────────────────────
$("dateSingle").value = todayStr();
$("reportStart").value = todayStr();

// ── Mode toggle (Single day / Date range) ───────────────────────────────
document.querySelectorAll("#modeToggle .mode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    mode = btn.dataset.mode;
    document.querySelectorAll("#modeToggle .mode-btn").forEach((b) => {
      b.classList.toggle("active", b === btn);
      b.setAttribute("aria-selected", b === btn ? "true" : "false");
    });
    $("singleDateBlock").classList.toggle("hidden", mode !== "single");
    $("rangeDateBlock").classList.toggle("hidden", mode !== "range");
  });
});

// ── Top N stepper ─────────────────────────────────────────────────────
$("topNMinus").addEventListener("click", () => {
  $("topN").value = Math.max(1, parseInt($("topN").value || "6") - 1);
});
$("topNPlus").addEventListener("click", () => {
  $("topN").value = Math.min(50, parseInt($("topN").value || "6") + 1);
});

// ── Theme toggle (visual only — dark is the design baseline) ───────────
$("themeToggle").addEventListener("click", () => {
  document.body.classList.toggle("light");
  $("themeLabel").textContent = document.body.classList.contains("light") ? "Light" : "Dark";
});

// ── Tabs ─────────────────────────────────────────────────────────────
document.querySelectorAll("#tabs .tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("#tabs .tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    document.querySelectorAll(".panel").forEach((p) => p.classList.add("hidden"));
    $(`panel-${tab.dataset.tab}`).classList.remove("hidden");
  });
});

function setStep(name, status) {
  const el = document.querySelector(`.step[data-step="${name}"]`);
  if (!el) return;
  el.classList.remove("running", "done", "error");
  if (status) el.classList.add(status);
}

function setStatus(text, cls) {
  const pill = $("statusPill");
  pill.textContent = text;
  pill.className = "status-pill" + (cls ? " " + cls : "");
}

// ═══════════════════════════════════════════════════════════════════════
// RUN PIPELINE
// ═══════════════════════════════════════════════════════════════════════
$("runBtn").addEventListener("click", runPipeline);

async function runPipeline() {
  const plant = $("plantId").value.trim();
  if (!plant) { alert("Plant ID cannot be empty."); return; }

  const body = { plant, top_n: parseInt($("topN").value || "6") };

  if (mode === "range") {
    const from = $("dateFrom").value, to = $("dateTo").value;
    if (!from || !to) { alert("Pick both a From and To date for range mode."); return; }
    body.target_date = from;
    body.target_date_end = to;
  } else {
    const d = $("dateSingle").value;
    if (!d) { alert("Pick a date."); return; }
    body.target_date = d;
  }

  $("runBtn").disabled = true;
  setStatus(mode === "range" ? "Running range…" : "Running…", "");
  ["pareto", "image", "dashboard", "rca"].forEach((s) => setStep(s, "running"));

  try {
    const res = await fetch(`${API}/api/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Pipeline failed");

    currentRunId = data.run_id;
    lastResult = data;
    ["pareto", "image", "dashboard", "rca"].forEach((s) => setStep(s, "done"));
    setStatus("✓ Pipeline complete ✓", "done");
    renderResult(data);
  } catch (err) {
    ["pareto", "image", "dashboard", "rca"].forEach((s) => setStep(s, "error"));
    setStatus("✗ " + err.message, "error");
  } finally {
    $("runBtn").disabled = false;
  }
}

function renderResult(data) {
  $("emptyState").classList.add("hidden");
  $("paretoContent").classList.remove("hidden");

  // Filter pill
  const dateLabel = data.is_range_result
    ? `${data.range_summary.start_date} → ${data.range_summary.end_date}`
    : data.resolved_date;
  $("filterPill").classList.remove("hidden");
  $("filterPill").innerHTML = `🚀 Results filtered for <strong>Date:</strong> ${dateLabel} &middot; <strong>Plant:</strong> ${data.plant}`;

  // Fallback banner
  if (data.date_fallback) {
    $("fallbackBanner").classList.remove("hidden");
    $("fallbackBanner").innerHTML = `⚠️ No alarm data was found for the date you selected. Showing the nearest available date instead: <strong>${data.resolved_date}</strong>.`;
  } else {
    $("fallbackBanner").classList.add("hidden");
  }

  // Range breakdown table (per-day, mirrors backfill's day-by-day loop)
  const rb = $("rangeBreakdown");
  if (data.is_range_result && data.range_breakdown && data.range_breakdown.length) {
    const rows = data.range_breakdown.map((r) => `
      <tr class="${r.is_headline ? "headline" : ""}">
        <td>${r.date}${r.is_headline ? " ⭐" : ""}</td>
        <td>${r.machine}</td>
        <td><span class="chip">${r.alarm_display}</span></td>
        <td class="num">${r.alarm_count}</td>
      </tr>`).join("");
    rb.classList.remove("hidden");
    rb.innerHTML = `
      <div class="card">
        <div class="card-title">Per-day breakdown — ${data.range_summary.days_ok}/${data.range_summary.days_total} day(s) analysed
          ${data.range_summary.days_skipped ? `(${data.range_summary.days_skipped} skipped)` : ""}
          &middot; headline day: ${data.range_summary.headline_date}</div>
        <table class="data-table">
          <thead><tr><th>Date</th><th>Machine</th><th>Alarm type</th><th class="num">Count</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  } else {
    rb.classList.add("hidden");
    rb.innerHTML = "";
  }

  // Metric row
  $("metricRow").innerHTML = `
    <div class="metric"><div class="metric-value">${data.target_machine}</div><div class="metric-label">Target machine</div></div>
    <div class="metric"><div class="metric-value">${data.alarm_display}</div><div class="metric-label">Alarm type</div></div>
    <div class="metric"><div class="metric-value">${data.alarm_count}</div><div class="metric-label">Alarm count</div></div>
    <div class="metric"><div class="metric-value orange">${(data.rca && data.rca.severity) || "—"}</div><div class="metric-label">Severity</div></div>
    <div class="metric"><div class="metric-value">${(data.rca && data.rca.confidence != null) ? Math.round(data.rca.confidence * 100) + "%" : "—"}</div><div class="metric-label">AI confidence</div></div>
    <div class="metric"><div class="metric-value">${(data.rca && data.rca.estimated_downtime) || "—"}</div><div class="metric-label">Est. downtime</div></div>
  `;

  // Machine list (colored-bar rows) + insight panel (stats + donut)
  renderMachineList(data.top_counts || [], data.machine_breakdown || {});
  renderInsightPanel(data.top_counts || [], data.rca || {});

  // Inspector panel
  $("confidenceBlock").classList.remove("hidden");
  const conf = data.rca && data.rca.confidence != null ? Math.round(data.rca.confidence * 100) : null;
  $("confidenceRing").textContent = conf != null ? conf + "%" : "--";
  $("confidenceRing").className = "confidence-ring " + (conf >= 80 ? "high" : conf >= 50 ? "medium" : "low");
  $("confidenceTitle").textContent = (data.rca && (data.rca.failure_mode || data.rca.root_cause_summary)) || "No summary";
  $("confidenceSub").textContent = "Severity: " + ((data.rca && data.rca.severity) || "—");

  $("detailList").innerHTML = `
    <li>Machine: <span>${data.target_machine}</span></li>
    <li>Alarm: <span>${data.alarm_display}</span></li>
    <li>Date: <span>${data.resolved_date}</span></li>`;

  $("downloadRcaBtn").href = `${API}/api/rca-download/${data.run_id}`;
  $("downloadDashBtn").href = data.has_dashboard ? `${API}/api/dashboard/${data.run_id}` : "#";

  // Image tab
  $("imageCard").innerHTML = data.has_image
    ? `<img class="anomaly-img" src="${API}/api/anomaly-image/${data.run_id}" alt="Anomaly image" />`
    : `<div class="empty-sub">No anomaly image available for this run.</div>`;

  // RCA tab
  renderRcaTab(data.rca || {});

  // Chat tab greeting
  renderChatIntro(data);
}

// Same palette used server-side in DiagnosticDashboard.PALETTE, kept in sync
// so the web list and the rendered dashboard PNG read as the same product.
const ROW_PALETTE = ["#ef4444", "#f97316", "#0ea5e9", "#4ade80", "#c084fc"];

let lastTopCounts = [];
let lastMachineBreakdown = {};

function renderMachineList(topCounts, machineBreakdown) {
  lastTopCounts = topCounts;
  lastMachineBreakdown = machineBreakdown || {};

  const sorted = [...topCounts].sort(
    (a, b) => (b.count ?? b.alarm_count ?? 0) - (a.count ?? a.alarm_count ?? 0)
  );

  const machines = sorted.map((row) => row.machine ?? row.target_machine ?? "—");
  const counts = sorted.map((row) => row.count ?? row.alarm_count ?? 0);
  const colors = sorted.map((_, i) => ROW_PALETTE[i % ROW_PALETTE.length]);

  // ── Bar chart (clickable — tap a bar to open that machine's full breakdown) ──
  const ctx = $("paretoChart").getContext("2d");
  if (paretoChartInstance) paretoChartInstance.destroy();
  paretoChartInstance = new Chart(ctx, {
    type: "bar",
    data: {
      labels: machines,
      datasets: [{
        data: counts,
        backgroundColor: colors,
        borderRadius: 6,
        maxBarThickness: 46,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      onClick: (evt, elements) => {
        if (!elements.length) return;
        const idx = elements[0].index;
        selectMachine(machines[idx], $("machineList"));
      },
      onHover: (evt, elements) => {
        evt.native.target.style.cursor = elements.length ? "pointer" : "default";
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (item) => `${item.raw} alarm(s) — tap for full breakdown`,
          },
        },
      },
      scales: {
        x: {
          ticks: { color: "#a0aec0", font: { size: 10.5 }, maxRotation: 40, minRotation: 0 },
          grid: { display: false },
        },
        y: {
          beginAtZero: true,
          ticks: { color: "#a0aec0", precision: 0 },
          grid: { color: "rgba(226,232,255,0.06)" },
        },
      },
    },
  });

  // ── Row list underneath (same data, easier to scan/tap on mobile) ──
  const list = $("machineList");
  list.innerHTML = sorted.map((row, i) => {
    const machine = row.machine ?? row.target_machine ?? "—";
    const alarm = row.display_alarm ?? row.alarm_type ?? "—";
    const count = row.count ?? row.alarm_count ?? 0;
    const color = ROW_PALETTE[i % ROW_PALETTE.length];
    return `
      <div class="machine-item" style="--bar-color:${color}" data-machine="${machine}">
        <span class="m-rank">${i + 1}</span>
        <div>
          <div class="m-id">${machine}</div>
          <div class="m-alarm">${alarm}</div>
        </div>
        <div class="m-count-wrap">
          <div class="m-count" style="color:${color}">${count}</div>
          <div class="m-count-label">alarms</div>
        </div>
      </div>`;
  }).join("");

  list.querySelectorAll(".machine-item").forEach((el) => {
    const color = el.style.getPropertyValue("--bar-color");
    el.style.borderLeft = `6px solid ${color}`;
    el.style.paddingLeft = "16px";
  });

  list.querySelectorAll(".machine-item").forEach((el) => {
    el.addEventListener("click", () => selectMachine(el.dataset.machine, list));
  });
}

function selectMachine(machineId, listEl) {
  listEl.querySelectorAll(".machine-item").forEach((el) => {
    el.classList.toggle("selected", el.dataset.machine === machineId);
  });

  // Full per-machine breakdown from the backend (every alarm type that
  // machine had on the resolved date) — not just whichever single row
  // happened to survive the top-N pareto truncation.
  const rows = lastMachineBreakdown[machineId] || [];

  const card = $("machineDrilldownCard");
  const title = $("machineDrilldownTitle");
  const tbody = document.querySelector("#machineDrilldownTable tbody");

  const total = rows.reduce((sum, r) => sum + (r.alarm_count || 0), 0);
  title.textContent = `${machineId} — ${total} alarm(s) across ${rows.length} type(s)`;
  tbody.innerHTML = rows.length
    ? rows.map((row, i) => `
      <tr>
        <td>${i + 1}</td>
        <td>${machineId}</td>
        <td><span class="chip">${row.alarm_display}</span></td>
        <td class="num">${row.alarm_count}</td>
      </tr>`).join("")
    : `<tr><td colspan="4">No breakdown available for this machine.</td></tr>`;
  card.classList.remove("hidden");
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

let donutChartInstance = null;

function renderInsightPanel(topCounts, rca) {
  const total = topCounts.reduce((sum, r) => sum + (r.count ?? r.alarm_count ?? 0), 0);
  const machines = new Set(topCounts.map((r) => r.machine ?? r.target_machine)).size;

  $("statTotal").textContent = total || "—";
  $("statMachines").textContent = machines || "—";
  $("statSeverity").textContent = rca.severity || "—";
  $("donutCenterNum").textContent = total || "—";

  // Donut shows alarm-type distribution across the top-N result — the data
  // we actually have. (RCA severity is currently only computed for the #1
  // machine, not every row, so a severity-split donut would be fabricated
  // for every other slice — swap this in once every row carries severity.)
  const byType = {};
  topCounts.forEach((r) => {
    const label = r.display_alarm ?? r.alarm_type ?? "Unknown";
    byType[label] = (byType[label] || 0) + (r.count ?? r.alarm_count ?? 0);
  });
  const labels = Object.keys(byType);
  const values = Object.values(byType);
  const colors = labels.map((_, i) => ROW_PALETTE[i % ROW_PALETTE.length]);

  const ctx = $("donutChart").getContext("2d");
  if (donutChartInstance) donutChartInstance.destroy();
  donutChartInstance = new Chart(ctx, {
    type: "doughnut",
    data: { labels, datasets: [{ data: values, backgroundColor: colors, borderWidth: 0 }] },
    options: {
      cutout: "72%",
      plugins: { legend: { display: false }, tooltip: { enabled: true } },
      responsive: false,
    },
  });

  $("donutLegend").innerHTML = labels.map((label, i) => `
    <div class="donut-legend-row">
      <span class="donut-legend-dot" style="background:${colors[i]}"></span>
      ${label} &middot; ${values[i]}
    </div>`).join("");
}

function renderRcaTab(rca) {
  const blocks = [];
  if (rca.root_cause_summary) blocks.push(`<div class="rca-block"><h4>Root cause summary</h4><p>${rca.root_cause_summary}</p></div>`);
  if (rca.failure_mode) blocks.push(`<div class="rca-block"><h4>Failure mode</h4><p>${rca.failure_mode}</p></div>`);
  if (rca.severity) blocks.push(`<div class="rca-block"><h4>Severity</h4><p>${rca.severity}</p></div>`);
  if (Array.isArray(rca.immediate_actions) && rca.immediate_actions.length) {
    blocks.push(`<div class="rca-block"><h4>Immediate actions</h4><ul>${rca.immediate_actions.map((a) => `<li>${a}</li>`).join("")}</ul></div>`);
  }
  $("rcaCard").innerHTML = blocks.length ? blocks.join("") : `<div class="empty-sub">No RCA content returned for this run.</div>`;
}

function renderChatIntro(data) {
  $("chatWindow").innerHTML = `
    <div class="chat-msg">
      <div class="chat-avatar">🤖</div>
      <div class="chat-bubble">
        <div class="who">AugMaint AI</div>
        <p>I've analysed <strong>${data.target_machine}</strong> for ${data.resolved_date}. Detected
        <strong>${(data.rca && data.rca.failure_mode) || data.alarm_display}</strong>
        ${data.rca && data.rca.confidence != null ? `at ${Math.round(data.rca.confidence * 100)}% confidence` : ""}
        ${data.rca && data.rca.severity ? `(severity: ${data.rca.severity})` : ""}. What would you like to know?</p>
      </div>
    </div>`;
  $("suggestedRow").innerHTML = ["Urgent steps?", "Spare parts needed?", "Repair time & cost?"]
    .map((q) => `<button type="button">${q}</button>`).join("");
  $("suggestedRow").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => sendChat(b.textContent))
  );
}

// ═══════════════════════════════════════════════════════════════════════
// CHAT
// ═══════════════════════════════════════════════════════════════════════
$("chatSend").addEventListener("click", () => sendChat($("chatInput").value));
$("chatInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") sendChat($("chatInput").value);
});

async function sendChat(message) {
  message = (message || "").trim();
  if (!message || !currentRunId) return;
  $("chatInput").value = "";

  const win = $("chatWindow");
  win.insertAdjacentHTML("beforeend", `
    <div class="chat-msg user">
      <div class="chat-avatar">🧑</div>
      <div class="chat-bubble"><div class="who">You</div><p>${message}</p></div>
    </div>`);
  win.scrollTop = win.scrollHeight;

  try {
    const res = await fetch(`${API}/api/chat/${currentRunId}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, lang: $("langSelect").value }),
    });
    const data = await res.json();
    win.insertAdjacentHTML("beforeend", `
      <div class="chat-msg">
        <div class="chat-avatar">🤖</div>
        <div class="chat-bubble"><div class="who">AugMaint AI</div><p>${data.answer}</p></div>
      </div>`);
    win.scrollTop = win.scrollHeight;
  } catch (err) {
    win.insertAdjacentHTML("beforeend", `<div class="empty-sub">⚠️ Chat failed: ${err.message}</div>`);
  }
}

// ═══════════════════════════════════════════════════════════════════════
// REPORT — start + optional end, same single-day/range contract
// ═══════════════════════════════════════════════════════════════════════
$("reportBtn").addEventListener("click", async () => {
  const start = $("reportStart").value;
  const end = $("reportEnd").value; // optional
  if (!start) { alert("Pick a start date."); return; }

  $("reportBtn").disabled = true;
  $("reportBtn").textContent = "Generating…";
  try {
    const res = await fetch(`${API}/api/report`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ start, end: end || undefined, plant: $("plantId").value.trim() }),
    });
    const data = await res.json();

    if (data.empty) {
      showMissingBanner(data.missing_dates, `No incidents found in this date range.`);
      return;
    }
    showMissingBanner(data.missing_dates, null);
    if (data.html_url) window.open(data.html_url, "_blank");
  } catch (err) {
    alert("Report generation failed: " + err.message);
  } finally {
    $("reportBtn").disabled = false;
    $("reportBtn").innerHTML = "📄 Generate report";
  }
});

function showMissingBanner(missingDates, forcedMsg) {
  const el = $("missingBanner");
  if (forcedMsg) {
    el.classList.remove("hidden");
    el.textContent = "⚠️ " + forcedMsg;
    return;
  }
  if (missingDates && missingDates.length) {
    el.classList.remove("hidden");
    el.textContent = `⚠️ ${missingDates.length} day(s) in this range have no RCA data on disk (never run or backfilled): ${missingDates.join(", ")}`;
  } else {
    el.classList.add("hidden");
  }
}

// ═══════════════════════════════════════════════════════════════════════
// BACKFILL — start + optional end
// ═══════════════════════════════════════════════════════════════════════
$("backfillBtn").addEventListener("click", async () => {
  const plant = $("plantId").value.trim();
  const from = $("backfillFrom").value;
  const to = $("backfillTo").value;
  if (!plant) { alert("Plant ID cannot be empty."); return; }
  if (!from) { alert("Pick a From date."); return; }

  $("backfillBtn").disabled = true;
  $("backfillBtn").textContent = "Backfilling…";
  try {
    const res = await fetch(`${API}/api/backfill`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ start: from, end: to || undefined, plant, top_n: parseInt($("topN").value || "6") }),
    });
    const data = await res.json();
    const box = $("backfillSummary");
    box.classList.remove("hidden");
    box.textContent = `✓ Backfill complete — ${data.ok} of ${data.total} day(s) completed · ${data.skipped} skipped`;

    // Auto-jump report pickers to the range just backfilled (mirrors app.py)
    if (data.report_start) $("reportStart").value = data.report_start;
    if (data.report_end) $("reportEnd").value = data.report_end;
  } catch (err) {
    alert("Backfill failed: " + err.message);
  } finally {
    $("backfillBtn").disabled = false;
    $("backfillBtn").innerHTML = "⏪ Run backfill";
  }
});