"""SQLite store. Stdlib only; the schema mirrors the queue model."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORAGE = os.environ.get("STORAGE_DIR", os.path.join(ROOT, "storage"))
PAGES = os.path.join(STORAGE, "pages")
DOCS = os.path.join(STORAGE, "docs")
DB_PATH = os.path.join(STORAGE, "workbench.db")
SEED = os.path.join(ROOT, "seed")
SAMPLES = os.path.join(ROOT, "samples")

for d in (STORAGE, PAGES, DOCS):
    os.makedirs(d, exist_ok=True)

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    created_at TEXT, received_at TEXT, decided_at TEXT,
    filename TEXT, sha256 TEXT, source TEXT, sender_email TEXT,
    page_count INTEGER, doc_type TEXT,
    status TEXT, queue TEXT, band TEXT, risk_score INTEGER,
    policy_version TEXT,
    vendor_id TEXT, vendor_name TEXT, resolved_by TEXT,
    invoice_number TEXT, invoice_date TEXT, currency TEXT,
    subtotal TEXT, tax TEXT, total TEXT, tax_posture TEXT,
    po_number TEXT, po_matched_by TEXT,
    recommended_action TEXT, recommended_lines TEXT,
    extraction_confidence REAL, duration_ms INTEGER,
    bank_on_invoice TEXT
);

CREATE TABLE IF NOT EXISTS extractions (
    document_id TEXT, field_path TEXT, value_raw TEXT, value_parsed TEXT,
    confidence REAL, page INTEGER, bbox TEXT,
    corrected_by TEXT, corrected_at TEXT,
    PRIMARY KEY (document_id, field_path)
);

CREATE TABLE IF NOT EXISTS invoice_lines (
    document_id TEXT, line_no INTEGER, description TEXT, qty REAL,
    uom TEXT, unit_price TEXT, extended TEXT, page INTEGER, bbox TEXT,
    PRIMARY KEY (document_id, line_no)
);

CREATE TABLE IF NOT EXISTS reconciliations (
    document_id TEXT, invoice_line_no INTEGER, po_number TEXT, po_line_no INTEGER,
    qty_invoiced REAL, qty_ordered REAL, qty_received REAL,
    price_invoiced TEXT, price_po TEXT, price_variance_pct REAL,
    amount_variance TEXT, basis TEXT, verdict TEXT, note TEXT
);

CREATE TABLE IF NOT EXISTS signals (
    document_id TEXT, code TEXT, weight INTEGER, observed TEXT, explanation TEXT
);

CREATE TABLE IF NOT EXISTS po_candidates (
    document_id TEXT, po_number TEXT, score REAL, balance TEXT,
    evidence TEXT, chosen INTEGER
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT, actor TEXT, action TEXT, payload TEXT, created_at TEXT
);

CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT, field_path TEXT, model_value TEXT, human_value TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS postings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT, kind TEXT, amount TEXT, lines TEXT,
    reason TEXT, created_at TEXT
);

CREATE TABLE IF NOT EXISTS vendors (
    vendor_id TEXT PRIMARY KEY, legal_name TEXT, aliases TEXT, tax_id TEXT,
    status TEXT, payment_terms TEXT, default_currency TEXT, domains TEXT,
    bank TEXT, bank_history TEXT, buyer_email TEXT
);

CREATE TABLE IF NOT EXISTS po_lines (
    po_number TEXT, vendor_id TEXT, line_no INTEGER, sku TEXT, description TEXT,
    qty_ordered REAL, uom TEXT, unit_price REAL, qty_received REAL,
    qty_invoiced REAL, tax_rate_pct REAL, status TEXT, buyer_email TEXT,
    tolerance_pct REAL, tolerance_abs REAL, currency TEXT,
    PRIMARY KEY (po_number, line_no)
);

CREATE TABLE IF NOT EXISTS vendor_po_hints (
    vendor_id TEXT, pattern TEXT, po_number TEXT, created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_docs_queue ON documents(queue, received_at DESC);
"""

# A duplicate must be impossible to post, not merely detected. A partial unique
# index makes that a database guarantee rather than application logic that an
# alternative code path could bypass.
DUP_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_vendor_invoice
ON documents(vendor_id, invoice_number)
WHERE vendor_id IS NOT NULL AND invoice_number IS NOT NULL
      AND queue <> 'blocked' AND status <> 'processing_failed';
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        _local.c = c
    return c


def q(sql, params=()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, tuple(params)).fetchall()]


def q1(sql, params=()):
    rows = q(sql, params)
    return rows[0] if rows else None


def ex(sql, params=()):
    c = conn()
    c.execute(sql, tuple(params))
    c.commit()


def exmany(sql, rows):
    c = conn()
    c.executemany(sql, [tuple(r) for r in rows])
    c.commit()


def act(document_id: str, actor: str, action: str, payload=None):
    ex("INSERT INTO actions (document_id, actor, action, payload, created_at) "
       "VALUES (?,?,?,?,?)",
       (document_id, actor, action, json.dumps(payload, default=str) if payload else None, now()))


def seed(force: bool = False):
    c = conn()
    if force:
        c.execute("DELETE FROM vendors")
        c.execute("DELETE FROM po_lines")
        c.execute("DELETE FROM vendor_po_hints")
    if c.execute("SELECT COUNT(*) n FROM vendors").fetchone()["n"] and not force:
        return

    with open(os.path.join(SEED, "vendors.json"), encoding="utf-8") as fh:
        for v in json.load(fh):
            c.execute("INSERT OR REPLACE INTO vendors VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (v["vendor_id"], v["legal_name"], json.dumps(v["aliases"]),
                       v["tax_id"], v["status"], v["payment_terms"],
                       v["default_currency"], json.dumps(v.get("domains", [])),
                       json.dumps(v["bank"]), json.dumps(v.get("bank_history", [])),
                       v["buyer_email"]))

    with open(os.path.join(SEED, "purchase_orders.json"), encoding="utf-8") as fh:
        for po in json.load(fh):
            for ln in po["lines"]:
                c.execute(
                    "INSERT OR REPLACE INTO po_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (po["po_number"], po["vendor_id"], ln["line_no"], ln.get("sku"),
                     ln["description"], ln["qty_ordered"], ln["uom"], ln["unit_price"],
                     ln["qty_received"], ln.get("qty_invoiced", 0.0),
                     ln.get("tax_rate_pct", 18.0), po["status"], po["buyer"]["email"],
                     po["tolerance"]["pct"], po["tolerance"]["absolute"], po["currency"]))
    c.commit()


def init(reset: bool = False):
    c = conn()
    c.executescript(SCHEMA)
    try:
        c.executescript(DUP_INDEX)
    except sqlite3.OperationalError:
        pass
    c.commit()
    if reset:
        for t in ("documents", "extractions", "invoice_lines", "reconciliations",
                  "signals", "po_candidates", "actions", "corrections", "postings"):
            c.execute(f"DELETE FROM {t}")
        c.commit()
        import shutil
        for d in (PAGES, DOCS):
            if os.path.isdir(d):
                shutil.rmtree(d)
            os.makedirs(d, exist_ok=True)
    seed(force=reset)
