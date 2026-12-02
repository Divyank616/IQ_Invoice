"""
Generate the AP Workbench invoice corpus.

Nine PDFs across four layout families, each carrying a remittance block,
because the bank-detail check is the signal that catches payment redirection
and it needs somewhere real to read from.

    python tools/generate_invoices.py
"""
from __future__ import annotations

import io
import os
import random
import sys

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "samples")
W, H = A4


def _m(v):
    return f"{v:,.2f}"


def _rule(c, y, x0=18 * mm, x1=W - 18 * mm, grey=0.6, width=0.6):
    c.setStrokeGray(grey)
    c.setLineWidth(width)
    c.line(x0, y, x1, y)


# ---------------------------------------------------------------------------
# layout families
# ---------------------------------------------------------------------------
def layout_ledger(c, v, inv):
    """Boxed header, right-aligned meta column, tax summary stack."""
    y = H - 24 * mm
    c.setFont("Helvetica-Bold", 17)
    c.drawString(18 * mm, y, v["name"])
    y -= 6 * mm
    c.setFont("Helvetica", 8.5)
    for ln in v["address"]:
        c.drawString(18 * mm, y, ln)
        y -= 4.2 * mm
    c.drawString(18 * mm, y, f"GSTIN {v['gstin']}")

    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(W - 18 * mm, H - 24 * mm, inv.get("title", "TAX INVOICE"))
    yy = H - 33 * mm
    c.setFont("Helvetica", 9)
    for label, val in inv["meta"]:
        c.drawRightString(W - 48 * mm, yy, label)
        c.drawRightString(W - 18 * mm, yy, str(val))
        yy -= 5 * mm

    y = H - 66 * mm
    c.setFont("Helvetica", 9)
    c.drawString(18 * mm, y, "Billed to: Meridian Industries Pvt Ltd, Plot 14, MIDC Bhosari, Pune 411026")

    y -= 12 * mm
    _rule(c, y + 4 * mm)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(18 * mm, y, "#")
    c.drawString(25 * mm, y, "Description")
    c.drawRightString(120 * mm, y, "Qty")
    c.drawString(125 * mm, y, "UOM")
    c.drawRightString(163 * mm, y, "Rate")
    c.drawRightString(W - 18 * mm, y, "Amount")
    _rule(c, y - 2.5 * mm)
    y -= 9 * mm
    c.setFont("Helvetica", 9)
    for i, li in enumerate(inv["lines"], 1):
        c.drawString(18 * mm, y, str(i))
        c.drawString(25 * mm, y, li["description"])
        c.drawRightString(120 * mm, y, f"{li['qty']:g}")
        c.drawString(125 * mm, y, li["uom"])
        c.drawRightString(163 * mm, y, _m(li["unit_price"]))
        c.drawRightString(W - 18 * mm, y, _m(li["qty"] * li["unit_price"]))
        y -= 6.5 * mm

    y -= 3 * mm
    _rule(c, y + 3 * mm)
    c.setFont("Helvetica", 9.5)
    for label, val in inv["totals"]:
        c.drawRightString(163 * mm, y, label)
        c.drawRightString(W - 18 * mm, y, _m(val))
        y -= 6 * mm
    c.setFont("Helvetica-Bold", 11.5)
    c.drawString(118 * mm, y - 1 * mm, inv["total_label"])
    c.drawRightString(W - 18 * mm, y - 1 * mm, f"INR {_m(inv['total'])}")
    return y


def layout_slate(c, v, inv):
    """Dark masthead band, meta inline under it, boxed totals panel."""
    c.setFillGray(0.13)
    c.rect(0, H - 30 * mm, W, 30 * mm, stroke=0, fill=1)
    c.setFillGray(1)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(18 * mm, H - 17 * mm, v["name"])
    c.setFont("Helvetica", 11)
    c.drawRightString(W - 18 * mm, H - 17 * mm, inv.get("title", "INVOICE"))
    c.setFont("Helvetica", 8)
    c.drawString(18 * mm, H - 24 * mm, " · ".join(v["address"]) + f" · GSTIN {v['gstin']}")
    c.setFillGray(0)

    y = H - 42 * mm
    c.setFont("Helvetica", 9)
    for label, val in inv["meta"]:
        c.drawString(18 * mm, y, f"{label}  {val}")
        y -= 5 * mm
    c.drawString(18 * mm, y, "Account: Meridian Industries Pvt Ltd, Pune")

    y -= 13 * mm
    c.setFillGray(0.93)
    c.rect(18 * mm, y - 2 * mm, W - 36 * mm, 7.5 * mm, stroke=0, fill=1)
    c.setFillGray(0)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(20 * mm, y + 0.5 * mm, "ITEM")
    c.drawRightString(122 * mm, y + 0.5 * mm, "QTY")
    c.drawString(127 * mm, y + 0.5 * mm, "UNIT")
    c.drawRightString(164 * mm, y + 0.5 * mm, "PRICE")
    c.drawRightString(W - 20 * mm, y + 0.5 * mm, "TOTAL")
    y -= 9 * mm
    c.setFont("Helvetica", 9)
    for li in inv["lines"]:
        c.drawString(20 * mm, y, li["description"])
        c.drawRightString(122 * mm, y, f"{li['qty']:g}")
        c.drawString(127 * mm, y, li["uom"])
        c.drawRightString(164 * mm, y, _m(li["unit_price"]))
        c.drawRightString(W - 20 * mm, y, _m(li["qty"] * li["unit_price"]))
        y -= 6.5 * mm

    y -= 6 * mm
    box_h = 8 * mm + len(inv["totals"]) * 6 * mm
    c.setStrokeGray(0.45)
    c.rect(112 * mm, y - box_h + 6 * mm, W - 130 * mm, box_h)
    c.setFont("Helvetica", 9)
    yy = y
    for label, val in inv["totals"]:
        c.drawString(115 * mm, yy, label)
        c.drawRightString(W - 23 * mm, yy, _m(val))
        yy -= 6 * mm
    c.setFont("Helvetica-Bold", 10.5)
    c.drawString(115 * mm, yy, inv["total_label"])
    c.drawRightString(W - 23 * mm, yy, _m(inv["total"]))
    return yy


def layout_plain(c, v, inv):
    """Typewriter-ish services invoice, meta as a label block on the left."""
    y = H - 24 * mm
    c.setFont("Helvetica-Bold", 15)
    c.drawString(18 * mm, y, v["name"].upper())
    y -= 5 * mm
    _rule(c, y, width=1.1, grey=0.25)
    y -= 7 * mm
    c.setFont("Helvetica", 8.5)
    for ln in v["address"]:
        c.drawString(18 * mm, y, ln)
        y -= 4.2 * mm
    c.drawString(18 * mm, y, f"GST Registration: {v['gstin']}")

    y -= 12 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(18 * mm, y, inv.get("title", "SERVICE INVOICE"))
    y -= 8 * mm
    c.setFont("Helvetica", 9)
    for label, val in inv["meta"]:
        c.drawString(18 * mm, y, f"{label}: {val}")
        y -= 5 * mm
    c.drawString(18 * mm, y, "Client: Meridian Industries Pvt Ltd, Pune")

    y -= 14 * mm
    _rule(c, y + 4.5 * mm)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(18 * mm, y, "Description of service")
    c.drawRightString(128 * mm, y, "Units")
    c.drawString(133 * mm, y, "UOM")
    c.drawRightString(165 * mm, y, "Rate")
    c.drawRightString(W - 18 * mm, y, "Amount")
    _rule(c, y - 2.5 * mm)
    y -= 9 * mm
    c.setFont("Helvetica", 9)
    for li in inv["lines"]:
        c.drawString(18 * mm, y, li["description"])
        c.drawRightString(128 * mm, y, f"{li['qty']:g}")
        c.drawString(133 * mm, y, li["uom"])
        c.drawRightString(165 * mm, y, _m(li["unit_price"]))
        c.drawRightString(W - 18 * mm, y, _m(li["qty"] * li["unit_price"]))
        y -= 6.5 * mm

    y -= 5 * mm
    c.setFont("Helvetica", 9.5)
    for label, val in inv["totals"]:
        c.drawRightString(165 * mm, y, label)
        c.drawRightString(W - 18 * mm, y, _m(val))
        y -= 6 * mm
    _rule(c, y + 3 * mm, x0=120 * mm)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(120 * mm, y - 2 * mm, inv["total_label"])
    c.drawRightString(W - 18 * mm, y - 2 * mm, f"INR {_m(inv['total'])}")
    return y


def layout_compact(c, v, inv):
    """Narrow single-column bill with the meta woven into a header paragraph."""
    y = H - 26 * mm
    c.setFont("Helvetica-Bold", 16)
    c.drawCentredString(W / 2, y, v["name"])
    y -= 5.5 * mm
    c.setFont("Helvetica", 8.5)
    c.drawCentredString(W / 2, y, " | ".join(v["address"]))
    y -= 4.5 * mm
    c.drawCentredString(W / 2, y, f"GSTIN {v['gstin']}")

    y -= 10 * mm
    c.setFont("Helvetica-Bold", 12.5)
    c.drawCentredString(W / 2, y, inv.get("title", "TAX INVOICE"))
    y -= 9 * mm
    c.setFont("Helvetica", 9)
    meta = "    ".join(f"{k} {val}" for k, val in inv["meta"])
    c.drawCentredString(W / 2, y, meta)

    y -= 12 * mm
    _rule(c, y + 4 * mm, x0=28 * mm, x1=W - 28 * mm)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(28 * mm, y, "Particulars")
    c.drawRightString(120 * mm, y, "Qty")
    c.drawString(125 * mm, y, "UOM")
    c.drawRightString(158 * mm, y, "Rate")
    c.drawRightString(W - 28 * mm, y, "Value")
    _rule(c, y - 2.5 * mm, x0=28 * mm, x1=W - 28 * mm)
    y -= 9 * mm
    c.setFont("Helvetica", 9)
    for li in inv["lines"]:
        c.drawString(28 * mm, y, li["description"])
        c.drawRightString(120 * mm, y, f"{li['qty']:g}")
        c.drawString(125 * mm, y, li["uom"])
        c.drawRightString(158 * mm, y, _m(li["unit_price"]))
        c.drawRightString(W - 28 * mm, y, _m(li["qty"] * li["unit_price"]))
        y -= 6.5 * mm

    y -= 4 * mm
    _rule(c, y + 3 * mm, x0=110 * mm, x1=W - 28 * mm)
    c.setFont("Helvetica", 9.5)
    for label, val in inv["totals"]:
        c.drawRightString(158 * mm, y, label)
        c.drawRightString(W - 28 * mm, y, _m(val))
        y -= 6 * mm
    c.setFont("Helvetica-Bold", 11)
    c.drawString(110 * mm, y - 1 * mm, inv["total_label"])
    c.drawRightString(W - 28 * mm, y - 1 * mm, f"INR {_m(inv['total'])}")
    return y


LAYOUTS = {"ledger": layout_ledger, "slate": layout_slate,
           "plain": layout_plain, "compact": layout_compact}


def remittance(c, bank, note=None):
    """The block the bank-detail signal reads. Always present, wording varies."""
    y = 34 * mm
    c.setStrokeGray(0.55)
    c.setLineWidth(0.6)
    c.rect(18 * mm, y - 16 * mm, W - 36 * mm, 22 * mm)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(21 * mm, y + 1.5 * mm, "REMITTANCE DETAILS")
    c.setFont("Helvetica", 8.5)
    c.drawString(21 * mm, y - 4 * mm,
                 f"Account Name: {bank['holder_name']}    "
                 f"A/C ending {bank['account_last4']}    IFSC {bank['ifsc']}")
    c.drawString(21 * mm, y - 9.5 * mm,
                 note or "Payment by NEFT or RTGS to the account above. "
                         "Please quote the invoice number as the remittance reference.")
    c.setFont("Helvetica-Oblique", 7.5)
    c.setFillGray(0.4)
    c.drawString(21 * mm, y - 14.5 * mm, "Computer generated document. No signature required.")
    c.setFillGray(0)


# ---------------------------------------------------------------------------
# corpus
# ---------------------------------------------------------------------------
VENDORS = {
    "V-201": {"name": "Brightpath Logistics Pvt Ltd", "gstin": "27AABCB4411K1Z3",
              "address": ["Gat 118, Chakan MIDC", "Pune 410501"],
              "bank": {"holder_name": "Brightpath Logistics Pvt Ltd",
                       "account_last4": "4417", "ifsc": "HDFC0001882"}},
    "V-202": {"name": "Caraway Stationers LLP", "gstin": "29AADCC7762M1Z8",
              "address": ["No 19, Hosur Road", "Bengaluru 560068"],
              "bank": {"holder_name": "Caraway Stationers LLP",
                       "account_last4": "2290", "ifsc": "ICIC0004410"}},
    "V-203": {"name": "Meridian Tooling Works", "gstin": "24AAECM3390P1Z1",
              "address": ["Shed 7, GIDC Vatva", "Ahmedabad 382445"],
              "bank": {"holder_name": "Meridian Tooling Works",
                       "account_last4": "7731", "ifsc": "AXIS0000912"}},
    "V-204": {"name": "Solstice Facility Services Pvt Ltd", "gstin": "07AAFCS5513R1Z6",
              "address": ["402 Rangoli Tower, Saket", "New Delhi 110017"],
              "bank": {"holder_name": "Solstice Facility Services Pvt Ltd",
                       "account_last4": "5521", "ifsc": "SBIN0012345"}},
}


def totals_separated(lines, rate=18.0):
    sub = round(sum(li["qty"] * li["unit_price"] for li in lines), 2)
    tax = round(sub * rate / 100.0, 2)
    return ([("Taxable value", sub), (f"GST @ {rate:g}%", tax)],
            round(sub + tax, 2))


def build():
    c = []

    # inv-01 .. inv-04: history, all clean and exact
    lines = [{"description": "Line haul Mumbai to Surat", "qty": 10, "uom": "TRIP", "unit_price": 5200.00}]
    t, tot = totals_separated(lines)
    c.append(("inv-01-brightpath.pdf", "V-201", "ledger", {
        "title": "TAX INVOICE", "total_label": "Total payable",
        "meta": [("Invoice No.", "BP-3301"), ("Invoice Date", "08/03/2026"), ("Purchase Order", "PO-7781")],
        "lines": lines, "totals": t, "total": tot}))

    lines = [{"description": "Lever arch files 70mm", "qty": 80, "uom": "EA", "unit_price": 185.00}]
    t, tot = totals_separated(lines)
    c.append(("inv-02-caraway.pdf", "V-202", "compact", {
        "title": "TAX INVOICE", "total_label": "Invoice total",
        "meta": [("Bill No.", "CW-8812"), ("Dated", "Mar 11 2026"), ("Order Ref", "PO-7835")],
        "lines": lines, "totals": t, "total": tot}))

    lines = [{"description": "Carbide drill bits 8mm", "qty": 50, "uom": "EA", "unit_price": 420.00}]
    t, tot = totals_separated(lines)
    c.append(("inv-03-meridian.pdf", "V-203", "slate", {
        "title": "INVOICE", "total_label": "Amount due",
        "meta": [("Document Number", "MT-4417"), ("Issued", "2026-03-14"), ("Customer Order Ref", "PO-7840")],
        "lines": lines, "totals": t, "total": tot}))

    lines = [{"description": "Monthly facility management February", "qty": 1, "uom": "MONTH", "unit_price": 88000.00}]
    t, tot = totals_separated(lines)
    c.append(("inv-04-solstice.pdf", "V-204", "plain", {
        "title": "SERVICE INVOICE", "total_label": "Grand total",
        "meta": [("Invoice Ref", "SF-2201"), ("Period Ending", "28/02/2026"), ("Order Ref", "PO-7820")],
        "lines": lines, "totals": t, "total": tot}))

    # --- EC-1: prices include GST, the PO was raised tax-exclusive ----------
    gross_unit = round(260.00 * 1.18, 2)          # 306.80
    lines = [{"description": "A4 copier paper 75gsm", "qty": 150, "uom": "REAM", "unit_price": gross_unit}]
    total = round(150 * gross_unit, 2)             # 46,020.00
    c.append(("inv-05-taxflip.pdf", "V-202", "compact", {
        "title": "TAX INVOICE", "total_label": "Invoice total",
        "meta": [("Bill No.", "CW-8871"), ("Dated", "Mar 24 2026"), ("Order Ref", "PO-7792")],
        "lines": lines,
        "totals": [("Line value (inclusive of GST @ 18%)", total)],
        "total": total,
        "note": "All prices quoted are inclusive of GST at 18%."}))

    # --- EC-2: no purchase-order reference anywhere -------------------------
    lines = [
        {"description": "CNC insert tooling set", "qty": 8, "uom": "SET", "unit_price": 7450.00},
        {"description": "Tool regrinding service", "qty": 20, "uom": "EA", "unit_price": 480.00},
    ]
    t, tot = totals_separated(lines)
    c.append(("inv-06-nopo.pdf", "V-203", "slate", {
        "title": "INVOICE", "total_label": "Amount due",
        "meta": [("Document Number", "MT-4462"), ("Issued", "2026-03-29")],
        "lines": lines, "totals": t, "total": tot}))

    # --- EC-3: clean invoice, different bank account ------------------------
    lines = [{"description": "Monthly facility management March", "qty": 1, "uom": "MONTH", "unit_price": 88000.00}]
    t, tot = totals_separated(lines)
    c.append(("inv-07-bankchange.pdf", "V-204", "plain", {
        "title": "SERVICE INVOICE", "total_label": "Grand total",
        "meta": [("Invoice Ref", "SF-2248"), ("Period Ending", "31/03/2026"), ("Order Ref", "PO-7815")],
        "lines": lines, "totals": t, "total": tot,
        "bank_override": {"holder_name": "Solstice Facility Services Pvt Ltd",
                          "account_last4": "9043", "ifsc": "YESB0000441"},
        "bank_note": "Please note our banking details have changed with effect from this invoice."}))

    # --- EC-4: two clean lines, one over price and over receipt -------------
    lines = [
        {"description": "Line haul Mumbai to Pune", "qty": 6, "uom": "TRIP", "unit_price": 4800.00},
        {"description": "Detention charges", "qty": 4, "uom": "HR", "unit_price": 650.00},
        {"description": "Pallet handling", "qty": 23, "uom": "EA", "unit_price": 338.00},
    ]
    t, tot = totals_separated(lines)
    c.append(("inv-08-overbill.pdf", "V-201", "ledger", {
        "title": "TAX INVOICE", "total_label": "Total payable",
        "meta": [("Invoice No.", "BP-3377"), ("Invoice Date", "03/04/2026"), ("Purchase Order", "PO-7826")],
        "lines": lines, "totals": t, "total": tot}))

    # --- spare: a scan, to show one path handles both -----------------------
    lines = [{"description": "Line haul Pune to Nagpur", "qty": 5, "uom": "TRIP", "unit_price": 6100.00}]
    t, tot = totals_separated(lines)
    c.append(("inv-09-scanned.pdf", "V-201", "ledger", {
        "title": "TAX INVOICE", "total_label": "Total payable",
        "meta": [("Invoice No.", "BP-3390"), ("Invoice Date", "06/04/2026"), ("Purchase Order", "PO-7846")],
        "lines": lines, "totals": t, "total": tot}))

    return c


def render(path, vendor_id, layout, inv):
    v = VENDORS[vendor_id]
    c = rl_canvas.Canvas(path, pagesize=A4)
    c.setTitle(os.path.basename(path))
    LAYOUTS[layout](c, v, inv)
    if inv.get("note"):
        c.setFont("Helvetica-Oblique", 8.5)
        c.setFillGray(0.3)
        c.drawString(18 * mm, 62 * mm, inv["note"])
        c.setFillGray(0)
    remittance(c, inv.get("bank_override") or v["bank"], inv.get("bank_note"))
    c.showPage()
    c.save()


def scannify(path):
    import fitz
    from PIL import Image, ImageFilter

    doc = fitz.open(path)
    pix = doc[0].get_pixmap(dpi=200)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()

    img = img.rotate(-1.1, expand=True, fillcolor=(255, 255, 255), resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(radius=0.35))
    random.seed(11)
    px, (w, h) = img.load(), img.size
    for _ in range(int(w * h * 0.003)):
        x, y = random.randrange(w), random.randrange(h)
        g = random.randint(150, 210)
        px[x, y] = (g, g, g)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=74)
    buf.seek(0)
    out = fitz.open()
    pg = out.new_page(width=595, height=842)
    pg.insert_image(fitz.Rect(0, 0, 595, 842), stream=buf.read())
    out.save(path, deflate=True)
    out.close()


def main():
    os.makedirs(OUT, exist_ok=True)
    corpus = build()
    for name, vid, layout, inv in corpus:
        path = os.path.join(OUT, name)
        render(path, vid, layout, inv)
        note = "text PDF"
        if name == "inv-09-scanned.pdf":
            scannify(path)
            note = "image-only scan, 200 dpi"
        print(f"  {name:<26} {os.path.getsize(path)/1024:6.1f} KB  {layout:<8} {note}")
    print(f"\n{len(corpus)} invoices written to {OUT}")


if __name__ == "__main__":
    sys.exit(main())
