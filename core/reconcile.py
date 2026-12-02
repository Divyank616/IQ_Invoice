"""
Phases 3 and 4 — identity, PO candidates, and line-level reconciliation.

Reconciliation is per line, not per invoice. That is what makes partial
approval a UI affordance later rather than a rebuild, and it is the reason the
tax-posture routine sits here: both sides have to be on the same tax footing
before any line can be compared.
"""
from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from rapidfuzz import fuzz

from . import store
from .extract import dec

SUFFIXES = ["private limited", "pvt ltd", "pvt. ltd.", "pvt", "limited", "ltd",
            "llp", "llc", "inc", "gmbh", "co", "company", "corp", "works", "services"]


def vendor_key(name: str) -> str:
    if not name:
        return ""
    t = re.sub(r"[^a-z0-9& ]+", " ", name.lower())
    for s in sorted(SUFFIXES, key=len, reverse=True):
        t = re.sub(r"\b" + re.escape(s) + r"\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def iso_date(value):
    if not value:
        return None
    text = str(value).strip().rstrip(".")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%b %d %Y", "%b %d, %Y",
                "%d %b %Y", "%B %d %Y", "%m/%d/%Y"):
        try:
            from datetime import datetime
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# vendor
# ---------------------------------------------------------------------------
def resolve_vendor(fields: dict, sender_email: str | None, fuzzy: int = 92) -> dict:
    vendors = store.q("SELECT * FROM vendors")
    tax_id = (fields["vendor_tax_id"]["value"] or "").replace(" ", "").upper()
    if tax_id:
        for v in vendors:
            if (v["tax_id"] or "").replace(" ", "").upper() == tax_id:
                return {"vendor": v, "by": "tax_id", "score": 100.0,
                        "why": f"GSTIN {tax_id} matched the vendor master exactly"}

    key = vendor_key(fields["vendor_name"]["value"] or "")
    if key:
        for v in vendors:
            if vendor_key(v["legal_name"]) == key:
                return {"vendor": v, "by": "legal_name", "score": 100.0,
                        "why": "legal name matched exactly after normalisation"}
            for alias in json.loads(v["aliases"] or "[]"):
                if vendor_key(alias) == key:
                    return {"vendor": v, "by": "alias", "score": 100.0,
                            "why": f"matched the registered trading name '{alias}'"}
        best, score, on = None, 0.0, None
        for v in vendors:
            for cand in [v["legal_name"]] + json.loads(v["aliases"] or "[]"):
                s = fuzz.token_set_ratio(key, vendor_key(cand))
                if s > score:
                    best, score, on = v, s, cand
        if best and score >= fuzzy:
            return {"vendor": best, "by": "fuzzy_name", "score": round(score, 1),
                    "why": f"fuzzy name match to '{on}' at {score:.0f}"}

    if sender_email and "@" in sender_email:
        domain = sender_email.split("@")[-1].lower()
        for v in vendors:
            if domain in [d.lower() for d in json.loads(v["domains"] or "[]")]:
                return {"vendor": v, "by": "sender_domain", "score": 70.0,
                        "why": f"sender domain {domain} is registered to this vendor"}

    return {"vendor": None, "by": "none", "score": 0.0,
            "why": "no vendor matched by tax ID, name, alias or sender domain"}


def check_bank(fields: dict, vendor: dict | None) -> dict:
    """The payment-redirection control."""
    on_invoice = {
        "account_last4": fields["bank_account_last4"]["value"],
        "ifsc": (fields["bank_ifsc"]["value"] or "").upper() or None,
    }
    if not vendor:
        return {"status": "unknown", "on_invoice": on_invoice, "on_file": None,
                "why": "no vendor record to compare against"}
    on_file = json.loads(vendor["bank"] or "{}")
    if not on_invoice["account_last4"]:
        return {"status": "absent", "on_invoice": on_invoice, "on_file": on_file,
                "why": "the invoice carries no remittance account"}

    same_acct = str(on_invoice["account_last4"]) == str(on_file.get("account_last4"))
    same_ifsc = (not on_invoice["ifsc"] or not on_file.get("ifsc")
                 or on_invoice["ifsc"] == on_file["ifsc"].upper())
    if same_acct and same_ifsc:
        status, why = "match", "remittance details match the account held on file"
    else:
        bits = []
        if not same_acct:
            bits.append(f"account ending {on_invoice['account_last4']} against "
                        f"{on_file.get('account_last4')} on file")
        if not same_ifsc:
            bits.append(f"IFSC {on_invoice['ifsc']} against {on_file.get('ifsc')} on file")
        status, why = "mismatch", "; ".join(bits)

    recent = False
    verified = on_file.get("verified_on")
    if verified:
        try:
            recent = (date.today() - date.fromisoformat(verified)).days <= 30
        except ValueError:
            recent = False
    return {"status": status, "on_invoice": on_invoice, "on_file": on_file,
            "why": why, "recently_changed": recent, "verified_on": verified}


# ---------------------------------------------------------------------------
# tax posture and PO candidates
# ---------------------------------------------------------------------------
def tax_posture(line_sum, subtotal, total):
    tol = Decimal("1.00")
    if line_sum is None:
        return "unknown", "no line items were recovered"
    if subtotal is not None and abs(line_sum - subtotal) <= tol:
        return "separated", "line values sum to the stated taxable value, so tax is added on top"
    if total is not None and abs(line_sum - total) <= tol:
        return "embedded", "line values sum to the stated invoice total, so tax is already inside them"
    return "unknown", "line values match neither the taxable value nor the total"


def ex_tax(posture, subtotal, total, tax, rate_pct):
    if posture == "separated" and subtotal is not None:
        return subtotal, "stated taxable value"
    if posture == "embedded" and total is not None and rate_pct:
        rate = Decimal(str(rate_pct)) / Decimal("100")
        return (total / (Decimal("1") + rate)).quantize(Decimal("0.01"), ROUND_HALF_UP), \
            f"invoice total restated tax-exclusive at {rate_pct:g}%"
    if subtotal is not None:
        return subtotal, "stated taxable value (posture unclear)"
    if total is not None and tax is not None:
        return total - tax, "total less stated tax"
    return total, "gross total, no tax information available"


def po_lines(po_number: str) -> list[dict]:
    return store.q("SELECT * FROM po_lines WHERE po_number = ? ORDER BY line_no",
                   (po_number,))


def balance(lines: list[dict]) -> Decimal:
    tot = Decimal("0")
    for ln in lines:
        rem = Decimal(str(ln["qty_ordered"])) - Decimal(str(ln["qty_invoiced"]))
        if rem < 0:
            rem = Decimal("0")
        tot += rem * Decimal(str(ln["unit_price"]))
    return tot.quantize(Decimal("0.01"))


def find_po(fields: dict, vendor: dict | None, invoice_ex_tax, line_items) -> dict:
    """Explicit reference first; otherwise score every open PO and keep the top three."""
    ref = fields["po_reference"]["value"]
    if ref:
        ref = re.sub(r"\s|\.", "", str(ref)).upper().replace("PO", "PO-").replace("--", "-")
        m = re.search(r"(\d{3,6})$", ref)
        ref = f"PO-{m.group(1)}" if m else ref
        lines = po_lines(ref)
        if lines:
            if vendor and lines[0]["vendor_id"] != vendor["vendor_id"]:
                return {"po_number": None, "by": "none", "candidates": [],
                        "why": f"{ref} exists but belongs to another vendor"}
            return {"po_number": ref, "by": "explicit_reference", "lines": lines,
                    "candidates": [], "why": f"{ref} is printed on the invoice"}
        return {"po_number": None, "by": "none", "candidates": [],
                "why": f"{ref} is printed on the invoice but is not in the PO master"}

    if not vendor:
        return {"po_number": None, "by": "none", "candidates": [],
                "why": "no vendor resolved, so no PO search was possible"}

    # a vendor-level hint learned from a previous confirmation
    for hint in store.q("SELECT * FROM vendor_po_hints WHERE vendor_id = ?",
                        (vendor["vendor_id"],)):
        for li in line_items:
            if hint["pattern"].lower() in (li["description"] or "").lower():
                lines = po_lines(hint["po_number"])
                if lines and lines[0]["status"] == "open":
                    return {"po_number": hint["po_number"], "by": "learned_association",
                            "lines": lines, "candidates": [],
                            "why": f"a reviewer previously associated '{hint['pattern']}' "
                                   f"from this vendor with {hint['po_number']}"}

    open_pos = store.q(
        "SELECT DISTINCT po_number FROM po_lines WHERE vendor_id = ? AND status = 'open'",
        (vendor["vendor_id"],))
    cands = []
    for row in open_pos:
        lines = po_lines(row["po_number"])
        bal = balance(lines)
        if bal <= 0:
            continue
        amt_score = 0.0
        if invoice_ex_tax is not None and bal > 0:
            delta = abs(invoice_ex_tax - bal) / bal
            amt_score = max(0.0, 100.0 * (1 - float(delta)))
        desc_scores = []
        for li in line_items:
            best = max((fuzz.token_set_ratio((li["description"] or "").lower(),
                                             (pl["description"] or "").lower())
                        for pl in lines), default=0)
            desc_scores.append(best)
        content = sum(desc_scores) / len(desc_scores) if desc_scores else 0.0
        score = round(0.6 * amt_score + 0.4 * content, 1)
        cands.append({"po_number": row["po_number"], "balance": str(bal),
                      "amount_score": round(amt_score, 1),
                      "content_score": round(content, 1),
                      "score": score, "lines": lines})

    cands.sort(key=lambda c: -c["score"])
    public = [{k: v for k, v in c.items() if k != "lines"} for c in cands[:3]]
    if not cands:
        return {"po_number": None, "by": "none", "candidates": [],
                "why": "this vendor has no open purchase orders with a remaining balance"}

    top = cands[0]
    runner = cands[1]["score"] if len(cands) > 1 else 0.0
    if top["score"] < 60:
        return {"po_number": None, "by": "none", "candidates": public,
                "why": f"best candidate {top['po_number']} only scored {top['score']}"}
    if top["score"] - runner < 5:
        return {"po_number": top["po_number"], "by": "inferred_ambiguous",
                "lines": top["lines"], "candidates": public,
                "why": f"{top['po_number']} and {cands[1]['po_number']} score within 5 points "
                       f"of each other"}
    return {"po_number": top["po_number"], "by": "inferred", "lines": top["lines"],
            "candidates": public,
            "why": f"no PO reference on the document; {top['po_number']} scored "
                   f"{top['score']} on balance and line content, against {runner} for the runner-up"}


# ---------------------------------------------------------------------------
# line-level reconciliation
# ---------------------------------------------------------------------------
def reconcile(line_items, po_rows, posture, tolerance_pct, tolerance_abs, line_fuzzy=80):
    """
    Each invoice line gets its own verdict. Both sides are restated
    tax-exclusive before anything is compared.
    """
    out, used = [], set()
    for li in line_items:
        best, score = None, -1.0
        for pl in po_rows:
            s = fuzz.token_set_ratio((li["description"] or "").lower(),
                                     (pl["description"] or "").lower())
            if pl["line_no"] in used:
                s -= 25
            if s > score:
                best, score = pl, s
        if best is None or score < line_fuzzy:
            out.append({"invoice_line_no": li["line_no"], "po_line_no": None,
                        "verdict": "unmatched_on_invoice", "similarity": max(score, 0.0),
                        "note": "no PO line matched this description"})
            continue
        used.add(best["line_no"])

        rate_pct = Decimal(str(best["tax_rate_pct"] or 0))
        unit = li["unit_price"] or Decimal("0")
        ext = li["extended"] or Decimal("0")
        if posture == "embedded" and rate_pct:
            factor = Decimal("1") + rate_pct / Decimal("100")
            unit = (unit / factor).quantize(Decimal("0.01"), ROUND_HALF_UP)
            ext = (ext / factor).quantize(Decimal("0.01"), ROUND_HALF_UP)
        po_unit = Decimal(str(best["unit_price"]))
        price_var = float((unit - po_unit) / po_unit * 100) if po_unit else 0.0

        qty = Decimal(str(li["qty"] or 0))
        cumulative = Decimal(str(best["qty_invoiced"])) + qty
        expected_ext = (qty * po_unit).quantize(Decimal("0.01"))
        amount_var = ext - expected_ext
        tol = max(Decimal(str(tolerance_pct)) / Decimal("100") * expected_ext,
                  Decimal(str(tolerance_abs)) / Decimal("10"))

        # The two problems are independent. A line can be over price AND over
        # receipt, and collapsing that into a single verdict hides half of it
        # from the risk model, so both are computed and both are reported.
        qty_over = cumulative > Decimal(str(best["qty_received"])) + Decimal("0.001")
        price_over = abs(price_var) > float(tolerance_pct)
        notes = []
        if price_over:
            notes.append(f"unit price {unit} is {price_var:+.1f}% against the agreed "
                         f"{po_unit}, outside the {tolerance_pct:g}% tolerance")
        if qty_over:
            notes.append(f"billing {qty:g} units would take the total invoiced to "
                         f"{cumulative:g} against {best['qty_received']:g} receipted")

        if qty_over:
            verdict = "quantity_over_receipt"
        elif price_over:
            verdict = "variance_over_tolerance"
        elif abs(amount_var) <= tol:
            verdict = "ok"
            notes = ["price and quantity agree with the purchase order"]
        else:
            verdict = "variance_within_tolerance"
            notes = [f"extended amount differs by {amount_var} but stays inside tolerance"]
        note = "; ".join(notes)

        out.append({
            "invoice_line_no": li["line_no"], "po_line_no": best["line_no"],
            "po_number": best["po_number"], "similarity": round(score, 1),
            "qty_invoiced": float(qty), "qty_ordered": best["qty_ordered"],
            "qty_received": best["qty_received"],
            "price_invoiced": str(unit), "price_po": str(po_unit),
            "price_variance_pct": round(price_var, 2),
            "amount_variance": str(amount_var),
            "basis": "excl" if posture != "unknown" else "unknown",
            "verdict": verdict, "note": note,
            "price_over": price_over, "qty_over": qty_over,
            "po_description": best["description"],
        })

    for pl in po_rows:
        if pl["line_no"] not in used:
            rem = Decimal(str(pl["qty_ordered"])) - Decimal(str(pl["qty_invoiced"]))
            if rem > 0:
                out.append({"invoice_line_no": None, "po_line_no": pl["line_no"],
                            "po_number": pl["po_number"], "verdict": "unbilled_on_po",
                            "po_description": pl["description"],
                            "note": f"{rem:g} {pl['uom']} still unbilled on this PO line"})
    return out
