"""Flask routes. The UI polls a progress endpoint rather than holding a stream."""
from __future__ import annotations

import json
import os
import shutil
import threading
import uuid

from flask import Blueprint, jsonify, request, send_file, send_from_directory

from . import jobs, scoring, store
from .reconcile import balance, po_lines

api = Blueprint("api", __name__)

SAMPLE_LABELS = {
    "inv-01-brightpath.pdf": ("Brightpath freight", "history"),
    "inv-02-caraway.pdf": ("Caraway stationery", "history"),
    "inv-03-meridian.pdf": ("Meridian tooling", "history"),
    "inv-04-solstice.pdf": ("Solstice facilities", "history"),
    "inv-05-taxflip.pdf": ("Tax-inclusive prices", "edge case 1"),
    "inv-06-nopo.pdf": ("No PO reference", "edge case 2"),
    "inv-07-bankchange.pdf": ("Bank details changed", "edge case 3"),
    "inv-08-overbill.pdf": ("One line over", "edge case 4"),
    "inv-09-scanned.pdf": ("Scanned image", "spare"),
}


def _j(v):
    return json.loads(v) if v else None


# ---------------------------------------------------------------------------
# intake
# ---------------------------------------------------------------------------
def _launch(src: str, filename: str, source: str):
    doc_id = "doc_" + uuid.uuid4().hex[:10]
    os.makedirs(store.DOCS, exist_ok=True)
    dest = os.path.join(store.DOCS, f"{doc_id}.pdf")
    shutil.copyfile(src, dest)
    ctx = jobs.Ctx(doc_id=doc_id, path=dest, filename=filename, source=source)
    jobs.ensure_row(ctx)          # synchronous, so /progress never 404s

    def worker():
        try:
            jobs.run(ctx)
        except Exception as exc:  # the document must never vanish silently
            store.ex("UPDATE documents SET status='processing_failed', queue='blocked' "
                     "WHERE id=?", (doc_id,))
            store.act(doc_id, "system", "phase_failed", {"error": str(exc)})

    threading.Thread(target=worker, daemon=True).start()
    return doc_id


@api.post("/documents")
def upload():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify({"error": "a PDF invoice is required"}), 400
    tmp = os.path.join(store.STORAGE, "upload_" + uuid.uuid4().hex[:8] + ".pdf")
    f.save(tmp)
    doc_id = _launch(tmp, os.path.basename(f.filename), "upload")
    try:
        os.remove(tmp)
    except OSError:
        pass
    return jsonify({"document_id": doc_id})


@api.get("/samples")
def samples():
    if not os.path.isdir(store.SAMPLES):
        return jsonify([])
    out = []
    for f in sorted(os.listdir(store.SAMPLES)):
        if f.lower().endswith(".pdf"):
            label, kind = SAMPLE_LABELS.get(f, (f, ""))
            out.append({"file": f, "label": label, "kind": kind})
    return jsonify(out)


@api.post("/samples/<path:name>")
def run_sample(name):
    src = os.path.join(store.SAMPLES, os.path.basename(name))
    if not os.path.exists(src):
        return jsonify({"error": "sample not found; run tools/generate_invoices.py"}), 404
    return jsonify({"document_id": _launch(src, os.path.basename(name), "sample")})


@api.get("/documents/<doc_id>/progress")
def progress(doc_id):
    doc = store.q1("SELECT status, queue, risk_score, band FROM documents WHERE id=?",
                   (doc_id,))
    if not doc:
        return jsonify({"status": "unknown", "phases": []}), 404
    phases = []
    for a in store.q("SELECT action, payload, created_at FROM actions "
                     "WHERE document_id=? ORDER BY id", (doc_id,)):
        if a["action"].startswith("phase_"):
            p = _j(a["payload"]) or {}
            phases.append({"name": a["action"][6:], "label": p.get("label", ""),
                           "ms": p.get("ms"), "summary": p.get("summary"),
                           "error": p.get("error")})
    done = doc["status"] not in ("processing",)
    return jsonify({"status": doc["status"], "queue": doc["queue"],
                    "band": doc["band"], "score": doc["risk_score"],
                    "phases": phases, "done": done})


# ---------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------
@api.get("/documents")
def list_documents():
    sql = "SELECT * FROM documents WHERE 1=1"
    params = []
    if request.args.get("queue"):
        sql += " AND queue = ?"
        params.append(request.args["queue"])
    if request.args.get("q"):
        sql += " AND (invoice_number LIKE ? OR vendor_name LIKE ? OR filename LIKE ?)"
        params += [f"%{request.args['q']}%"] * 3
    sql += " ORDER BY received_at DESC, rowid DESC LIMIT 400"
    docs = store.q(sql, params)
    for d in docs:
        d["recommended_lines"] = _j(d["recommended_lines"]) or []
        d["signals"] = store.q("SELECT code, weight FROM signals WHERE document_id=?",
                               (d["id"],))
    return jsonify(docs)


@api.get("/documents/<doc_id>")
def get_document(doc_id):
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not doc:
        return jsonify({"error": "not found"}), 404
    doc["recommended_lines"] = _j(doc["recommended_lines"]) or []
    doc["bank_on_invoice"] = _j(doc["bank_on_invoice"])

    fields = {}
    for e in store.q("SELECT * FROM extractions WHERE document_id=?", (doc_id,)):
        fields[e["field_path"]] = {
            "value": e["value_parsed"], "confidence": e["confidence"],
            "page": e["page"], "bbox": _j(e["bbox"]),
            "corrected_by": e["corrected_by"],
        }
    doc["fields"] = fields
    doc["lines"] = [
        {**l, "bbox": _j(l["bbox"])}
        for l in store.q("SELECT * FROM invoice_lines WHERE document_id=? ORDER BY line_no",
                         (doc_id,))
    ]
    doc["reconciliation"] = store.q(
        "SELECT * FROM reconciliations WHERE document_id=? "
        "ORDER BY COALESCE(invoice_line_no, 99)", (doc_id,))
    doc["signals"] = store.q("SELECT * FROM signals WHERE document_id=?", (doc_id,))
    for s in doc["signals"]:
        s["title"] = scoring.SIGNAL_TITLES.get(s["code"], s["code"])
    doc["candidates"] = store.q(
        "SELECT * FROM po_candidates WHERE document_id=? ORDER BY score DESC", (doc_id,))
    for c in doc["candidates"]:
        c["evidence"] = _j(c["evidence"])
    doc["actions"] = store.q(
        "SELECT * FROM actions WHERE document_id=? ORDER BY id", (doc_id,))
    for a in doc["actions"]:
        a["payload"] = _j(a["payload"])
    doc["postings"] = store.q("SELECT * FROM postings WHERE document_id=?", (doc_id,))
    for p in doc["postings"]:
        p["lines"] = _j(p["lines"])

    routed = next((a for a in reversed(doc["actions"])
                   if a["action"] in ("routed", "rescored")), None)
    doc["headline"] = (routed or {}).get("payload", {}).get("headline")
    doc["reasons"] = (routed or {}).get("payload", {}).get("reasons", [])

    pages = []
    for n in range(1, (doc["page_count"] or 1) + 1):
        if os.path.exists(os.path.join(store.PAGES, f"{doc_id}_p{n}.png")):
            pages.append(n)
    doc["pages"] = pages
    doc["policy"] = scoring.load_policy()
    doc["message"] = compose_message(doc)
    return jsonify(doc)


@api.get("/documents/<doc_id>/page/<int:n>")
def page_image(doc_id, n):
    return send_from_directory(store.PAGES, f"{doc_id}_p{n}.png")


@api.get("/documents/<doc_id>/pdf")
def original_pdf(doc_id):
    path = os.path.join(store.DOCS, f"{doc_id}.pdf")
    if not os.path.exists(path):
        return jsonify({"error": "not found"}), 404
    return send_file(path, mimetype="application/pdf")


# ---------------------------------------------------------------------------
# outbound messages
# ---------------------------------------------------------------------------
def compose_message(doc: dict) -> dict | None:
    """
    The forgotten output. Note where each one is addressed: a bank-detail
    block goes to the buyer internally, never to the vendor, because emailing
    the vendor to ask whether they changed their bank account means emailing
    whoever sent the invoice.
    """
    inv = doc.get("invoice_number") or "(no invoice number)"
    vendor = doc.get("vendor_name") or "an unidentified vendor"
    codes = {s["code"] for s in doc.get("signals", [])}
    buyer = "ap-team@meridian.example"
    if doc.get("po_number"):
        row = store.q1("SELECT buyer_email FROM po_lines WHERE po_number=? LIMIT 1",
                       (doc["po_number"],))
        if row:
            buyer = row["buyer_email"]

    if doc["queue"] == "blocked" and "S05" in codes:
        bank = doc.get("bank_on_invoice") or {}
        return {
            "audience": "internal",
            "to": buyer,
            "subject": f"Do not pay — remittance details changed on {inv} ({vendor})",
            "body": "\n".join([
                f"Invoice {inv} from {vendor} has been blocked before payment.",
                "",
                f"The remittance block names account ending {bank.get('account_last4')} "
                f"(IFSC {bank.get('ifsc')}). That does not match the account held on file.",
                "",
                "Every other check on this invoice passed: the purchase order matched, "
                "every line reconciled and extraction confidence was high. That is exactly "
                "why this control exists.",
                "",
                "Before any change is made to the vendor record, call the vendor on the "
                "number held in the vendor master — not a number printed on this invoice — "
                "and verify the change with a known contact.",
                "",
                "This alert has deliberately not been sent to the vendor.",
            ]),
        }

    if doc["queue"] == "blocked" and doc.get("recommended_action") == "block_duplicate":
        return {"audience": "internal", "to": buyer,
                "subject": f"Duplicate blocked: {inv} from {vendor}",
                "body": f"Invoice {inv} from {vendor} has already been processed and was "
                        f"blocked as a duplicate. No purchase-order balance was consumed."}

    if doc["queue"] == "needs_vendor_response":
        missing = next((s["observed"] for s in doc.get("signals", [])
                        if s["code"] == "S01"), "the missing fields")
        disputed = [p for p in doc.get("postings", []) if p["kind"] == "disputed"]
        if disputed:
            d = disputed[0]
            lines = "\n".join(
                f"  - Line {l['line_no']}: {l['description']} — {l['reason']}"
                for l in (d["lines"] or []))
            return {"audience": "vendor", "to": f"accounts@{(vendor.split()[0] or 'vendor').lower()}.example",
                    "subject": f"Query on invoice {inv}",
                    "body": "\n".join([
                        f"We have received invoice {inv} and have approved the undisputed "
                        f"portion for payment on terms.",
                        "",
                        "The following is on hold pending your response:",
                        lines,
                        "",
                        f"Amount approved and queued for payment: {doc.get('currency', 'INR')} "
                        f"{[p for p in doc['postings'] if p['kind'] == 'approved'][0]['amount']}",
                        f"Amount held: {doc.get('currency', 'INR')} {d['amount']}",
                        "",
                        "Please either issue a credit note for the difference or send the "
                        "supporting approval for the revised rate.",
                    ])}
        return {"audience": "vendor",
                "to": f"accounts@{(vendor.split()[0] or 'vendor').lower()}.example",
                "subject": f"Information needed to process your invoice",
                "body": "\n".join([
                    f"We have received your invoice but cannot process it as submitted.",
                    "",
                    f"Missing: {missing}.",
                    "",
                    "Everything else on the document checked out, so this should be a short "
                    "fix. Please resend with the missing details and we will process it on "
                    "the original terms.",
                ])}

    if doc["queue"] == "needs_review":
        return {"audience": "internal", "to": buyer,
                "subject": f"Review needed: {inv} from {vendor}",
                "body": "\n".join([f"Invoice {inv} scored {doc.get('risk_score')} and needs "
                                   f"a decision.", ""] +
                                  [f"  - {s['code']} {s['title']}: {s['explanation']}"
                                   for s in doc.get("signals", [])])}
    return None


# ---------------------------------------------------------------------------
# phase 6 actions
# ---------------------------------------------------------------------------
@api.patch("/documents/<doc_id>/fields")
def patch_field(doc_id):
    body = request.get_json(force=True)
    field, value = body.get("field"), body.get("value")
    if not field:
        return jsonify({"error": "field is required"}), 400
    return jsonify(jobs.correct_field(doc_id, field, value))


@api.post("/documents/<doc_id>/po")
def set_po(doc_id):
    body = request.get_json(force=True)
    if not body.get("po_number"):
        return jsonify({"error": "po_number is required"}), 400
    return jsonify(jobs.choose_po(doc_id, body["po_number"],
                                  learn=bool(body.get("learn", True))))


@api.post("/documents/<doc_id>/approve")
def approve(doc_id):
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(jobs.post(doc_id, body.get("lines"), reason=body.get("reason")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except KeyError:
        return jsonify({"error": "document not found"}), 404


@api.post("/documents/<doc_id>/block")
def block(doc_id):
    body = request.get_json(force=True)
    if not body.get("reason"):
        return jsonify({"error": "a reason is required"}), 400
    return jsonify(jobs.block(doc_id, body["reason"]))


# ---------------------------------------------------------------------------
# board data
# ---------------------------------------------------------------------------
@api.get("/metrics")
def metrics():
    docs = store.q("SELECT queue, status, total, risk_score, duration_ms, received_at, "
                   "decided_at FROM documents")
    by_queue = {}
    for q in scoring.QUEUES:
        rows = [d for d in docs if d["queue"] == q]
        value = 0.0
        for d in rows:
            try:
                value += float(d["total"] or 0)
            except ValueError:
                pass
        by_queue[q] = {"count": len(rows), "value": round(value, 2)}

    touchless = [d for d in docs if d["queue"] == "ready_to_post"
                 and d["status"] in ("ready", "posted")]
    total = len(docs) or 1
    durations = sorted(d["duration_ms"] for d in docs if d["duration_ms"])
    median_ms = durations[len(durations) // 2] if durations else 0

    corrections = store.q1("SELECT COUNT(*) n FROM corrections")["n"]
    sig_counts = store.q(
        "SELECT code, COUNT(*) n FROM signals GROUP BY code ORDER BY n DESC")
    for s in sig_counts:
        s["title"] = scoring.SIGNAL_TITLES.get(s["code"], s["code"])
    by_vendor = store.q(
        "SELECT s.code, d.vendor_name, COUNT(*) n FROM signals s "
        "JOIN documents d ON d.id = s.document_id "
        "GROUP BY s.code, d.vendor_name ORDER BY n DESC LIMIT 12")

    return jsonify({
        "total": len(docs),
        "by_queue": by_queue,
        "touchless_rate": round(100.0 * len(touchless) / total, 1),
        "median_ms": median_ms,
        "median_seconds": round(median_ms / 1000.0, 2),
        "corrections_per_100": round(100.0 * corrections / total, 1),
        "signals": sig_counts,
        "signals_by_vendor": by_vendor,
        "policy_version": scoring.load_policy().get("version"),
    })


@api.get("/pos")
def pos():
    rows = store.q("SELECT * FROM po_lines ORDER BY po_number, line_no")
    grouped = {}
    for r in rows:
        grouped.setdefault(r["po_number"], []).append(r)
    out = []
    for po, lines in grouped.items():
        out.append({"po_number": po, "vendor_id": lines[0]["vendor_id"],
                    "status": lines[0]["status"], "balance": str(balance(lines)),
                    "lines": lines})
    return jsonify(out)


@api.get("/policy")
def get_policy():
    return jsonify(scoring.load_policy())


@api.put("/policy")
def put_policy():
    return jsonify(scoring.save_policy(request.get_json(force=True)))


@api.post("/policy/preview")
def preview_policy():
    """What the last N documents would have scored under proposed bands."""
    bands = (request.get_json(force=True) or {}).get("bands") or {}
    policy = scoring.load_policy()
    policy = {**policy, "bands": {**policy["bands"], **bands}}
    counts = {"clear": 0, "light": 0, "review": 0, "stop": 0}
    for d in store.q("SELECT risk_score FROM documents WHERE risk_score IS NOT NULL"):
        counts[scoring.band_for(d["risk_score"], policy)] += 1
    return jsonify({"counts": counts, "bands": policy["bands"]})


@api.post("/demo/reset")
def reset():
    store.init(reset=True)
    return jsonify({"ok": True, "at": store.now()})
