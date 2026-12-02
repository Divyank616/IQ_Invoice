/* The reviewer workbench: the document on the left, the argument on the right. */

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "—"
  : Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));

const FIELD_ORDER = [
  ["invoice_number", "Invoice no."], ["invoice_date", "Invoice date"],
  ["vendor_name", "Vendor"], ["vendor_tax_id", "GSTIN"],
  ["po_reference", "PO reference"], ["currency", "Currency"],
  ["subtotal", "Taxable value"], ["tax", "Tax"], ["total", "Total"],
  ["bank_account_last4", "Remit a/c"], ["bank_ifsc", "Remit IFSC"],
];

let DOC = null;
let TAB = "fields";
let OVMODE = "all";
let QUEUE = [];

function toast(m) {
  const t = $("#toast");
  t.textContent = m;
  t.classList.add("on");
  setTimeout(() => t.classList.remove("on"), 3000);
}

/* ------------------------------------------------------------------ */
/* document pane                                                       */
/* ------------------------------------------------------------------ */
function renderPages() {
  const host = $("#pages");
  host.innerHTML = "";
  if (!DOC.pages || !DOC.pages.length) {
    host.innerHTML = `<div class="empty">No page images were produced for this document.</div>`;
    return;
  }
  DOC.pages.forEach((n) => {
    const wrap = document.createElement("div");
    wrap.className = "pagewrap";
    wrap.dataset.page = n;
    wrap.innerHTML = `<img src="/api/documents/${DOC.id}/page/${n}" alt="page ${n}">`;
    host.appendChild(wrap);
  });
  renderOverlays();
}

function box(el, bb) {
  el.style.left = (bb.x0 * 100) + "%";
  el.style.top = (bb.y0 * 100) + "%";
  el.style.width = ((bb.x1 - bb.x0) * 100) + "%";
  el.style.height = ((bb.y1 - bb.y0) * 100) + "%";
}

function renderOverlays() {
  document.querySelectorAll(".ov, .ovtip").forEach((n) => n.remove());
  if (OVMODE === "off") return;

  const recByLine = {};
  (DOC.reconciliation || []).forEach((r) => {
    if (r.invoice_line_no) recByLine[r.invoice_line_no] = r;
  });

  const add = (bb, cls, label, key) => {
    if (!bb) return;
    const wrap = document.querySelector(`.pagewrap[data-page="${bb.page}"]`);
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "ov " + cls;
    el.dataset.key = key || "";
    box(el, bb);
    el.title = label;
    el.addEventListener("mouseenter", () => {
      const tip = document.createElement("div");
      tip.className = "ovtip";
      tip.textContent = label;
      tip.style.left = (bb.x0 * 100 + (bb.x1 - bb.x0) * 50) + "%";
      tip.style.top = (bb.y0 * 100) + "%";
      wrap.appendChild(tip);
    });
    el.addEventListener("mouseleave", () =>
      wrap.querySelectorAll(".ovtip").forEach((t) => t.remove()));
    el.addEventListener("click", () => {
      if (!key) return;
      TAB = key.startsWith("line:") ? "recon" : "fields";
      renderTabs();
      renderTab();
      const row = document.querySelector(`[data-fieldrow="${key}"]`);
      if (row) { row.classList.add("on"); row.scrollIntoView({ block: "center" }); }
    });
    wrap.appendChild(el);
  };

  FIELD_ORDER.forEach(([key, label]) => {
    const f = (DOC.fields || {})[key];
    if (!f || !f.bbox) return;
    const low = (f.confidence || 0) < (DOC.policy.extraction_confidence_floor || 0.75);
    if (OVMODE === "low" && !low) return;
    add(f.bbox, low ? "low" : "", `${label}: ${f.value ?? "not found"} (${((f.confidence || 0) * 100).toFixed(0)}%)`, key);
  });

  if (OVMODE === "all") {
    (DOC.lines || []).forEach((li) => {
      const rec = recByLine[li.line_no];
      const bad = rec && ["variance_over_tolerance", "quantity_over_receipt",
                          "unmatched_on_invoice"].includes(rec.verdict);
      add(li.bbox, "line" + (bad ? " bad" : ""),
          `Line ${li.line_no}: ${li.description} — ${rec ? rec.verdict.replace(/_/g, " ") : "unreconciled"}`,
          "line:" + li.line_no);
    });
  }
}

function flash(key) {
  document.querySelectorAll(".ov").forEach((o) => o.classList.remove("on", "pulse"));
  const el = document.querySelector(`.ov[data-key="${CSS.escape(key)}"]`);
  if (el) {
    el.classList.add("on", "pulse");
    el.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

/* ------------------------------------------------------------------ */
/* inspector                                                           */
/* ------------------------------------------------------------------ */
function renderTabs() {
  document.querySelectorAll(".tabs button").forEach((b) =>
    b.classList.toggle("on", b.dataset.tab === TAB));
}

function headline() {
  const band = DOC.band || "";
  return `<div class="headline ${esc(band)}">
    <h3>${esc(DOC.headline || "—")}</h3>
    <div style="font-size:12px;color:var(--muted)">
      risk score <b>${DOC.risk_score ?? "—"}</b> ·
      band <b>${esc(band)}</b> ·
      queue <b>${esc((DOC.queue || "").replace(/_/g, " "))}</b>
    </div>
    <ul>${(DOC.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
  </div>`;
}

function tabFields() {
  const floor = DOC.policy.extraction_confidence_floor || 0.75;
  const rows = FIELD_ORDER.map(([key, label]) => {
    const f = (DOC.fields || {})[key] || {};
    const c = Number(f.confidence || 0);
    const none = f.value === null || f.value === undefined || f.value === "";
    const cls = c === 0 ? "zero" : c < floor ? "low" : "";
    return `<div class="frow" data-fieldrow="${esc(key)}" data-key="${esc(key)}">
      <div class="fl">${esc(label)}</div>
      <div>
        <div class="fv ${none ? "none" : ""}" data-val>${none ? "not found" : esc(f.value)}</div>
        <div class="cbar"><i class="${cls}" style="width:${Math.round(c * 100)}%"></i></div>
        ${f.corrected_by ? `<div class="corrected">corrected by ${esc(f.corrected_by)}</div>` : ""}
      </div>
    </div>`;
  }).join("");

  return headline() + `<h2 class="sec">Extracted fields</h2>
    <div style="font-size:11.5px;color:var(--muted);margin-bottom:8px">
      Click a field to find it on the page. Double-click to correct it — the
      score re-runs immediately.</div>${rows}`;
}

function tabRecon() {
  const recs = (DOC.reconciliation || []).filter((r) => r.invoice_line_no);
  const unbilled = (DOC.reconciliation || []).filter((r) => r.verdict === "unbilled_on_po");
  const lines = {};
  (DOC.lines || []).forEach((l) => (lines[l.line_no] = l));

  const body = recs.map((r) => {
    const li = lines[r.invoice_line_no] || {};
    const checked = (DOC.recommended_lines || []).includes(r.invoice_line_no);
    return `<tr data-fieldrow="line:${r.invoice_line_no}" data-key="line:${r.invoice_line_no}">
      <td><input type="checkbox" class="lsel" value="${r.invoice_line_no}" ${checked ? "checked" : ""}></td>
      <td>${esc(li.description || "")}
        <div style="color:var(--faint);font-size:11px">${li.qty ?? "—"} ${esc(li.uom || "")}
          × ${money(li.unit_price)} = ${money(li.extended)}</div></td>
      <td>${r.po_line_no ? esc(r.po_description || "") : '<span style="color:var(--stop)">no PO line</span>'}
        ${r.po_line_no ? `<div style="color:var(--faint);font-size:11px">
          ordered ${r.qty_ordered ?? "—"} · received ${r.qty_received ?? "—"}
          · agreed ${money(r.price_po)}</div>` : ""}</td>
      <td class="num">${r.price_variance_pct === null || r.price_variance_pct === undefined
        ? "—" : (r.price_variance_pct > 0 ? "+" : "") + r.price_variance_pct + "%"}</td>
      <td><span class="vchip ${esc(r.verdict)}">${esc(r.verdict.replace(/_/g, " "))}</span>
        <div style="color:var(--muted);font-size:11px;margin-top:3px">${esc(r.note || "")}</div></td>
    </tr>`;
  }).join("");

  const posture = `<div style="background:var(--soft);border-radius:7px;padding:9px 11px;
      font-size:12px;margin-bottom:12px">
      <b>Tax posture: ${esc(DOC.tax_posture || "unknown")}</b> — both sides are compared
      tax-exclusive. ${DOC.tax_posture === "embedded"
        ? "Line prices on this invoice already include tax, so they were restated before any comparison."
        : "Tax is stated separately, so line values are already tax-exclusive."}
    </div>`;

  const cands = (DOC.candidates || []).length
    ? `<h2 class="sec" style="margin-top:16px">Purchase order candidates</h2>
       <table class="t"><thead><tr><th>PO</th><th class="num">Score</th>
       <th class="num">Balance</th><th></th></tr></thead><tbody>
       ${DOC.candidates.map((c) => `<tr class="${c.chosen ? "" : "dim"}">
         <td style="font-family:var(--mono)">${esc(c.po_number)}</td>
         <td class="num">${c.score}</td><td class="num">${money(c.balance)}</td>
         <td>${c.chosen ? '<span class="vchip ok">chosen</span>'
           : `<button class="btn" data-po="${esc(c.po_number)}">Use this</button>`}</td>
       </tr>`).join("")}</tbody></table>
       <div style="font-size:11.5px;color:var(--muted);margin-top:6px">
         The rejected candidate stays on screen with its score. A reviewer needs to
         see what was turned down to trust what was chosen.</div>`
    : "";

  const postings = (DOC.postings || []).length
    ? `<h2 class="sec" style="margin-top:16px">Postings</h2>
       ${DOC.postings.map((p) => `<div style="font-size:12.5px;margin-bottom:6px">
         <span class="vchip ${p.kind === "approved" ? "ok" : "quantity_over_receipt"}">${esc(p.kind)}</span>
         <b style="font-family:var(--mono);margin-left:6px">₹${money(p.amount)}</b>
         <span style="color:var(--muted)"> — ${(p.lines || []).map((l) => "line " + l.line_no).join(", ")}</span>
       </div>`).join("")}`
    : "";

  return headline() + posture +
    (body ? `<table class="t"><thead><tr><th style="width:26px"></th><th>Invoice line</th>
      <th>PO line</th><th class="num">Price var.</th><th>Verdict</th></tr></thead>
      <tbody>${body}</tbody></table>` : `<div class="empty">No lines were reconciled.</div>`) +
    (unbilled.length ? `<div style="font-size:11.5px;color:var(--muted);margin-top:8px">
      ${unbilled.map((u) => esc(u.note)).join("<br>")}</div>` : "") +
    cands + postings;
}

function tabRisk() {
  const sig = DOC.signals || [];
  const total = Math.max(1, DOC.risk_score || 0);
  const palette = ["#0f766e", "#b45309", "#b42318", "#1e40af", "#7c3aed", "#0369a1"];
  const stack = sig.length
    ? `<div class="stack">${sig.map((s, i) =>
        `<i style="width:${(s.weight / total) * 100}%;background:${palette[i % palette.length]}">
           <span>${esc(s.code)}</span></i>`).join("")}</div>
       <div class="scaleline"><span>0</span><span>${DOC.risk_score}</span></div>`
    : `<div style="font-size:12.5px;color:var(--ok);margin-bottom:12px">
         No signals fired. Score 0.</div>`;

  const bands = DOC.policy.bands || {};
  return headline() + `<h2 class="sec">Score decomposition</h2>${stack}
    <div style="font-size:11.5px;color:var(--muted);margin:8px 0 14px">
      Bands: clear below ${bands.clear}, light below ${bands.light},
      review below ${bands.review}, stop at ${bands.review} and above.
      The score never appears without this breakdown.
    </div>
    ${sig.map((s) => `<div class="signal">
      <div class="h"><code>${esc(s.code)}</code><b>${esc(s.title)}</b>
        <span class="w">+${s.weight}</span></div>
      <p>${esc(s.explanation)}</p>
      ${s.observed ? `<p style="font-family:var(--mono);font-size:11px">observed: ${esc(s.observed)}</p>` : ""}
    </div>`).join("")}
    ${DOC.message ? `<h2 class="sec" style="margin-top:18px">Drafted message</h2>
      <div class="msgbox ${DOC.message.audience === "internal" ? "internal" : ""}">
        <div class="mh">${DOC.message.audience === "internal"
          ? "Internal — deliberately not sent to the vendor" : "To the vendor"} · preview only</div>
        <div style="font-size:12px"><b>To:</b> ${esc(DOC.message.to)}<br>
          <b>Subject:</b> ${esc(DOC.message.subject)}</div>
        <pre>${esc(DOC.message.body)}</pre>
      </div>` : ""}`;
}

function tabActivity() {
  const items = (DOC.actions || []).map((a) => {
    const p = a.payload || {};
    const detail = p.summary || p.headline || p.reason || p.field ||
      (p.score !== undefined ? `score ${p.score} → ${p.queue}` : "");
    return `<div class="tl">
      <div class="w">${esc(a.action.replace(/_/g, " "))}
        <span style="font-weight:400;color:var(--faint)">· ${esc(a.actor)}</span></div>
      ${detail ? `<div class="d">${esc(detail)}</div>` : ""}
      <div class="t">${esc(a.created_at)}${p.ms !== undefined ? ` · ${p.ms} ms` : ""}</div>
    </div>`;
  }).join("");
  return headline() + `<h2 class="sec">Audit trail</h2>
    <div style="font-size:11.5px;color:var(--muted);margin-bottom:10px">
      Append-only. The application role has no update or delete grant on this table.
    </div><div class="timeline">${items}</div>`;
}

function renderTab() {
  const body = $("#tabbody");
  body.innerHTML = { fields: tabFields, recon: tabRecon, risk: tabRisk,
                     activity: tabActivity }[TAB]();

  body.querySelectorAll("[data-key]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.classList.contains("lsel") || e.target.tagName === "BUTTON") return;
      body.querySelectorAll(".frow").forEach((r) => r.classList.remove("on"));
      el.classList.add("on");
      flash(el.dataset.key);
    });
  });
  body.querySelectorAll(".frow").forEach((row) =>
    row.addEventListener("dblclick", () => editField(row)));
  body.querySelectorAll("[data-po]").forEach((b) =>
    b.addEventListener("click", () => choosePo(b.dataset.po)));
  body.querySelectorAll(".lsel").forEach((cb) =>
    cb.addEventListener("change", renderActions));
  renderActions();
}

function editField(row) {
  const key = row.dataset.key;
  const valEl = row.querySelector("[data-val]");
  if (!valEl || row.querySelector("input")) return;
  const current = (DOC.fields[key] || {}).value || "";
  valEl.innerHTML = `<input value="${esc(current)}">`;
  const input = valEl.querySelector("input");
  input.focus();
  input.select();
  const commit = async () => {
    const v = input.value.trim();
    if (v === String(current)) { renderTab(); return; }
    toast("Re-scoring…");
    const res = await fetch(`/api/documents/${DOC.id}/fields`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ field: key, value: v }),
    });
    if (!res.ok) { toast("Could not apply that correction."); renderTab(); return; }
    const out = await res.json();
    toast(`Corrected. Score is now ${out.score} — ${out.queue.replace(/_/g, " ")}.`);
    await load(DOC.id);
  };
  input.addEventListener("blur", commit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") input.blur();
    if (e.key === "Escape") renderTab();
  });
}

async function choosePo(po) {
  const res = await fetch(`/api/documents/${DOC.id}/po`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ po_number: po, learn: true }),
  });
  const out = await res.json();
  toast(`${po} confirmed. Score ${out.score} — ${out.queue.replace(/_/g, " ")}. ` +
        `The association is remembered for this vendor.`);
  await load(DOC.id);
}

/* ------------------------------------------------------------------ */
/* actions                                                             */
/* ------------------------------------------------------------------ */
function selectedLines() {
  const boxes = document.querySelectorAll(".lsel");
  if (!boxes.length) return null;
  return [...boxes].filter((b) => b.checked).map((b) => Number(b.value));
}

function renderActions() {
  const bar = $("#actionbar");
  if (!DOC) { bar.innerHTML = ""; return; }
  const sel = selectedLines();
  const totalLines = (DOC.lines || []).length;
  const partial = sel && sel.length && sel.length < totalLines;
  const blocked = DOC.queue === "blocked";
  const posted = (DOC.postings || []).length > 0;

  const primary = blocked
    ? `<button class="btn" disabled>Blocked — cannot post</button>`
    : posted
      ? `<button class="btn" disabled>Already posted</button>`
      : partial
        ? `<button class="btn primary" id="act-post">Approve ${sel.length} of ${totalLines} lines</button>`
        : `<button class="btn primary" id="act-post">Approve and post</button>`;

  bar.innerHTML = `
    <span class="risk ${esc(DOC.band || "")}">${DOC.risk_score ?? "—"}</span>
    ${primary}
    <button class="btn" id="act-block" ${blocked ? "disabled" : ""}>Block</button>
    <button class="btn" id="act-next">Next in queue →</button>`;

  const post = $("#act-post");
  if (post) post.addEventListener("click", async () => {
    const lines = selectedLines();
    const res = await fetch(`/api/documents/${DOC.id}/approve`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lines }),
    });
    if (!res.ok) { toast((await res.json()).error || "Could not post."); return; }
    const out = await res.json();
    toast(out.disputed.length
      ? `Posted ₹${money(out.amount_approved)}. ₹${money(out.amount_disputed)} held with a vendor query drafted.`
      : `Posted ₹${money(out.amount_approved)}.`);
    await load(DOC.id);
  });

  $("#act-block").addEventListener("click", async () => {
    const reason = prompt("Reason for blocking (recorded in the audit trail):");
    if (!reason) return;
    await fetch(`/api/documents/${DOC.id}/block`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason }),
    });
    toast("Blocked.");
    await load(DOC.id);
  });

  $("#act-next").addEventListener("click", () => {
    const idx = QUEUE.findIndex((d) => d.id === DOC.id);
    const next = QUEUE[(idx + 1) % QUEUE.length];
    if (next) load(next.id);
  });
}

/* ------------------------------------------------------------------ */
/* shell                                                               */
/* ------------------------------------------------------------------ */
async function loadRail() {
  QUEUE = await (await fetch("/api/documents")).json();
  $("#rail").innerHTML = QUEUE.length
    ? QUEUE.map((d) => `<div class="railitem ${DOC && d.id === DOC.id ? "on" : ""}"
         data-id="${esc(d.id)}">
         <div class="t">${esc(d.vendor_name || "Unknown vendor")}</div>
         <div class="s">${esc(d.invoice_number || "no number")} ·
           ₹${money(d.total)} ·
           <span class="risk ${esc(d.band || "")}">${d.risk_score ?? "—"}</span></div>
         <div class="s" style="color:var(--faint)">${esc((d.queue || "").replace(/_/g, " "))}</div>
       </div>`).join("")
    : `<div class="empty">Nothing in the queue. Run a sample from the board.</div>`;
  document.querySelectorAll(".railitem").forEach((el) =>
    el.addEventListener("click", () => load(el.dataset.id)));
}

async function load(id) {
  const res = await fetch("/api/documents/" + id);
  if (!res.ok) { toast("Document not found."); return; }
  DOC = await res.json();
  history.replaceState({}, "", "/workbench?doc=" + id);
  $("#docname").textContent = DOC.filename;
  $("#docmeta").textContent =
    `${DOC.doc_type} · ${DOC.page_count} page(s) · ` +
    `extraction ${(DOC.extraction_confidence ?? 0).toFixed(2)} · ` +
    `${DOC.duration_ms ? (DOC.duration_ms < 1000 ? DOC.duration_ms + " ms"
        : (DOC.duration_ms / 1000).toFixed(1) + " s") : ""}`;
  $("#pdflink").href = `/api/documents/${DOC.id}/pdf`;
  $("#score").textContent = `score ${DOC.risk_score ?? "—"} · ${DOC.band || "—"}`;
  $("#pv").textContent = "policy " + (DOC.policy.version || "—");
  renderPages();
  renderTabs();
  renderTab();
  await loadRail();
}

document.querySelectorAll(".tabs button").forEach((b) =>
  b.addEventListener("click", () => { TAB = b.dataset.tab; renderTabs(); renderTab(); }));
document.querySelectorAll(".docbar .seg button").forEach((b) =>
  b.addEventListener("click", () => {
    OVMODE = b.dataset.ov;
    document.querySelectorAll(".docbar .seg button").forEach((x) =>
      x.classList.toggle("on", x === b));
    renderOverlays();
  }));

document.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key === "j" || e.key === "J") $("#act-next")?.click();
  if (e.key === "a" || e.key === "A") $("#act-post")?.click();
});

(async function boot() {
  await loadRail();
  const id = new URLSearchParams(location.search).get("doc");
  if (id) await load(id);
  else if (QUEUE.length) await load(QUEUE[0].id);
  else $("#tabbody").innerHTML =
    `<div class="empty">Nothing to review yet.<br><br>
     <a class="btn" href="/">Go to the board and run a sample</a></div>`;
})();
