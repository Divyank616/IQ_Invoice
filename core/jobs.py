"""
The job that runs phases 1 to 5, plus the human resolutions of phase 6.

Phases are individually timed and individually retryable in the sense that a
failure marks the phase rather than losing the document: a silently vanished
invoice is the worst failure mode an AP queue can have, so a failed document
stays on the board with its error visible.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field as dc_field
from decimal import Decimal

from . import document as doc_mod, extract as ex_mod, reconcile as rec_mod, scoring, store

PHASES = [
    ("intake", "Intake"),
    ("understand", "Document understanding"),
    ("enrich", "Enrichment and identity"),
    ("reconcile", "Line reconciliation"),
    ("score", "Score and route"),
]


@dataclass
class Ctx:
    doc_id: str
    path: str
    filename: str
    source: str = "upload"
    sender_email: str | None = None
    policy: dict = dc_field(default_factory=scoring.load_policy)
    sha256: str = ""
    page_count: int = 0
    doc_type: str = "digital"
    pages: list = dc_field(default_factory=list)
    rows: list = dc_field(default_factory=list)
    fields: dict = dc_field(default_factory=dict)
    dropped: list = dc_field(default_factory=list)
    ocr_confidence: float | None = None
    extraction_confidence: float = 0.0
    vendor_match: dict = dc_field(default_factory=dict)
    vendor: dict | None = None
    bank: dict = dc_field(default_factory=dict)
    posture: str = "unknown"
    posture_why: str = ""
    ex_tax: Decimal | None = None
    ex_tax_basis: str = ""
    po: dict = dc_field(default_factory=dict)
    recon: list = dc_field(default_factory=list)
    duplicate_of: str | None = None
    history_count: int = 0
    history_avg: float = 0.0
    signals: list = dc_field(default_factory=list)
    routing: dict = dc_field(default_factory=dict)
    phase_times: dict = dc_field(default_factory=dict)


def _d(v):
    return None if v is None else Decimal(str(v))


# ---------------------------------------------------------------------------
def phase_intake(ctx: Ctx):
    with open(ctx.path, "rb") as fh:
        raw = fh.read()
    ctx.sha256 = hashlib.sha256(raw).hexdigest()
    prior = store.q1(
        "SELECT id FROM documents WHERE sha256 = ? AND id <> ? AND status <> 'processing_failed'",
        (ctx.sha256, ctx.doc_id))
    if prior:
        ctx.duplicate_of = prior["id"]
    return {"bytes": len(raw), "sha256": ctx.sha256, "source": ctx.source,
            "duplicate_of": ctx.duplicate_of}


def phase_understand(ctx: Ctx):
    read = doc_mod.read(ctx.path)
    ctx.doc_type = read["doc_type"]
    ctx.page_count = read["page_count"]
    ctx.rows = read["rows"]
    ctx.ocr_confidence = read["ocr_confidence"]
    ctx.pages = doc_mod.render_pages(ctx.path, store.PAGES, ctx.doc_id)

    ctx.fields = ex_mod.extract(ctx.rows)
    ctx.dropped = ex_mod.verify(ctx.fields, ctx.rows)

    confs = [ctx.fields[k]["confidence"] for k in ("invoice_number", "invoice_date", "total")]
    base = min(confs) if confs else 0.0
    if ctx.ocr_confidence is not None and ctx.ocr_confidence < 80:
        base *= 0.85
    ctx.extraction_confidence = round(base, 3)

    return {"doc_type": ctx.doc_type, "pages": ctx.pages,
            "ocr_confidence": ctx.ocr_confidence,
            "fields_found": sum(1 for k, v in ctx.fields.items()
                                if k != "line_items" and v["value"] not in (None, "")),
            "line_items": len(ctx.fields["line_items"]),
            "dropped": ctx.dropped,
            "extraction_confidence": ctx.extraction_confidence}


def phase_enrich(ctx: Ctx):
    ctx.vendor_match = rec_mod.resolve_vendor(
        ctx.fields, ctx.sender_email, ctx.policy["fuzzy"]["vendor"])
    ctx.vendor = ctx.vendor_match["vendor"]
    ctx.bank = rec_mod.check_bank(ctx.fields, ctx.vendor)

    # logical duplicate: same vendor and invoice number, whatever the bytes
    if not ctx.duplicate_of and ctx.vendor and ctx.fields["invoice_number"]["value"]:
        prior = store.q1(
            "SELECT id FROM documents WHERE vendor_id = ? AND invoice_number = ? "
            "AND id <> ? AND queue <> 'blocked' AND status <> 'processing_failed'",
            (ctx.vendor["vendor_id"], ctx.fields["invoice_number"]["value"], ctx.doc_id))
        if prior:
            ctx.duplicate_of = prior["id"]

    line_sum = None
    items = ctx.fields["line_items"]
    if items and all(i["extended"] is not None for i in items):
        line_sum = sum((i["extended"] for i in items), Decimal("0"))
    ctx.posture, ctx.posture_why = rec_mod.tax_posture(
        line_sum, ctx.fields["subtotal"]["value"], ctx.fields["total"]["value"])

    rate = 18.0
    ref = ctx.fields["po_reference"]["value"]
    if ref:
        row = store.q1("SELECT tax_rate_pct FROM po_lines WHERE po_number LIKE ? LIMIT 1",
                       (f"%{str(ref)[-4:]}",))
        if row:
            rate = row["tax_rate_pct"]
    ctx.ex_tax, ctx.ex_tax_basis = rec_mod.ex_tax(
        ctx.posture, ctx.fields["subtotal"]["value"], ctx.fields["total"]["value"],
        ctx.fields["tax"]["value"], rate)

    ctx.po = rec_mod.find_po(ctx.fields, ctx.vendor, ctx.ex_tax, items)

    if ctx.vendor:
        hist = store.q(
            "SELECT total FROM documents WHERE vendor_id = ? AND id <> ? AND total IS NOT NULL",
            (ctx.vendor["vendor_id"], ctx.doc_id))
        vals = []
        for h in hist:
            try:
                vals.append(float(h["total"]))
            except (TypeError, ValueError):
                pass
        ctx.history_count = len(vals)
        ctx.history_avg = sum(vals) / len(vals) if vals else 0.0

    return {"vendor": dict(ctx.vendor) if ctx.vendor else None,
            "vendor_match": {k: v for k, v in ctx.vendor_match.items() if k != "vendor"},
            "bank": ctx.bank, "tax_posture": ctx.posture, "posture_why": ctx.posture_why,
            "ex_tax": str(ctx.ex_tax) if ctx.ex_tax is not None else None,
            "ex_tax_basis": ctx.ex_tax_basis,
            "po": {k: v for k, v in ctx.po.items() if k != "lines"},
            "duplicate_of": ctx.duplicate_of}


def phase_reconcile(ctx: Ctx):
    lines = ctx.po.get("lines") or []
    if not lines:
        ctx.recon = [{"invoice_line_no": li["line_no"], "po_line_no": None,
                      "verdict": "unmatched_on_invoice",
                      "note": "no purchase order to reconcile against"}
                     for li in ctx.fields["line_items"]]
    else:
        tol_pct = lines[0]["tolerance_pct"] or ctx.policy["tolerance"]["pct"]
        tol_abs = lines[0]["tolerance_abs"] or ctx.policy["tolerance"]["absolute"]
        ctx.recon = rec_mod.reconcile(ctx.fields["line_items"], lines, ctx.posture,
                                      tol_pct, tol_abs, ctx.policy["fuzzy"]["line"])
    counts: dict[str, int] = {}
    for r in ctx.recon:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return {"reconciliation": ctx.recon, "counts": counts,
            "tax_basis": "tax-exclusive on both sides"}


def phase_score(ctx: Ctx):
    ctx.signals = scoring.evaluate(ctx)
    ctx.routing = scoring.route(ctx, ctx.signals)
    return {"signals": ctx.signals, **ctx.routing}


PHASE_FNS = {"intake": phase_intake, "understand": phase_understand,
             "enrich": phase_enrich, "reconcile": phase_reconcile,
             "score": phase_score}


# ---------------------------------------------------------------------------
def ensure_row(ctx: Ctx) -> None:
    """
    Create the document row synchronously, before any worker thread starts.
    Otherwise the UI can poll for progress on a document that does not exist
    yet and get a 404 on its own upload.
    """
    existing = store.q1("SELECT id FROM documents WHERE id = ?", (ctx.doc_id,))
    if existing:
        return
    store.ex(
        "INSERT INTO documents (id, created_at, received_at, filename, source, "
        "sender_email, status, queue, policy_version) VALUES (?,?,?,?,?,?,?,?,?)",
        (ctx.doc_id, store.now(), store.now(), ctx.filename, ctx.source,
         ctx.sender_email, "processing", "processing",
         ctx.policy.get("version", "unversioned")))
    store.act(ctx.doc_id, "system", "received", {"filename": ctx.filename})


def run(ctx: Ctx) -> Ctx:
    started = time.time()
    ensure_row(ctx)

    for name, label in PHASES:
        t0 = time.time()
        try:
            payload = PHASE_FNS[name](ctx)
            ctx.phase_times[name] = int((time.time() - t0) * 1000)
            store.act(ctx.doc_id, "system", f"phase_{name}",
                      {"ms": ctx.phase_times[name], "label": label,
                       "summary": _summary(name, ctx, payload)})
        except Exception as exc:
            import traceback
            ctx.phase_times[name] = int((time.time() - t0) * 1000)
            store.ex("UPDATE documents SET status='processing_failed', queue='blocked' "
                     "WHERE id=?", (ctx.doc_id,))
            store.act(ctx.doc_id, "system", "phase_failed",
                      {"phase": name, "error": str(exc),
                       "traceback": traceback.format_exc()[-1500:]})
            return ctx

    _persist(ctx, int((time.time() - started) * 1000))
    return ctx


def _summary(name, ctx, payload):
    if name == "intake":
        return f"{payload['bytes'] // 1024} KB, sha {payload['sha256'][:10]}"
    if name == "understand":
        bits = [f"{payload['doc_type']}", f"{payload['fields_found']} fields",
                f"{payload['line_items']} line(s)"]
        if payload["ocr_confidence"] is not None:
            bits.append(f"OCR {payload['ocr_confidence']}%")
        return " · ".join(bits)
    if name == "enrich":
        v = ctx.vendor["legal_name"] if ctx.vendor else "unknown vendor"
        return f"{v} · tax {ctx.posture} · PO {ctx.po.get('po_number') or 'none'}"
    if name == "reconcile":
        return " · ".join(f"{v} {k}" for k, v in payload["counts"].items()) or "no lines"
    if name == "score":
        return f"score {payload['score']} · {payload['band']} · {payload['queue']}"
    return ""


def _persist(ctx: Ctx, duration_ms: int):
    f = ctx.fields
    r = ctx.routing
    store.ex(
        "UPDATE documents SET decided_at=?, sha256=?, page_count=?, doc_type=?, "
        "status=?, queue=?, band=?, risk_score=?, vendor_id=?, vendor_name=?, "
        "resolved_by=?, invoice_number=?, invoice_date=?, currency=?, subtotal=?, "
        "tax=?, total=?, tax_posture=?, po_number=?, po_matched_by=?, "
        "recommended_action=?, recommended_lines=?, extraction_confidence=?, "
        "duration_ms=?, bank_on_invoice=? WHERE id=?",
        (store.now(), ctx.sha256, ctx.page_count, ctx.doc_type,
         "awaiting_review" if r["queue"] != "ready_to_post" else "ready",
         r["queue"], r["band"], r["score"],
         ctx.vendor["vendor_id"] if ctx.vendor else None,
         ctx.vendor["legal_name"] if ctx.vendor else f["vendor_name"]["value"],
         ctx.vendor_match.get("by"),
         f["invoice_number"]["value"],
         rec_mod.iso_date(f["invoice_date"]["value"]),
         f["currency"]["value"] or "INR",
         str(f["subtotal"]["value"]) if f["subtotal"]["value"] is not None else None,
         str(f["tax"]["value"]) if f["tax"]["value"] is not None else None,
         str(f["total"]["value"]) if f["total"]["value"] is not None else None,
         ctx.posture, ctx.po.get("po_number"), ctx.po.get("by"),
         r["recommended_action"], json.dumps(r["recommended_lines"]),
         ctx.extraction_confidence, duration_ms,
         json.dumps(ctx.bank.get("on_invoice")), ctx.doc_id))

    rows = []
    for key, node in ctx.fields.items():
        if key == "line_items":
            continue
        rows.append((ctx.doc_id, key,
                     str(node["value"]) if node["value"] is not None else None,
                     str(node["value"]) if node["value"] is not None else None,
                     node["confidence"], (node["bbox"] or {}).get("page"),
                     json.dumps(node["bbox"]) if node["bbox"] else None, None, None))
    store.exmany("INSERT OR REPLACE INTO extractions VALUES (?,?,?,?,?,?,?,?,?)", rows)

    store.exmany(
        "INSERT OR REPLACE INTO invoice_lines VALUES (?,?,?,?,?,?,?,?,?)",
        [(ctx.doc_id, li["line_no"], li["description"], li["qty"], li["uom"],
          str(li["unit_price"]), str(li["extended"]), li["page"],
          json.dumps(li["bbox"])) for li in ctx.fields["line_items"]])

    store.exmany(
        "INSERT INTO reconciliations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(ctx.doc_id, r_.get("invoice_line_no"), r_.get("po_number"), r_.get("po_line_no"),
          r_.get("qty_invoiced"), r_.get("qty_ordered"), r_.get("qty_received"),
          r_.get("price_invoiced"), r_.get("price_po"), r_.get("price_variance_pct"),
          r_.get("amount_variance"), r_.get("basis"), r_.get("verdict"), r_.get("note"))
         for r_ in ctx.recon])

    store.exmany("INSERT INTO signals VALUES (?,?,?,?,?)",
                 [(ctx.doc_id, s["code"], s["weight"], s["observed"], s["explanation"])
                  for s in ctx.signals])

    store.exmany("INSERT INTO po_candidates VALUES (?,?,?,?,?,?)",
                 [(ctx.doc_id, c["po_number"], c["score"], c["balance"],
                   json.dumps({"amount_score": c["amount_score"],
                               "content_score": c["content_score"]}),
                   1 if c["po_number"] == ctx.po.get("po_number") else 0)
                  for c in (ctx.po.get("candidates") or [])])

    store.act(ctx.doc_id, "system", "routed",
              {"score": r["score"], "band": r["band"], "queue": r["queue"],
               "headline": r["headline"], "reasons": r["reasons"]})


# ---------------------------------------------------------------------------
# phase 6 — human resolutions
# ---------------------------------------------------------------------------
def post(doc_id: str, line_numbers: list[int] | None, actor: str = "reviewer",
         reason: str | None = None) -> dict:
    """Post an invoice, or just the approved lines of it."""
    doc = store.q1("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if not doc:
        raise KeyError("document not found")
    if doc["queue"] == "blocked":
        raise ValueError("a blocked document cannot be posted")

    lines = store.q("SELECT * FROM invoice_lines WHERE document_id = ? ORDER BY line_no",
                    (doc_id,))
    recs = {r["invoice_line_no"]: r for r in
            store.q("SELECT * FROM reconciliations WHERE document_id = ?", (doc_id,))}
    chosen = set(line_numbers) if line_numbers else {l["line_no"] for l in lines}

    approved, disputed = [], []
    amt_ok, amt_bad = Decimal("0"), Decimal("0")
    for li in lines:
        ext = Decimal(li["extended"] or "0")
        if li["line_no"] in chosen:
            approved.append({"line_no": li["line_no"], "description": li["description"],
                             "amount": str(ext)})
            amt_ok += ext
            rec = recs.get(li["line_no"])
            if rec and rec["po_line_no"]:
                store.ex(
                    "UPDATE po_lines SET qty_invoiced = qty_invoiced + ? "
                    "WHERE po_number = ? AND line_no = ?",
                    (li["qty"] or 0, rec["po_number"], rec["po_line_no"]))
        else:
            rec = recs.get(li["line_no"]) or {}
            disputed.append({"line_no": li["line_no"], "description": li["description"],
                             "amount": str(ext), "reason": rec.get("note")})
            amt_bad += ext

    store.ex("INSERT INTO postings (document_id, kind, amount, lines, reason, created_at) "
             "VALUES (?,?,?,?,?,?)",
             (doc_id, "approved", str(amt_ok), json.dumps(approved), reason, store.now()))
    if disputed:
        store.ex("INSERT INTO postings (document_id, kind, amount, lines, reason, created_at) "
                 "VALUES (?,?,?,?,?,?)",
                 (doc_id, "disputed", str(amt_bad), json.dumps(disputed),
                  "held pending vendor response", store.now()))

    # close any PO whose balance is now exhausted
    if doc["po_number"]:
        rows = store.q("SELECT * FROM po_lines WHERE po_number = ?", (doc["po_number"],))
        if rec_mod.balance(rows) <= 0:
            store.ex("UPDATE po_lines SET status='closed' WHERE po_number = ?",
                     (doc["po_number"],))

    new_queue = "needs_vendor_response" if disputed else "ready_to_post"
    new_status = "partially_posted" if disputed else "posted"
    store.ex("UPDATE documents SET status=?, queue=?, decided_at=? WHERE id=?",
             (new_status, new_queue, store.now(), doc_id))
    store.act(doc_id, actor, "posted",
              {"approved": approved, "disputed": disputed,
               "amount_approved": str(amt_ok), "amount_disputed": str(amt_bad),
               "reason": reason})
    return {"approved": approved, "disputed": disputed,
            "amount_approved": str(amt_ok), "amount_disputed": str(amt_bad),
            "status": new_status, "queue": new_queue}


def correct_field(doc_id: str, field_path: str, value: str, actor: str = "reviewer") -> dict:
    """A reviewer edits an extracted value; phases 3 to 5 then re-run."""
    before = store.q1(
        "SELECT value_parsed FROM extractions WHERE document_id = ? AND field_path = ?",
        (doc_id, field_path))
    store.ex(
        "INSERT OR REPLACE INTO extractions (document_id, field_path, value_raw, "
        "value_parsed, confidence, page, bbox, corrected_by, corrected_at) "
        "VALUES (?,?,?,?,?,"
        "(SELECT page FROM extractions WHERE document_id=? AND field_path=?),"
        "(SELECT bbox FROM extractions WHERE document_id=? AND field_path=?),?,?)",
        (doc_id, field_path, value, value, 1.0, doc_id, field_path, doc_id,
         field_path, actor, store.now()))
    store.ex("INSERT INTO corrections (document_id, field_path, model_value, "
             "human_value, created_at) VALUES (?,?,?,?,?)",
             (doc_id, field_path, before["value_parsed"] if before else None,
              value, store.now()))
    store.act(doc_id, actor, "field_corrected",
              {"field": field_path, "from": before["value_parsed"] if before else None,
               "to": value})
    return rescore(doc_id)


def choose_po(doc_id: str, po_number: str, actor: str = "reviewer",
              learn: bool = True) -> dict:
    doc = store.q1("SELECT * FROM documents WHERE id = ?", (doc_id,))
    store.ex("UPDATE documents SET po_number=?, po_matched_by='human_confirmed' WHERE id=?",
             (po_number, doc_id))
    store.ex("UPDATE po_candidates SET chosen = (po_number = ?) WHERE document_id = ?",
             (po_number, doc_id))
    if learn and doc and doc["vendor_id"]:
        line = store.q1("SELECT description FROM invoice_lines WHERE document_id = ? "
                        "ORDER BY line_no LIMIT 1", (doc_id,))
        if line and line["description"]:
            pattern = " ".join(line["description"].split()[:3])
            store.ex("INSERT INTO vendor_po_hints VALUES (?,?,?,?)",
                     (doc["vendor_id"], pattern, po_number, store.now()))
    store.act(doc_id, actor, "po_confirmed", {"po_number": po_number, "learned": learn})
    return rescore(doc_id)


def rescore(doc_id: str) -> dict:
    """
    Re-run phases 3 to 5 against the corrected values, without re-reading the
    document. This is what makes a field correction feel like editing rather
    than resubmitting.
    """
    doc = store.q1("SELECT * FROM documents WHERE id = ?", (doc_id,))
    stored = {e["field_path"]: e for e in
              store.q("SELECT * FROM extractions WHERE document_id = ?", (doc_id,))}
    lines = store.q("SELECT * FROM invoice_lines WHERE document_id = ? ORDER BY line_no",
                    (doc_id,))

    ctx = Ctx(doc_id=doc_id, path="", filename=doc["filename"], source=doc["source"])
    ctx.doc_type = doc["doc_type"]
    ctx.fields = {}
    for key in ("invoice_number", "invoice_date", "po_reference", "vendor_name",
                "vendor_tax_id", "subtotal", "tax", "total", "currency",
                "bank_account_last4", "bank_ifsc"):
        e = stored.get(key)
        raw = e["value_parsed"] if e else None
        val = ex_mod.dec(raw) if key in ("subtotal", "tax", "total") else raw
        ctx.fields[key] = {"value": val, "confidence": e["confidence"] if e else 0.0,
                           "quote": None,
                           "bbox": json.loads(e["bbox"]) if (e and e["bbox"]) else None,
                           "source": "corrected" if (e and e["corrected_by"]) else "label"}
    ctx.fields["line_items"] = [
        {"line_no": l["line_no"], "description": l["description"], "qty": l["qty"],
         "uom": l["uom"], "unit_price": ex_mod.dec(l["unit_price"]),
         "extended": ex_mod.dec(l["extended"]), "qty_inferred": False,
         "page": l["page"], "bbox": json.loads(l["bbox"] or "null")}
        for l in lines]
    ctx.extraction_confidence = min(
        [ctx.fields[k]["confidence"] for k in ("invoice_number", "invoice_date", "total")]
        or [0.0])

    phase_enrich(ctx)
    if doc["po_matched_by"] == "human_confirmed" and doc["po_number"]:
        ctx.po = {"po_number": doc["po_number"], "by": "human_confirmed",
                  "lines": rec_mod.po_lines(doc["po_number"]), "candidates": [],
                  "why": "a reviewer confirmed this purchase order"}
    phase_reconcile(ctx)
    phase_score(ctx)

    store.ex("DELETE FROM signals WHERE document_id = ?", (doc_id,))
    store.exmany("INSERT INTO signals VALUES (?,?,?,?,?)",
                 [(doc_id, s["code"], s["weight"], s["observed"], s["explanation"])
                  for s in ctx.signals])
    store.ex("DELETE FROM reconciliations WHERE document_id = ?", (doc_id,))
    store.exmany(
        "INSERT INTO reconciliations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(doc_id, r_.get("invoice_line_no"), r_.get("po_number"), r_.get("po_line_no"),
          r_.get("qty_invoiced"), r_.get("qty_ordered"), r_.get("qty_received"),
          r_.get("price_invoiced"), r_.get("price_po"), r_.get("price_variance_pct"),
          r_.get("amount_variance"), r_.get("basis"), r_.get("verdict"), r_.get("note"))
         for r_ in ctx.recon])

    r = ctx.routing
    store.ex("UPDATE documents SET queue=?, band=?, risk_score=?, recommended_action=?, "
             "recommended_lines=?, po_number=?, po_matched_by=?, tax_posture=? WHERE id=?",
             (r["queue"], r["band"], r["score"], r["recommended_action"],
              json.dumps(r["recommended_lines"]), ctx.po.get("po_number"),
              ctx.po.get("by"), ctx.posture, doc_id))
    store.act(doc_id, "system", "rescored",
              {"score": r["score"], "band": r["band"], "queue": r["queue"]})
    return {"score": r["score"], "band": r["band"], "queue": r["queue"],
            "headline": r["headline"], "reasons": r["reasons"],
            "signals": ctx.signals, "recommended_action": r["recommended_action"],
            "recommended_lines": r["recommended_lines"]}


def block(doc_id: str, reason: str, actor: str = "reviewer"):
    store.ex("UPDATE documents SET queue='blocked', status='blocked' WHERE id=?", (doc_id,))
    store.act(doc_id, actor, "blocked", {"reason": reason})
    return {"queue": "blocked"}


# ---------------------------------------------------------------------------
def start(src_path: str, filename: str, source: str = "upload",
          sender_email: str | None = None) -> Ctx:
    doc_id = "doc_" + uuid.uuid4().hex[:10]
    os.makedirs(store.DOCS, exist_ok=True)
    dest = os.path.join(store.DOCS, f"{doc_id}.pdf")
    shutil.copyfile(src_path, dest)
    ctx = Ctx(doc_id=doc_id, path=dest, filename=filename, source=source,
              sender_email=sender_email)
    return run(ctx)
