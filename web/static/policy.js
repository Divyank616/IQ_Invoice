/* Policy editor with a live band preview over the documents already processed. */

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const SIGNALS = [
  ["S01", "Mandatory field missing", "Invoice number, date, total or vendor identity is absent — and absent because there was nothing on the document to quote, not because the reader gave up"],
  ["S02", "Low extraction confidence", "The lowest mandatory-field confidence is under the floor"],
  ["S03", "Vendor unresolved", "No match by tax ID, legal name, alias or sender domain"],
  ["S04", "Vendor not approved", "The vendor is on file but its status is pending or blocked"],
  ["S05", "Bank details differ from file", "The remittance block does not match the account held on the vendor record"],
  ["S06", "Bank details recently changed", "The account on file was changed within the last 30 days"],
  ["S07", "No purchase order matched", "No explicit reference and no candidate scored high enough"],
  ["S08", "PO match inferred, not explicit", "The PO was chosen by balance and line content rather than read off the page"],
  ["S09", "Ambiguous PO candidates", "Two or more open POs score within five points of each other"],
  ["S10", "Line variance over tolerance", "A line's unit price is outside the PO's tolerance after tax normalisation"],
  ["S11", "Quantity exceeds goods received", "Cumulative invoiced quantity would pass the quantity receipted"],
  ["S12", "Value anomalous for this vendor", "Well above the vendor's recent average, once there is enough history to judge"],
];

const BAND_COLORS = { clear: "#15803d", light: "#1e40af", review: "#b45309", stop: "#b42318" };
let original = null;

function toast(m) {
  const t = $("#toast");
  t.textContent = m;
  t.classList.add("on");
  setTimeout(() => t.classList.remove("on"), 2800);
}

function render(cfg) {
  $("#pv").textContent = "policy " + (cfg.version || "—");
  $("#weights").innerHTML = SIGNALS.map(([code, title]) =>
    `<label for="w-${code}"><b>${esc(code)}</b> ${esc(title)}</label>
     <input id="w-${code}" data-w="${code}" type="number" min="0" max="100"
            value="${cfg.weights[code]}">`).join("");

  $("#bands").innerHTML = [
    ["clear", "Light band starts at", "below this a document posts with no flag"],
    ["light", "Review band starts at", "at or above this a human sees it"],
    ["review", "Stop band starts at", "at or above this the document is blocked"],
  ].map(([k, label, help]) =>
    `<label for="b-${k}">${esc(label)}<small>${esc(help)}</small></label>
     <input id="b-${k}" data-b="${k}" type="number" min="0" max="200" value="${cfg.bands[k]}">`
  ).join("");

  $("#ov-bank").checked = !!cfg.overrides.bank_mismatch_blocks;
  $("#ov-vendor").checked = !!cfg.overrides.unapproved_vendor_never_posts;

  $("#sigtable").innerHTML = SIGNALS.map(([code, title, when]) =>
    `<tr><td style="font-family:var(--mono)">${esc(code)}</td>
      <td>${esc(title)}</td><td style="color:var(--muted)">${esc(when)}</td></tr>`).join("");

  document.querySelectorAll("#bands input").forEach((i) =>
    i.addEventListener("input", preview));
  preview();
}

async function preview() {
  const bands = {};
  document.querySelectorAll("#bands input").forEach((i) => {
    bands[i.dataset.b] = Number(i.value);
  });
  const res = await fetch("/api/policy/preview", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ bands }),
  });
  const out = await res.json();
  const total = Math.max(1, Object.values(out.counts).reduce((a, b) => a + b, 0));
  $("#preview").innerHTML = ["clear", "light", "review", "stop"].map((k) =>
    `<i style="width:${(out.counts[k] / total) * 100}%;background:${BAND_COLORS[k]}"
        title="${k}: ${out.counts[k]}">${out.counts[k] ? out.counts[k] : ""}</i>`).join("");
}

$("#save").addEventListener("click", async () => {
  const weights = {}, bands = {};
  document.querySelectorAll("#weights input").forEach((i) =>
    (weights[i.dataset.w] = Number(i.value)));
  document.querySelectorAll("#bands input").forEach((i) =>
    (bands[i.dataset.b] = Number(i.value)));
  const body = {
    weights, bands,
    overrides: {
      bank_mismatch_blocks: $("#ov-bank").checked,
      unapproved_vendor_never_posts: $("#ov-vendor").checked,
    },
  };
  const res = await fetch("/api/policy", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) { toast("Save failed."); return; }
  original = await res.json();
  toast("Saved. Documents already decided keep the policy version they were decided under.");
});

$("#revert").addEventListener("click", () => {
  if (original) render(original);
  toast("Reverted to the last saved policy.");
});

(async function boot() {
  original = await (await fetch("/api/policy")).json();
  render(original);
})();
