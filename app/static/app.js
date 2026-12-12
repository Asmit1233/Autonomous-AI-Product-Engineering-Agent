// Minimal UI: no build step. Everything the agent does is shown from the API's issue detail.
const state = { user: localStorage.getItem("user") || "asha", issueId: null, users: [] };
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");

async function api(method, path, body) {
  const r = await fetch(path, { method, headers: { "Content-Type": "application/json", "X-User": state.user },
    body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { alert(data.detail || `Error ${r.status}`); throw new Error(data.detail); }
  return data;
}

function userName(id) { const u = state.users.find((x) => x.id === id); return u ? u.name : id; }

async function init() {
  state.users = await api("GET", "/api/users");
  $("#user-select").innerHTML = state.users.map((u) => `<option value="${u.id}">${esc(u.name)}</option>`).join("");
  $("#user-select").value = state.user;
  $("#user-select").onchange = (e) => { state.user = e.target.value; localStorage.setItem("user", state.user); refresh(); };
  const cfg = await api("GET", "/api/config");
  $("#llm-badge").textContent = cfg.provider === "none" ? "LLM: none (rule fallback)" : `LLM: ${cfg.provider} ${cfg.model_small}`;
  document.querySelectorAll("header nav button").forEach((b) => b.onclick = () => showTab(b.dataset.tab));
  document.querySelectorAll("[data-fill]").forEach((b) => b.onclick = () => {
    $("#new-text").value = b.dataset.fill; state.user = b.dataset.user; $("#user-select").value = state.user; });
  $("#create-btn").onclick = async () => {
    const text = $("#new-text").value.trim(); if (!text) return;
    setBusy(true); try { const i = await api("POST", "/api/issues", { text }); $("#new-text").value = ""; state.issueId = i.id; } finally { setBusy(false); }
    refresh();
  };
  $("#reply-btn").onclick = () => send("messages");
  $("#input-btn").onclick = () => send("inputs");
  $("#followups-btn").onclick = async () => { const r = await api("POST", "/api/followups/run"); $("#followups-out").textContent = r.actions.join("\n") || "Nothing to follow up."; refresh(); };
  $("#reset-btn").onclick = async () => { if (confirm("Delete all requests and reset the sandbox?")) { await api("POST", "/api/admin/reset"); state.issueId = null; refresh(); } };
  refresh();
}

function setBusy(b) { document.body.style.cursor = b ? "progress" : ""; document.querySelectorAll("button.primary").forEach((x) => x.disabled = b); }

async function send(kind) {
  const text = $("#reply-text").value.trim(); if (!text || !state.issueId) return;
  setBusy(true); try { await api("POST", `/api/issues/${state.issueId}/${kind}`, { text }); $("#reply-text").value = ""; } finally { setBusy(false); }
  refresh();
}

function showTab(name) {
  document.querySelectorAll("header nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.hidden = t.id !== `tab-${name}`);
  refresh();
}

async function refresh() {
  const issues = await api("GET", "/api/issues");
  $("#issue-list").innerHTML = issues.map((i) => `<li data-id="${i.id}" class="${i.id === state.issueId ? "active" : ""}">
    #${i.id} ${esc(i.title)}<br><span class="status">${esc(i.status)}</span> <span class="label">${esc(i.classification || "")}</span></li>`).join("");
  document.querySelectorAll("#issue-list li").forEach((li) => li.onclick = () => { state.issueId = +li.dataset.id; refresh(); });
  if (state.issueId) await renderIssue(state.issueId);
  if (!$("#tab-knowledge").hidden) renderKnowledge();
  if (!$("#tab-observability").hidden) renderObservability();
  if (!$("#tab-admin").hidden) renderAdmin();
}

function diffHtml(d) {
  return esc(d).split("\n").map((l) => l.startsWith("+") ? `<span class="diff-add">${l}</span>` : l.startsWith("-") ? `<span class="diff-del">${l}</span>` : l).join("\n");
}

async function renderIssue(id) {
  const d = await api("GET", `/api/issues/${id}`);
  const i = d.issue;
  $("#composer").hidden = false;
  $("#issue-header").innerHTML = `<h3>#${i.id} ${esc(i.title)}</h3>
    <span class="status">${esc(i.status)}</span> <span class="label">${esc(i.classification || "")}</span>
    <span class="muted">requested by ${esc(userName(i.requester_id))}</span>`;
  $("#messages").innerHTML = d.messages.map((m) => `<div class="msg ${m.author === "agent" ? "agent k-" + m.kind : "user"}">
    <span class="who">${m.author === "agent" ? "Agent" : esc(userName(m.author))} · ${esc(m.created_at.slice(11, 16))}</span>${md(m.content)}</div>`).join("");
  $("#messages").scrollTop = 1e9;

  const parts = [];
  const pending = d.approvals.filter((a) => a.status === "pending");
  if (pending.length) parts.push(`<div class="card"><h4>Waiting for approval</h4>${pending.map((a) => `
    <div>${esc(a.summary)} <span class="muted">(needs ${esc(a.requested_role)})</span>
    ${a.kind === "conflict" ? "" : `<div class="row"><button class="small primary" data-approve="${a.id}">Approve</button>
    <button class="small" data-reject="${a.id}">Reject</button></div>`}</div>`).join("<hr>")}</div>`);

  parts.push(`<div class="card"><h4>Classification: ${esc(i.classification)} (${Math.round((i.confidence || 0) * 100)}%)</h4>
    <div>${esc(i.classification_reason)}</div>
    <details><summary>History (${i.classification_history.length})</summary><table>${i.classification_history.map((h) =>
      `<tr><td>${esc(h.at.slice(11, 19))}</td><td><b>${esc(h.label)}</b> by ${esc(h.by)}</td><td>${esc(h.reason)}</td></tr>`).join("")}</table></details>
    <div class="row"><select id="override-label">${["bug", "feature", "enhancement", "configuration", "duplicate"].map((l) => `<option>${l}</option>`).join("")}</select>
    <input id="override-comment" placeholder="why (engineer / product owner)"><button class="small" id="override-btn">Correct</button></div></div>`);

  parts.push(`<div class="card"><h4>What the agent knows</h4><table>${Object.entries(i.facts).map(([k, v]) =>
    `<tr><td>${esc(k)}</td><td>${esc(v.value)}<div class="src">${esc(v.source)}${v.by ? " · " + esc(v.by) : ""}</div></td></tr>`).join("")}</table>
    <div class="src">Asked about: ${esc(i.asked.join(", ") || "nothing yet")} · rounds: ${i.question_rounds}</div></div>`);

  d.investigations.forEach((inv) => parts.push(`<div class="card"><h4>Investigation: ${esc(inv.outcome)}</h4>
    <table>${inv.evidence.map((e) => `<tr><td>${e.id}</td><td>${esc(e.source)}</td><td>${esc(e.summary)}</td></tr>`).join("")}</table>
    <h4>Hypotheses</h4>${inv.hypotheses.map((h) => `<div><b>${h.id}</b> [${esc(h.status)}, ${Math.round(h.confidence * 100)}%] ${esc(h.statement)} <span class="src">evidence: ${h.evidence.join(", ")}</span></div>`).join("")}</div>`));

  d.fix_attempts.forEach((a) => parts.push(`<div class="card"><h4>Fix attempt ${a.attempt_no}: <span class="${a.passed ? "ok" : "bad"}">${a.passed ? "tests pass" : "tests fail"}</span></h4>
    <div class="src">${esc(a.file)}</div>${a.analysis && a.analysis.text ? `<div><b>What I learned:</b> ${esc(a.analysis.text)}</div>` : ""}
    <details><summary>Diff</summary><pre>${diffHtml(a.diff)}</pre></details>
    <details><summary>Test output</summary><pre>${esc(a.test_output)}</pre></details></div>`));

  d.pull_requests.forEach((p) => parts.push(`<div class="card"><h4>PR #${p.id} (${esc(p.status)})</h4><div>${esc(p.title)}</div>
    <div class="src">branch ${esc(p.branch)}${p.reviewer ? " · reviewed by " + esc(userName(p.reviewer)) : ""}</div>
    <details><summary>Diff</summary><pre>${diffHtml(p.diff)}</pre></details></div>`));

  if (d.prds.length) parts.push(renderPrd(d));

  if (d.tickets.length) parts.push(`<div class="card"><h4>Tickets</h4><table>${d.tickets.map((t) => `<tr><td>#${t.id}</td>
    <td>${esc(t.title)}${t.blocked_by ? `<div class="bad src">blocked: ${esc(t.blocked_by)}</div>` : ""}
    ${t.detail && t.detail.length > 120 ? `<details><summary>details</summary><pre>${esc(t.detail)}</pre></details>` : ""}</td>
    <td><select data-ticket="${t.id}">${["todo", "in_progress", "blocked", "done"].map((s) => `<option ${s === t.status ? "selected" : ""}>${s}</option>`).join("")}</select></td></tr>`).join("")}</table></div>`);

  if (d.followups.length) parts.push(`<div class="card"><h4>Follow-ups</h4><table>${d.followups.map((f) =>
    `<tr><td>${esc(f.to_role)}</td><td>${esc(f.message)}</td><td>${esc(f.status)}</td></tr>`).join("")}</table></div>`);

  parts.push(`<div class="card"><details><summary>Audit trail (${d.audit.length})</summary><table>${d.audit.map((a) =>
    `<tr><td>${esc(a.created_at.slice(11, 19))}</td><td>${esc(a.actor)}</td><td>${esc(a.action)}</td><td class="src">${esc(JSON.stringify(a.detail)).slice(0, 220)}</td></tr>`).join("")}</table></details>
    <details><summary>Tool calls (${d.tool_calls.length}) and LLM calls (${d.llm_calls.length})</summary><table>${d.tool_calls.map((t) =>
      `<tr><td>${esc(t.tool)}</td><td class="${t.ok ? "ok" : "bad"}">${t.ok ? "ok" : "failed"}</td><td>${t.duration_ms} ms</td><td class="src">${esc(t.result_summary).slice(0, 160)}</td></tr>`).join("")}
      ${d.llm_calls.map((c) => `<tr><td>llm:${esc(c.step)}</td><td>${c.fallback_used ? "fallback" : esc(c.model)}</td><td>${c.latency_ms} ms</td><td class="src">$${(c.cost_usd || 0).toFixed(5)} ${esc(c.error || "")}</td></tr>`).join("")}</table></details></div>`);

  $("#details").innerHTML = parts.join("");
  document.querySelectorAll("[data-approve]").forEach((b) => b.onclick = () => decide(b.dataset.approve, true));
  document.querySelectorAll("[data-reject]").forEach((b) => b.onclick = () => decide(b.dataset.reject, false));
  document.querySelectorAll("[data-ticket]").forEach((s) => s.onchange = async () => { await api("POST", `/api/tickets/${s.dataset.ticket}`, { status: s.value }); refresh(); });
  document.querySelectorAll("[data-keep]").forEach((b) => b.onclick = async () => {
    const rationale = prompt("Why keep this requirement? (recorded in the PRD decision log)"); if (!rationale) return;
    await api("POST", `/api/conflicts/${b.dataset.conflict}/resolve`, { keep_requirement_id: +b.dataset.keep, rationale }); refresh(); });
  const ob = $("#override-btn");
  if (ob) ob.onclick = async () => { await api("POST", `/api/issues/${id}/classification`, { label: $("#override-label").value, comment: $("#override-comment").value }); refresh(); };
}

async function decide(approvalId, approve) {
  const comment = prompt(approve ? "Comment (optional)" : "Why reject?") ?? "";
  setBusy(true); try { await api("POST", `/api/approvals/${approvalId}/decision`, { approve, comment }); } finally { setBusy(false); }
  refresh();
}

function renderPrd(d) {
  const sel = state.prdVersion && d.prds.find((p) => p.version === state.prdVersion) || d.prds[d.prds.length - 1];
  const c = sel.content;
  const section = (key, title) => (c[key] || []).length ? `<h5>${title}</h5><ul>${c[key].map((x) =>
    `<li>${x.id ? `<b>${esc(x.id)}</b> ` : ""}${esc(x.text)} <span class="src">[${esc(x.source || x.status || "")}${x.fit ? ", " + esc(x.fit) : ""}]</span>
    ${x.history ? `<div class="src">previously: ${x.history.map((h) => esc(h.text)).join(" | ")}</div>` : ""}</li>`).join("")}</ul>` : "";
  const openConflicts = d.conflicts.filter((x) => x.status === "open");
  const reqs = Object.fromEntries(d.requirements.map((r) => [r.id, r]));
  return `<div class="card"><h4>PRD v${sel.version} (${esc(sel.status)})
    <select id="prd-version">${d.prds.map((p) => `<option value="${p.version}" ${p.version === sel.version ? "selected" : ""}>v${p.version}: ${esc(p.change_note)}</option>`).join("")}</select></h4>
    ${openConflicts.map((cf) => `<div class="card"><b class="bad">Open conflict #${cf.id} on ${esc(cf.topic)}</b>${cf.requirement_ids.map((rid) => `
      <div>#${rid} ${esc(userName(reqs[rid].stakeholder_id))} (${esc(reqs[rid].status)}): ${esc(reqs[rid].statement)}
      <button class="small" data-conflict="${cf.id}" data-keep="${rid}">Keep this</button></div>`).join("")}
      <div class="src">Only the product owner can decide. Nothing agreed is overwritten until then.</div></div>`).join("")}
    ${section("problem", "Problem")}${section("users", "Users")}${section("goals_metrics", "Goals and metrics")}
    ${section("current_capabilities", "What exists today")}${section("alternatives", "Alternatives considered")}
    ${section("recommended_scope", "Recommended scope")}${section("requirements", "Requirements")}
    ${section("acceptance_criteria", "Acceptance criteria")}${section("edge_cases", "Edge cases")}
    ${section("dependencies", "Dependencies")}${section("risks", "Risks")}${section("assumptions", "Assumptions (need validation)")}
    ${section("open_questions", "Open questions")}
    ${(c.decisions || []).length ? `<h5>Decision log</h5><ul>${c.decisions.map((x) => `<li>#${x.id} ${esc(x.decided_by)} kept "${esc(x.kept)}". Reason: ${esc(x.rationale)}. Rejected: ${esc(x.rejected.join(" | "))}</li>`).join("")}</ul>` : ""}
  </div>`;
}

document.addEventListener("change", (e) => { if (e.target.id === "prd-version") { state.prdVersion = +e.target.value; refresh(); } });

async function renderKnowledge() {
  const k = await api("GET", "/api/knowledge");
  $("#knowledge").innerHTML = `<div class="card"><h3>Knowledge base (${k.length})</h3><p class="muted">Business rules, product docs, past resolved bugs, PRDs, and human corrections. Retrieved by TF-IDF similarity.</p>
    <table>${k.map((x) => `<tr><td>${esc(x.kind)}</td><td><b>${esc(x.title)}</b><div>${esc(x.body)}</div></td><td class="src">${esc(x.source)}</td></tr>`).join("")}</table></div>`;
}

async function renderObservability() {
  const m = await api("GET", "/api/metrics");
  const row = (k, v) => `<tr><td>${k}</td><td><b>${v}</b></td></tr>`;
  $("#observability").innerHTML = `<div class="card"><h3>Agent quality and cost</h3><table>
    ${row("LLM calls", m.llm.n)}${row("used rule fallback", m.llm.fallbacks)}${row("cache hits", m.llm.cached)}${row("LLM errors", m.llm.errors)}
    ${row("avg LLM latency", Math.round(m.llm.avg_latency_ms) + " ms")}${row("tokens in / out", m.llm.input_tokens + " / " + m.llm.output_tokens)}
    ${row("estimated LLM cost", "$" + m.llm.cost_usd.toFixed(4))}${row("tool calls (errors)", m.tools.n + " (" + m.tools.errors + ")")}
    ${row("avg tool latency", Math.round(m.tools.avg_ms) + " ms")}${row("fix attempts (passed)", m.fix_attempts.n + " (" + m.fix_attempts.passed + ")")}
    ${row("retries", m.retries)}${row("escalations", m.escalations)}${row("reclassifications by agent", m.reclassifications)}
    ${row("human corrections", m.human_corrections)}${row("permission denials", m.permission_denials)}</table>
    <h4>Requests by status</h4><table>${m.issues_by_status.map((s) => row(esc(s.status), s.n)).join("")}</table></div>`;
}

async function renderAdmin() {
  const cfg = await api("GET", "/api/config");
  $("#faults").innerHTML = Object.entries(cfg.faults).map(([f, on]) => `<label><input type="checkbox" data-fault="${f}" ${on ? "checked" : ""}> ${f}</label><br>`).join("");
  document.querySelectorAll("[data-fault]").forEach((c) => c.onchange = async () => { await api("POST", "/api/admin/faults", { name: c.dataset.fault, enabled: c.checked }); });
  $("#perms").innerHTML = `<table>${Object.entries(cfg.permissions).map(([r, p]) => `<tr><td><b>${r}</b></td><td>${p.join(", ")}</td></tr>`).join("")}
    <tr><td><b>AI agent</b></td><td>${cfg.agent_permissions.join(", ")}</td></tr></table>`;
}

init();
