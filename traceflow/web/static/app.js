/* traceflow web UI — plain JavaScript, no build step. */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const el = (tag, attrs = {}, html = "") => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (html) node.innerHTML = html;
    return node;
  };
  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (n) => Number(n || 0).toLocaleString("en-US");
  const date = (iso) => (iso ? iso.replace("T", " ").slice(0, 16) : "–");
  const shortSymbol = (symbol) => {
    const parts = String(symbol || "").split(".");
    const i = parts.findIndex((p) => /^[A-Z~]/.test(p));
    return i >= 0 ? parts.slice(i).join(".") : parts.slice(-2).join(".");
  };
  const STATUSES = ["new", "ongoing", "back", "quiet"];
  const STATUS_HELP = {
    new: "Reports in this file and no earlier file",
    ongoing: "Reports in this file and the previous one",
    back: "Reports in this file and an earlier file, but not the previous one",
    quiet: "No reports in this file",
  };

  const state = { app: null, issues: [], filter: "all", query: "", sort: "rank", open: null, reports: { offset: 0, q: "" } };

  // ------------------------------------------------------------------ api
  async function api(path, options = {}) {
    const res = await fetch(path, options);
    let body = null;
    try { body = await res.json(); } catch { /* empty */ }
    if (!res.ok) {
      const err = new Error((body && body.error) || `${res.status} ${res.statusText}`);
      err.status = res.status;
      err.body = body;
      throw err;
    }
    return body;
  }

  async function refresh() {
    const [app, issues] = await Promise.all([api("/api/state"), api("/api/issues")]);
    state.app = app;
    state.issues = issues;
    render();
  }

  // ------------------------------------------------------------------ ingest
  function busy(on, text = "Processing…") {
    $("#busy").hidden = !on;
    $("#busy-text").textContent = text;
  }

  async function ingest(run, label, retry) {
    busy(true, `Processing ${label}…`);
    try {
      const out = await run(false);
      state.app = out.state;
      state.issues = await api("/api/issues");
      render();
      const r = out.result;
      toast(`${label}: ${fmt(r.added)} reports added · ${fmt(r.duplicates)} duplicates · ${fmt(r.invalid)} invalid`);
    } catch (err) {
      if (err.status === 409 && retry) {
        toast(err.message, "error", { label: "Process anyway", run: () => ingest(() => retry(), label) });
      } else {
        toast(err.message, "error");
      }
    } finally {
      busy(false);
    }
  }

  function ingestFile(file) {
    if (!file) return;
    const send = (force) =>
      file.text().then((text) =>
        api(`/api/ingest?name=${encodeURIComponent(file.name)}${force ? "&force=1" : ""}`, {
          method: "POST",
          headers: { "Content-Type": "text/plain; charset=utf-8" },
          body: text,
        })
      );
    ingest(send, file.name, () => send(true));
  }

  function ingestSample(week) {
    const send = (force) => api(`/api/ingest-sample?week=${week}${force ? "&force=1" : ""}`, { method: "POST" });
    ingest(send, `reports-week${week}.txt`, () => send(true));
  }

  // ------------------------------------------------------------------ render
  function render() {
    const app = state.app;
    const hasData = app && app.files.length > 0;
    $("#empty-state").hidden = hasData;
    $("#timeline").hidden = !hasData;
    $("#summary").hidden = !hasData;
    $("#issues-panel").hidden = !hasData;
    renderSamples();
    if (!hasData) return;
    renderTimeline();
    renderSummary();
    renderTabs();
    renderIssues();
  }

  function renderSamples() {
    const box = $("#samples");
    const samples = (state.app && state.app.samples) || [];
    if (!samples.length) { box.innerHTML = ""; return; }
    const processed = new Set(state.app.files.map((f) => f.name));
    const next = samples.find((s) => !processed.has(s.name));
    box.innerHTML = `<span class="samples-label">Sample data</span>`;
    for (const s of samples) {
      const done = processed.has(s.name);
      const btn = el("button", { class: `btn small sample-btn${done ? " done" : ""}${next && next.week === s.week ? " next" : ""}`, "data-week": s.week });
      btn.innerHTML = done
        ? `<svg class="check" viewBox="0 0 24 24"><path d="M5 12l5 5L20 7" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>Week ${s.week}`
        : `Week ${s.week}`;
      btn.title = done ? `${s.name} already processed (click to process again)` : `Process ${s.name}`;
      btn.addEventListener("click", () => ingestSample(s.week));
      box.append(btn);
    }
  }

  function renderTimeline() {
    const files = state.app.files;
    const box = $("#timeline");
    box.innerHTML = "";
    files.forEach((f, i) => {
      if (i) box.append(el("span", { class: "tl-arrow" }, "→"));
      box.append(el("div", { class: `tl-item${i === files.length - 1 ? " latest" : ""}`, title: `Processed ${f.processed_at}` },
        `<span class="tl-seq">${f.seq}</span><span><span class="tl-name">${esc(f.name)}</span><br>${fmt(f.added)} added · ${f.new_issues} new issues</span>`));
    });
  }

  function renderSummary() {
    const f = state.app.latest;
    const counts = Object.fromEntries(STATUSES.map((s) => [s, state.issues.filter((i) => i.status === s).length]));
    const total = state.issues.length || 1;
    const reasons = Object.entries(f.invalid_reasons || {}).map(([k, v]) => `${esc(k)} ×${v}`).join(" · ");
    const box = $("#summary");
    box.innerHTML = `
      <div class="stat good"><div class="stat-label">Added to issues</div><div class="stat-value">${fmt(f.added)}</div>
        <div class="stat-note">of ${fmt(f.blocks)} report blocks in ${esc(f.name)}</div></div>
      <div class="stat warn clickable" data-rejected="duplicate"><div class="stat-label">Duplicates</div><div class="stat-value">${fmt(f.duplicates)}</div>
        <div class="stat-note">report ID already processed</div></div>
      <div class="stat bad clickable" data-rejected="invalid"><div class="stat-label">Invalid</div><div class="stat-value">${fmt(f.invalid)}</div>
        <div class="stat-note" title="${reasons}">${Object.entries(f.invalid_reasons || {}).slice(0, 3).map(([k, v]) => `${esc(k)} ×${v}`).join(" · ") || "none"}${Object.keys(f.invalid_reasons || {}).length > 3 ? " …" : ""}</div></div>
      <div class="stat"><div class="stat-label">Issues</div><div class="stat-value">${fmt(state.issues.length)}</div>
        <div class="stat-note">${f.new_issues} new this file${f.linked_signatures ? ` · ${f.linked_signatures} code change${f.linked_signatures > 1 ? "s" : ""} matched to existing issues` : ""}</div></div>
      <div class="stat status-card" style="grid-column: span 2; min-width: 0">
        <div class="stat-label">Status after file #${f.seq}</div>
        <div class="status-bar">${STATUSES.map((s) => `<span style="width:${(counts[s] / total) * 100}%;background:var(--bar-${s})" title="${s}: ${counts[s]}"></span>`).join("")}</div>
        <div class="legend">${STATUSES.map((s) => `<span title="${STATUS_HELP[s]}"><i style="background:var(--bar-${s})"></i>${counts[s]} ${s}</span>`).join("")}</div>
      </div>`;
    box.querySelectorAll("[data-rejected]").forEach((card) => card.addEventListener("click", () => showRejected(f.seq, card.dataset.rejected)));
  }

  function renderTabs() {
    const tabs = $("#status-tabs");
    const items = [["all", state.issues.length], ...STATUSES.map((s) => [s, state.issues.filter((i) => i.status === s).length])];
    tabs.innerHTML = items.map(([key, n]) =>
      `<button class="tab${state.filter === key ? " active" : ""}" data-filter="${key}" role="tab" title="${STATUS_HELP[key] || "All issues"}">${key}<span class="count">${n}</span></button>`).join("");
    tabs.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => { state.filter = t.dataset.filter; renderTabs(); renderIssues(); }));
  }

  function visibleIssues() {
    const q = state.query.trim().toLowerCase();
    let list = state.issues.filter((i) => state.filter === "all" || i.status === state.filter);
    if (q) list = list.filter((i) => `${i.id} ${i.title} ${i.culprit} ${i.releases.join(" ")}`.toLowerCase().includes(q));
    const by = state.sort;
    if (by !== "rank") list = [...list].sort((a, b) => (by === "last_seen" ? b.last_seen.localeCompare(a.last_seen) : b[by] - a[by]) || a.rank - b.rank);
    return list;
  }

  function trend(issue) {
    if (issue.status === "quiet") return `<span class="trend flat">quiet</span>`;
    if (!issue.users_prev) return `<span class="trend up">${issue.status === "back" ? "returned" : "new"}</span>`;
    const change = (issue.users_now - issue.users_prev) / issue.users_prev;
    if (Math.abs(change) < 0.1) return `<span class="trend flat">→ steady</span>`;
    const pct = `${change > 0 ? "+" : ""}${Math.round(change * 100)}%`;
    return `<span class="trend ${change > 0 ? "up" : "down"}">${change > 0 ? "▲" : "▼"} ${pct}</span>`;
  }

  function spark(weekly) {
    const max = Math.max(1, ...weekly.map((w) => w.reports));
    return `<div class="spark" title="${weekly.map((w) => `file #${w.seq}: ${w.reports} reports, ${w.users} users`).join("\n")}">${weekly
      .map((w, i) => `<span class="${i === weekly.length - 1 ? "latest" : ""}" style="height:${Math.max(2, (w.reports / max) * 28)}px"></span>`).join("")}</div>`;
  }

  function splitTitle(issue) {
    const [head, ...rest] = issue.title.split(": ");
    const match = head.match(/^(.*?) in (.*)$/);
    return { exc: match ? match[1] : head, where: match ? match[2] : "", msg: rest.join(": ") };
  }

  function releaseChips(releases) {
    const shown = releases.length > 4 ? [releases[0], "…", ...releases.slice(-2)] : releases;
    return `<div class="releases">${shown.map((r) => `<span class="rel">${esc(r)}</span>`).join("")}</div>`;
  }

  function renderIssues() {
    const body = $("#issues-body");
    const list = visibleIssues();
    $("#no-match").hidden = list.length > 0;
    body.innerHTML = list.map((i) => {
      const t = splitTitle(i);
      return `<tr data-id="${esc(i.id)}" class="${i.status === "quiet" ? "is-quiet" : ""}">
        <td class="num rank"><span class="rank-badge${i.rank <= 3 ? " top" : ""}">${i.rank}</span></td>
        <td class="issue-cell">
          <div class="issue-title"><span class="issue-exc">${esc(t.exc)}</span><span class="issue-where">${esc(t.where)}</span></div>
          ${t.msg ? `<div class="issue-msg" title="${esc(t.msg)}">${esc(t.msg)}</div>` : ""}
          <div class="issue-id">${esc(i.id)}${i.signatures > 1 ? `<span class="tag link-tag" title="Reports from changed code were matched to this issue">${i.signatures} code versions</span>` : ""}</div>
        </td>
        <td><span class="pill ${i.status}" title="${STATUS_HELP[i.status]}">${i.status}</span></td>
        <td class="num"><span class="users-now">${fmt(i.users_now)}</span>${trend(i)}</td>
        <td>${spark(i.weekly)}</td>
        <td class="num">${fmt(i.reports)}</td>
        <td class="num">${fmt(i.users)}</td>
        <td class="dates"><b>first</b>${date(i.first_seen)}<br><b>last</b>${date(i.last_seen)}</td>
        <td>${releaseChips(i.releases)}</td>
      </tr>`;
    }).join("");
  }

  // ------------------------------------------------------------------ drawer
  async function openIssue(id, push = true) {
    state.open = id;
    state.reports = { offset: 0, q: "" };
    if (push && location.hash !== `#/issue/${id}`) history.pushState(null, "", `#/issue/${id}`);
    const drawer = $("#drawer");
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    $("#drawer-body").innerHTML = `<div class="spinner"></div>`;
    try {
      const issue = await api(`/api/issues/${encodeURIComponent(id)}`);
      if (state.open !== id) return;
      renderIssue(issue);
      loadReports();
    } catch (err) {
      $("#drawer-body").innerHTML = `<p>${esc(err.message)}</p>`;
    }
  }

  function closeIssue(push = true) {
    state.open = null;
    const drawer = $("#drawer");
    drawer.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
    if (push && location.hash) history.pushState(null, "", location.pathname);
  }

  function renderTrace(trace, culprit, location) {
    const culpritName = culprit ? culprit.replace(/\$N/g, "$") : "";
    // OOM issues are located by class: highlight the first frame of that class.
    const culpritClass = location && !location.startsWith("~lib:") && location !== culprit ? location.replace(/\$N/g, "$") + "." : "";
    let marked = false;
    const lines = trace.split("\n").map((line) => {
      const frame = line.match(/^\s*at\s+([^\s(]+)/);
      let cls = "ln";
      if (frame) {
        const sym = frame[1];
        const lib = /^(java|javax|jdk|sun|kotlin|kotlinx|android|androidx|com\.android|dalvik|libcore|okhttp3|okio|retrofit2|com\.squareup|com\.google|org\.)\.?/.test(sym);
        cls += lib ? " lib" : " app";
        const normal = sym.replace(/\$\d+/g, "$");
        if (!marked && !lib && ((culpritName && normal === culpritName) || (culpritClass && normal.startsWith(culpritClass)))) {
          cls += " culprit"; marked = true;
        }
      } else if (/^\s*Caused by:/.test(line) || /^\s*Suppressed:/.test(line)) {
        cls += " cause";
      } else if (!/^\s*\.\.\./.test(line)) {
        cls += " exc";
      } else {
        cls += " lib";
      }
      return `<span class="${cls}">${esc(line)}</span>`;
    });
    return `<pre class="trace">${lines.join("")}</pre>`;
  }

  function renderIssue(issue) {
    const t = splitTitle(issue);
    const latestSig = issue.signature_list[issue.signature_list.length - 1];
    if (latestSig && latestSig.template) t.msg = latestSig.template;  // untruncated
    $("#drawer-meta").innerHTML = `<span class="id">${esc(issue.id)}</span><span class="pill ${issue.status}">${issue.status}</span><span>rank #${issue.rank} by impact now</span>`;
    const caught = issue.reports - issue.crash_reports;
    const maxWeek = Math.max(1, ...issue.weekly.map((w) => w.reports));
    const files = state.app.files;
    const maxRel = Math.max(1, ...issue.release_breakdown.map((r) => r.reports));
    const example = issue.example;
    $("#drawer-body").innerHTML = `
      <div>
        <h2 class="d-title">${esc(t.exc)} <span class="issue-where">in ${esc(t.where)}</span></h2>
        ${t.msg ? `<div class="d-template">${esc(t.msg)}</div>` : ""}
      </div>
      <div class="tiles">
        <div class="tile"><div class="stat-label">Users now</div><div class="stat-value">${fmt(issue.users_now)}</div><div class="stat-note">${fmt(issue.crash_users_now)} crashed · file #${files.length}</div></div>
        <div class="tile"><div class="stat-label">Users total</div><div class="stat-value">${fmt(issue.users)}</div><div class="stat-note">reports without a user are not counted</div></div>
        <div class="tile"><div class="stat-label">Reports</div><div class="stat-value">${fmt(issue.reports)}</div><div class="stat-note">${fmt(issue.crash_reports)} crashed · ${fmt(caught)} caught</div></div>
        <div class="tile"><div class="stat-label">First seen</div><div class="stat-value" style="font-size:15px">${date(issue.first_seen)}</div><div class="stat-note">last ${date(issue.last_seen)}</div></div>
      </div>
      <div class="section">
        <h4>Reports per processed file <span class="chart-legend"><span><i></i>reports</span><span><i class="users"></i>users</span></span></h4>
        <div class="chart">${issue.weekly.map((w) => {
          const name = (files.find((f) => f.seq === w.seq) || {}).name || `#${w.seq}`;
          return `<div class="chart-col" title="${esc(name)}"><div class="chart-bars">
            <div class="chart-bar" style="height:${(w.reports / maxWeek) * 100}%"><span>${fmt(w.reports)}</span></div>
            <div class="chart-bar users" style="height:${(w.users / maxWeek) * 100}%"></div></div>
            <div class="chart-label">#${w.seq} ${esc(name.replace(/\.txt$/, ""))}</div></div>`;
        }).join("")}</div>
      </div>
      <div class="section">
        <h4>Affected releases</h4>
        <div class="hbars">${issue.release_breakdown.map((r) => `<div class="hbar"><span class="mono">${esc(r.release)}</span>
          <div class="hbar-track"><div class="hbar-fill" style="width:${(r.reports / maxRel) * 100}%"></div></div>
          <span class="num">${fmt(r.reports)}</span></div>`).join("")}</div>
      </div>
      <div class="section">
        <h4>Fingerprints grouped into this issue</h4>
        <div class="fingerprints">${issue.signature_list.map((s) => `<div class="fp">
          <div class="fp-head"><span><b>${esc(s.exception)}</b> at <span class="issue-where">${esc(shortSymbol(s.culprit))}</span></span>
            <span class="stat-note">${fmt(s.reports)} reports · ${s.releases.map(esc).join(", ")} · since file #${s.first_seq}</span></div>
          ${s.path.length ? `<div class="fp-path">${s.path.map((p) => esc(shortSymbol(p))).join(" ← ")}</div>` : ""}
          ${s.link_reason ? `<div class="fp-link">↳ matched to this issue: ${esc(s.link_reason)}</div>` : ""}
        </div>`).join("")}</div>
      </div>
      ${example ? `<div class="section">
        <h4>Example stack trace <span class="stat-note" style="text-transform:none;letter-spacing:0">latest report ${esc(example.id)} · ${esc(example.release)} · ${esc(example.device)}</span></h4>
        ${(() => {
          const sig = issue.signature_list.find((s) => s.key === example.signature) || {};
          return renderTrace(example.trace, sig.culprit || issue.culprit, sig.location);
        })()}
        <div class="trace-note"><span><i style="background:#fff;outline:1px solid var(--border-strong)"></i>culprit frame used for grouping</span><span><i style="background:var(--code-app)"></i>app code</span><span><i style="background:var(--code-dim)"></i>platform / libraries</span></div>
      </div>` : ""}
      <div class="section" id="reports-section">
        <h4>All reports <span class="reports-tools">
          <label class="search"><svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M20 20l-4-4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
          <input id="report-search" type="search" placeholder="ID, user, device, release"></label></span></h4>
        <div id="reports-box"><div class="spinner"></div></div>
      </div>`;
    let timer;
    $("#report-search").addEventListener("input", (e) => {
      clearTimeout(timer);
      timer = setTimeout(() => { state.reports = { offset: 0, q: e.target.value }; loadReports(); }, 220);
    });
  }

  async function loadReports() {
    const id = state.open;
    if (!id) return;
    const { offset, q } = state.reports;
    const limit = 25;
    const page = await api(`/api/issues/${encodeURIComponent(id)}/reports?offset=${offset}&limit=${limit}&q=${encodeURIComponent(q)}`);
    if (state.open !== id) return;
    const box = $("#reports-box");
    if (!box) return;
    box.innerHTML = `<div class="table-wrap"><table class="reports"><thead><tr><th>Report</th><th>Time</th><th>Release</th><th>User</th><th>Crashed</th><th>Device</th><th>File</th></tr></thead>
      <tbody>${page.items.map((r) => `<tr class="r-row" data-report="${esc(r.id)}">
        <td class="mono">${esc(r.id)}</td><td>${date(r.time)}</td><td class="mono">${esc(r.release)}</td>
        <td class="mono">${esc(r.user || "–")}</td><td class="${r.crashed ? "crashed-yes" : "crashed-no"}">${r.crashed ? "yes" : "no (caught)"}</td>
        <td>${esc(r.device)}</td><td>${esc(r.file_name)}</td></tr>`).join("")}</tbody></table></div>
      <div class="pager"><span>${page.total ? `${fmt(offset + 1)}–${fmt(offset + page.items.length)} of ${fmt(page.total)}` : "No reports match"} · click a row for its stack trace</span>
        <span class="pager-buttons"><button class="btn small" id="prev" ${offset === 0 ? "disabled" : ""}>← Newer</button>
        <button class="btn small" id="next" ${offset + limit >= page.total ? "disabled" : ""}>Older →</button></span></div>`;
    const traces = Object.fromEntries(page.items.map((r) => [r.id, r]));
    box.querySelectorAll(".r-row").forEach((row) => row.addEventListener("click", () => {
      const next = row.nextElementSibling;
      if (next && next.classList.contains("r-trace")) { next.remove(); return; }
      const tr = el("tr", { class: "r-trace" });
      tr.innerHTML = `<td colspan="7">${renderTrace(traces[row.dataset.report].trace, "")}</td>`;
      row.after(tr);
    }));
    $("#prev", box).addEventListener("click", () => { state.reports.offset = Math.max(0, offset - limit); loadReports(); });
    $("#next", box).addEventListener("click", () => { state.reports.offset = offset + limit; loadReports(); });
  }

  // ------------------------------------------------------------------ rejected modal
  async function showRejected(seq, kind) {
    const rows = await api(`/api/files/${seq}/rejected?kind=${kind}`);
    $("#modal-title").textContent = `${kind === "invalid" ? "Invalid" : "Duplicate"} reports in file #${seq} (${rows.length})`;
    $("#modal-body").innerHTML = rows.length ? rows.map((r) => `<div class="rej">
      <div class="rej-head"><span class="mono"><b>${esc(r.report_id || "(no ID)")}</b></span>
      <span class="rej-reason">${esc(r.reasons)}</span></div>
      ${r.text ? `<pre>${esc(r.text.slice(0, 1200))}</pre>` : ""}</div>`).join("") : "<p>None.</p>";
    $("#modal").hidden = false;
  }

  // ------------------------------------------------------------------ toasts
  function toast(message, kind = "", action) {
    const node = el("div", { class: `toast ${kind}` }, `<span style="flex:1">${esc(message)}</span>`);
    if (action) {
      const btn = el("button", { class: "btn small" }, esc(action.label));
      btn.addEventListener("click", () => { node.remove(); action.run(); });
      node.append(btn);
    }
    $("#toasts").append(node);
    setTimeout(() => node.remove(), action ? 9000 : 4500);
  }

  // ------------------------------------------------------------------ theme
  function applyTheme(theme) {
    if (theme) document.documentElement.dataset.theme = theme;
    else delete document.documentElement.dataset.theme;
  }
  function initTheme() {
    let saved = null;
    try { saved = localStorage.getItem("traceflow-theme"); } catch { /* private mode */ }
    applyTheme(saved);
    $("#theme-toggle").addEventListener("click", () => {
      const current = document.documentElement.dataset.theme ||
        (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      const next = current === "dark" ? "light" : "dark";
      applyTheme(next);
      try { localStorage.setItem("traceflow-theme", next); } catch { /* ignore */ }
    });
  }

  // ------------------------------------------------------------------ wiring
  function init() {
    initTheme();
    const input = $("#file-input");
    const dz = $("#dropzone");
    dz.addEventListener("click", () => input.click());
    dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
    input.addEventListener("change", () => { ingestFile(input.files[0]); input.value = ""; });
    ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
    ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
    dz.addEventListener("drop", (e) => ingestFile(e.dataTransfer.files[0]));
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => e.preventDefault());

    $("#reset-btn").addEventListener("click", async () => {
      if (!confirm("Clear all processed files, issues and reports and start from scratch?")) return;
      closeIssue();
      state.app = await api("/api/reset", { method: "POST" });
      state.issues = [];
      render();
      toast("State cleared — process files again from the first week.");
    });
    $("#search").addEventListener("input", (e) => { state.query = e.target.value; renderIssues(); });
    $("#sort").addEventListener("change", (e) => { state.sort = e.target.value; renderIssues(); });
    $("#issues-body").addEventListener("click", (e) => { const row = e.target.closest("tr[data-id]"); if (row) openIssue(row.dataset.id); });
    document.querySelectorAll("[data-close]").forEach((n) => n.addEventListener("click", () => closeIssue()));
    document.querySelectorAll("[data-close-modal]").forEach((n) => n.addEventListener("click", () => { $("#modal").hidden = true; }));
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (!$("#modal").hidden) $("#modal").hidden = true;
      else if (state.open) closeIssue();
    });
    window.addEventListener("popstate", route);
    refresh().then(route).catch((err) => toast(`Cannot reach the TraceFlow server: ${err.message}`, "error"));
  }

  function route() {
    const match = location.hash.match(/^#\/issue\/(.+)$/);
    if (match) openIssue(decodeURIComponent(match[1]), false);
    else if (state.open) closeIssue(false);
  }

  init();
})();
