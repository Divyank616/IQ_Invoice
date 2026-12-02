/* AP Workbench board: queues that drain, and what the queue is made of. */

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "—"
  : Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));

const QUEUES = [
  ["ready_to_post", "Ready to post", "ready"],
  ["needs_review", "Needs review", "review"],
  ["needs_vendor_response", "Needs vendor response", "vendor"],
  ["blocked", "Blocked", "blocked"],
];

function toast(m) {
  const t = $("#toast");
  t.textContent = m;
  t.classList.add("on");
  setTimeout(() => t.classList.remove("on"), 2800);
}

function ageOf(iso) {
  if (!iso) return { text: "—", late: false };
  const hasTz = /(Z|[+-]\d{2}:?\d{2})$/.test(iso);
  const d = new Date(hasTz ? iso : iso + "Z");
  if (isNaN(d)) return { text: "—", late: false };
  const hours = (Date.now() - d.getTime()) / 36e5;
  if (hours < 1) return { text: `${Math.max(1, Math.round(hours * 60))}m`, late: false };
  if (hours < 24) return { text: `${Math.round(hours)}h`, late: false };
  const days = Math.round(hours / 24);
  return { text: `${days}d`, late: days > 7 };
}

async function loadMetrics() {
  const m = await (await fetch("/api/metrics")).json();
  $("#pv").textContent = "policy " + (m.policy_version || "—");
  const q = m.by_queue;
  $("#metrics").innerHTML = [
    { l: "Touchless rate", v: m.touchless_rate + "%", s: "reached posting with no human", hero: true },
    { l: "In queue", v: q.needs_review.count + q.needs_vendor_response.count,
      s: "₹" + money(q.needs_review.value + q.needs_vendor_response.value) + " awaiting a person" },
    { l: "Blocked value", v: "₹" + money(q.blocked.value), s: q.blocked.count + " document(s) stopped" },
    { l: "Median time to decision",
      v: m.median_ms < 1000 ? m.median_ms + " ms" : m.median_seconds + " s",
      s: "received to routed" },
    { l: "Corrections per 100", v: m.corrections_per_100, s: "human edits to extracted fields" },
    { l: "Documents processed", v: m.total, s: "all time" },
  ].map((t) => `<div class="metric ${t.hero ? "hero" : ""}">
      <div class="l">${esc(t.l)}</div><div class="v">${esc(t.v)}</div>
      <div class="s">${esc(t.s)}</div></div>`).join("");

  const max = Math.max(1, ...m.signals.map((s) => s.n));
  $("#bars").innerHTML = m.signals.length
    ? m.signals.map((s) => `<div class="bar">
        <code>${esc(s.code)}</code>
        <div class="track"><i style="width:${(s.n / max) * 100}%"></i>
          <span>${esc(s.title)}</span></div>
        <div class="n">${s.n}</div></div>`).join("")
    : `<div class="empty">No exceptions recorded yet.</div>`;

  $("#byvendor").innerHTML = m.signals_by_vendor.length
    ? m.signals_by_vendor.map((r) => `<tr><td><code>${esc(r.code)}</code></td>
        <td>${esc(r.vendor_name || "unknown")}</td><td class="num">${r.n}</td></tr>`).join("")
    : `<tr class="dim"><td colspan="3">Nothing yet.</td></tr>`;
}

async function loadBoard() {
  const docs = await (await fetch("/api/documents")).json();
  const totals = {};
  QUEUES.forEach(([k]) => (totals[k] = { n: 0, v: 0 }));
  docs.forEach((d) => {
    if (!totals[d.queue]) totals[d.queue] = { n: 0, v: 0 };
    totals[d.queue].n++;
    totals[d.queue].v += Number(d.total || 0);
  });

  $("#board").innerHTML = QUEUES.map(([key, label, cls]) => {
    const items = docs.filter((d) => d.queue === key);
    const cards = items.map((d) => {
      const a = ageOf(d.received_at);
      const tags = (d.signals || []).slice(0, 2)
        .map((s) => `<span class="tag">${esc(s.code)}</span>`).join("");
      return `<a class="doccard" href="/workbench?doc=${esc(d.id)}">
        <div class="v">${esc(d.vendor_name || "Unknown vendor")}</div>
        <div class="m"><span>${esc(d.invoice_number || "no number")}</span>
          <span>${esc(d.po_number || "no PO")}</span></div>
        <div class="amt">₹${money(d.total)}</div>
        <div class="tags"><span class="risk ${esc(d.band || "")}">${d.risk_score ?? "—"}</span>
          ${tags}<span class="age ${a.late ? "late" : ""}">${esc(a.text)}</span></div>
      </a>`;
    }).join("");
    const t = totals[key] || { n: 0, v: 0 };
    return `<div class="col ${cls}">
      <h3>${esc(label)} <b>${t.n}</b></h3>
      <div class="val">₹${money(t.v)}</div>
      ${cards || '<div class="colempty">Nothing here.</div>'}
    </div>`;
  }).join("");
}

async function loadPos() {
  const pos = await (await fetch("/api/pos")).json();
  $("#pos").innerHTML = pos.map((p) => {
    const consumed = p.lines.some((l) => l.qty_invoiced > 0);
    return `<tr class="${p.status !== "open" ? "dim" : ""}">
      <td style="font-family:var(--mono)">${esc(p.po_number)}</td>
      <td>${esc(p.status)}</td>
      <td class="num">${p.lines.length}</td>
      <td class="num" style="${consumed ? "font-weight:600" : ""}">${money(p.balance)}</td>
      <td style="color:var(--muted);font-size:11.5px">${
        p.lines.map((l) => `${esc(l.description)} — ${l.qty_invoiced}/${l.qty_ordered} ${esc(l.uom)} invoiced`).join("<br>")
      }</td></tr>`;
  }).join("");
}

async function loadSamples() {
  const list = await (await fetch("/api/samples")).json();
  $("#samples").innerHTML = list.length
    ? list.map((s) => `<button class="btn" data-f="${esc(s.file)}">
        ${esc(s.label)} <span style="color:var(--faint);font-size:11px">${esc(s.kind)}</span>
      </button>`).join("")
    : `<span style="font-size:12.5px;color:var(--faint)">
        No samples — run <code>python tools/generate_invoices.py</code>.</span>`;
  document.querySelectorAll("#samples button").forEach((b) =>
    b.addEventListener("click", () => fire(b.dataset.f, b)));
}

async function fire(file, btn) {
  if (btn) { btn.disabled = true; btn.textContent = "processing…"; }
  const res = await fetch("/api/samples/" + encodeURIComponent(file), { method: "POST" });
  if (!res.ok) { toast("Could not start that sample."); if (btn) btn.disabled = false; return; }
  const { document_id } = await res.json();
  await waitFor(document_id);
  if (btn) { btn.disabled = false; btn.innerHTML = btn.innerHTML.replace("processing…", ""); }
  location.href = "/workbench?doc=" + document_id;
}

async function waitFor(id) {
  for (let i = 0; i < 150; i++) {
    const p = await (await fetch(`/api/documents/${id}/progress`)).json();
    if (p.done) return p;
    await new Promise((r) => setTimeout(r, 400));
  }
}

$("#upload").addEventListener("click", () => $("#file").click());
$("#file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  const res = await fetch("/api/documents", { method: "POST", body: fd });
  if (!res.ok) { toast("Upload refused."); return; }
  const { document_id } = await res.json();
  toast("Processing " + f.name + "…");
  await waitFor(document_id);
  location.href = "/workbench?doc=" + document_id;
});

$("#reset").addEventListener("click", async () => {
  if (!confirm("Clear every document and restore purchase orders to their opening balances?")) return;
  await fetch("/api/demo/reset", { method: "POST" });
  toast("Reset. Purchase orders are back to opening balances.");
  refresh();
});

function refresh() { loadMetrics(); loadBoard(); loadPos(); }
refresh();
loadSamples();
