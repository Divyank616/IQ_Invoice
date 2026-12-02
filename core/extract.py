"""
Field extraction, label-anchored.

Every field is found by locating its label in the text and capturing the value
that follows it, rather than by scanning a whole line for anything that looks
like a value. That matters here because several layouts put three labelled
values on one physical row, and because the bank-detail block must never be
confused with an amount.

Each field comes back with a confidence, the literal text it was read from,
and a bounding box on the page.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import document as doc_mod

MONEY = r"(?:\d{1,3}(?:,\d{3})*|\d+)\.\d{2}"

DATE_PAT = (
    r"(?:\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4})"
)

# label -> (regex, confidence). Applied to each visual row.
META_PATTERNS = {
    "invoice_number": [
        (re.compile(r"(?:Invoice\s*No\.?|Invoice\s*Number|Bill\s*No\.?|Bill\s*#"
                    r"|Document\s*Number|Invoice\s*Ref\.?)\s*:?\s*([A-Z]{2,4}\s?-?\s?\d{3,6})",
                    re.I), 0.96),
    ],
    "invoice_date": [
        (re.compile(r"(?:Invoice\s*Date|Period\s*Ending|Dated|Issued|Date)\s*:?\s*("
                    + DATE_PAT + r")", re.I), 0.96),
    ],
    "po_reference": [
        (re.compile(r"(?:Purchase\s*Order|Customer\s*Order\s*Ref\.?|Order\s*Ref(?:erence)?"
                    r"|PO\s*No\.?|PO\s*Ref\.?)\s*:?\s*(P\.?O\.?\s?-?\s?\d{3,6})", re.I), 0.96),
        (re.compile(r"\b(PO\s?-\s?\d{3,6})\b"), 0.74),
    ],
    "vendor_tax_id": [
        (re.compile(r"(?:GSTIN|GST\s*Registration|Tax\s*ID|GST\s*No\.?)\s*:?\s*"
                    r"(\d{2}\s?[A-Z]{5}\s?\d{4}\s?[A-Z]\s?[0-9A-Z]{0,3})", re.I), 0.95),
    ],
    "bank_account_last4": [
        (re.compile(r"A/?C\s*(?:no\.?|number)?\s*ending\s*:?\s*(\d{4})", re.I), 0.95),
        (re.compile(r"Account\s*(?:no\.?|number)\s*:?\s*[X*]{2,}\s?(\d{4})", re.I), 0.9),
    ],
    "bank_ifsc": [
        (re.compile(r"IFSC\s*:?\s*([A-Z]{4}0[A-Z0-9]{6})", re.I), 0.95),
    ],
}

# totals are matched only at the START of a row, so a sentence that merely
# mentions GST ("inclusive of GST @ 18%") can never be read as a tax amount
TOTAL_LABELS = {
    "subtotal": (("SUBTOTAL", "TAXABLEVALUE", "NETAMOUNT", "NETVALUE", "AMOUNTBEFORETAX"), 0.95),
    "tax": (("GST", "CGST", "SGST", "IGST", "VAT", "TAX", "TAXAMOUNT"), 0.93),
    "total": (("TOTALPAYABLE", "INVOICETOTAL", "AMOUNTDUE", "GRANDTOTAL", "TOTALDUE",
               "AMOUNTPAYABLE", "TOTAL"), 0.96),
}

LINE_WITH_UOM = re.compile(
    r"^(?:\d{1,2}\s+)?(?P<desc>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\s+(?P<uom>[A-Za-z]{2,6})\s+"
    r"(?P<rate>" + MONEY + r")\s+(?P<amt>" + MONEY + r")$")
LINE_NO_UOM = re.compile(
    r"^(?:\d{1,2}\s+)?(?P<desc>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\s+"
    r"(?P<rate>" + MONEY + r")\s+(?P<amt>" + MONEY + r")$")
LINE_NO_QTY = re.compile(
    r"^(?:\d{1,2}\s+)?(?P<desc>.+?)\s+(?P<rate>" + MONEY + r")\s+(?P<amt>" + MONEY + r")$")

SKIP_ROW = ("REMITTANCE", "ACCOUNTNAME", "IFSC", "COMPUTERGENERATED", "GSTIN",
            "BILLEDTO", "CLIENT:", "ACCOUNT:", "PAYMENTBY", "PLEASENOTE",
            "ALLPRICES", "TAXID", "GSTREGISTRATION")
TOTAL_ROW = ("SUBTOTAL", "TAXABLEVALUE", "NETAMOUNT", "NETVALUE", "GST", "CGST",
             "SGST", "IGST", "VAT", "TOTAL", "AMOUNTDUE", "GRANDTOTAL",
             "LINEVALUE", "INVOICETOTAL", "AMOUNTPAYABLE")


def squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "").upper()


def dec(value):
    if value is None or value == "":
        return None
    t = str(value).replace(",", "").replace("₹", "")
    t = re.sub(r"(?i)\b(inr|rs\.?)\b", "", t)
    t = re.sub(r"[^\d.\-]", "", t)
    if t in ("", "-", "."):
        return None
    try:
        return Decimal(t).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def _node(value, conf, quote, box, source="label"):
    return {"value": value, "confidence": round(float(conf), 3),
            "quote": quote, "bbox": box, "source": source}


def _none(reason="not found"):
    return {"value": None, "confidence": 0.0, "quote": None, "bbox": None,
            "source": reason}


def _money_tail(text: str):
    ms = list(re.finditer(MONEY, text))
    if not ms:
        return None, None
    return dec(ms[-1].group(0)), ms[-1].group(0)


def extract(rows: list[dict]) -> dict:
    out: dict = {}

    # ---- labelled meta fields -------------------------------------------
    for field, patterns in META_PATTERNS.items():
        out[field] = _none()
        for rx, conf in patterns:
            hit = None
            for row in rows:
                m = rx.search(row["text"])
                if m:
                    hit = (m.group(1).strip(), m.group(0), row)
                    break
            if hit:
                raw, quote, row = hit
                out[field] = _node(raw, conf, quote,
                                   doc_mod.locate([row], raw, row["page"]))
                break

    # ---- totals, anchored at the start of a row --------------------------
    for field, (tokens, conf) in TOTAL_LABELS.items():
        out[field] = _none()
        best = None
        for row in rows:
            sq = squash(row["text"])
            for tok in tokens:
                if sq.startswith(tok):
                    val, lit = _money_tail(row["text"])
                    if val is None:
                        continue
                    # prefer the most specific label that matched
                    rank = tokens.index(tok)
                    if best is None or rank < best[0]:
                        best = (rank, val, lit, row)
                    break
        if best:
            _, val, lit, row = best
            out[field] = _node(val, conf, lit, doc_mod.locate([row], lit, row["page"]))

    # CGST + SGST presented separately
    parts = []
    for row in rows:
        sq = squash(row["text"])
        if sq.startswith("CGST") or sq.startswith("SGST"):
            v, lit = _money_tail(row["text"])
            if v is not None:
                parts.append((v, lit, row))
    if len(parts) >= 2:
        total_tax = sum((p[0] for p in parts), Decimal("0"))
        out["tax"] = _node(total_tax, 0.92, parts[0][1],
                           doc_mod.locate([parts[0][2]], parts[0][1], parts[0][2]["page"]),
                           source="summed components")

    # ---- vendor name: the first substantial row on page 1 ----------------
    out["vendor_name"] = _none()
    for row in rows[:5]:
        t = row["text"].strip()
        if len(t) < 6 or re.search(r"\d{4}", t):
            continue
        cleaned = re.sub(r"\b(TAX\s+)?INVOICE\b|\bSERVICE\s+INVOICE\b|\bBILL\b", "", t, flags=re.I)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" |·-")
        if len(cleaned) >= 6:
            out["vendor_name"] = _node(cleaned, 0.88, t[:120],
                                       doc_mod.locate([row], cleaned.split()[0], row["page"]))
            break

    out["currency"] = _node("INR", 0.9, None, None, source="derived") if any(
        "INR" in r["text"] or "GST" in r["text"].upper() for r in rows) else _none()

    # ---- line items -------------------------------------------------------
    out["line_items"] = _lines(rows)
    return out


def _lines(rows: list[dict]) -> list[dict]:
    items = []
    for row in rows:
        text = row["text"].strip()
        sq = squash(text)
        if any(sq.startswith(t) for t in TOTAL_ROW):
            continue
        if any(t in sq for t in SKIP_ROW):
            continue
        if len(re.findall(MONEY, text)) < 2:
            continue

        inferred = False
        m = LINE_WITH_UOM.match(text)
        if m:
            desc, qty, uom = m.group("desc"), float(m.group("qty")), m.group("uom").upper()
            rate, amt = dec(m.group("rate")), dec(m.group("amt"))
        else:
            m = LINE_NO_UOM.match(text)
            if m:
                desc, qty, uom = m.group("desc"), float(m.group("qty")), None
                rate, amt = dec(m.group("rate")), dec(m.group("amt"))
            else:
                m = LINE_NO_QTY.match(text)
                if not m:
                    continue
                desc, uom = m.group("desc"), None
                rate, amt = dec(m.group("rate")), dec(m.group("amt"))
                if not rate or rate == 0:
                    continue
                qty = float((amt / rate).quantize(Decimal("0.0001")))
                inferred = True

        desc = desc.strip(" .:|")
        if len(desc) < 3 or re.fullmatch(r"[\d\s,.%()-]+", desc):
            continue
        if rate is None or amt is None:
            continue
        if abs(Decimal(str(qty)) * rate - amt) > max(Decimal("2.00"), amt * Decimal("0.02")):
            continue
        m2 = re.search(r"\(([A-Za-z]{2,6})\)\s*$", desc)
        if uom is None and m2:
            uom = m2.group(1).upper()
            desc = desc[: m2.start()].strip()

        items.append({
            "line_no": len(items) + 1,
            "description": desc,
            "qty": qty,
            "uom": uom,
            "unit_price": rate,
            "extended": amt,
            "qty_inferred": inferred,
            "page": row["page"],
            "bbox": doc_mod.row_box(row),
        })
    return items


def verify(fields: dict, rows: list[dict]) -> list[str]:
    """
    Drop any field whose quote is not actually in the document. Catching a
    hallucinated value belongs in code, not in the model's good behaviour.
    """
    flat = squash(" ".join(r["text"] for r in rows))
    dropped = []
    for key, node in fields.items():
        if key == "line_items" or not isinstance(node, dict):
            continue
        if node.get("value") in (None, "") or node.get("source") == "derived":
            continue
        quote = node.get("quote")
        if not quote or squash(str(quote)) not in flat:
            fields[key] = _none("quote not found in document")
            dropped.append(key)
    return dropped
