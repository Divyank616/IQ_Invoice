"""
Phase 2 — document understanding.

One path for every document. Pages are rasterised for the viewer, and words
come back with normalised bounding boxes from either the PDF text layer or
OCR. Those boxes are what the whole workbench UI rests on: a value the
reviewer can see highlighted on the page is a value they can trust without
asking where it came from.
"""
from __future__ import annotations

import os
import warnings

warnings.filterwarnings("ignore")

VIEW_DPI = 110          # what the reviewer looks at
OCR_DPI = 300           # what the OCR engine reads


def render_pages(pdf_path: str, out_dir: str, doc_id: str) -> list[dict]:
    """Rasterise each page to a PNG for the document viewer."""
    import fitz
    os.makedirs(out_dir, exist_ok=True)
    pages = []
    doc = fitz.open(pdf_path)
    for i, page in enumerate(doc, start=1):
        pix = page.get_pixmap(dpi=VIEW_DPI)
        name = f"{doc_id}_p{i}.png"
        pix.save(os.path.join(out_dir, name))
        pages.append({"page": i, "file": name,
                      "width": pix.width, "height": pix.height})
    doc.close()
    return pages


def _text_words(pdf_path: str) -> tuple[list[dict], int, float]:
    """Words with normalised boxes from the PDF text layer."""
    import pdfplumber
    words, chars = [], 0
    with pdfplumber.open(pdf_path) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            pw, ph = float(page.width), float(page.height)
            for w in page.extract_words(use_text_flow=False, keep_blank_chars=False):
                chars += len(w["text"])
                words.append({
                    "text": w["text"], "page": pno,
                    "x0": float(w["x0"]) / pw, "x1": float(w["x1"]) / pw,
                    "y0": float(w["top"]) / ph, "y1": float(w["bottom"]) / ph,
                })
    return words, chars, 1.0


def _measure_slope(boxes) -> float:
    import math
    slopes = []
    for b in boxes:
        (x0, y0), (x1, y1) = b[0], b[1]
        if abs(x1 - x0) < 20:
            continue
        ang = math.atan2(y1 - y0, x1 - x0)
        if abs(ang) < math.radians(20):
            slopes.append(math.tan(ang))
    if not slopes:
        return 0.0
    slopes.sort()
    return slopes[len(slopes) // 2]


def _ocr_words(pdf_path: str) -> tuple[list[dict], int, float]:
    """Words with normalised boxes from OCR, for documents with no text layer."""
    import fitz
    import numpy as np
    from PIL import Image

    doc = fitz.open(pdf_path)
    images = []
    for page in doc:
        pix = page.get_pixmap(dpi=OCR_DPI)
        images.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    doc.close()

    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise RuntimeError(
            "This document has no text layer and no OCR engine is installed. "
            "Install one with: pip install rapidocr-onnxruntime") from exc

    engine = RapidOCR()
    words, confs, chars = [], [], 0
    for pno, img in enumerate(images, start=1):
        res, _ = engine(np.array(img))
        if not res:
            continue
        pw, ph = img.size
        for box, text, conf in res:
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            words.append({
                "text": text, "page": pno,
                "x0": min(xs) / pw, "x1": max(xs) / pw,
                "y0": min(ys) / ph, "y1": max(ys) / ph,
            })
            confs.append(float(conf))
            chars += len(text)
    mean = (sum(confs) / len(confs)) if confs else 0.0
    return words, chars, mean


def words_to_lines(words: list[dict], estimate_slope: bool = False) -> list[dict]:
    """
    Group words into visual rows, correcting for page skew by grouping on
    ``y - slope * x`` rather than on y alone. Returns rows carrying both the
    joined text and the words that made it, so a value found in a row can be
    traced back to a box on the page.

    Skew is only estimated for scanned pages. A PDF text layer has no skew, and
    regressing y on x over a page whose left column is text and right column is
    numbers invents one, which tears rows apart.
    """
    if not words:
        return []
    import math
    # estimate slope from word rows: pair up words with similar size
    heights = sorted(w["y1"] - w["y0"] for w in words)
    mh = heights[len(heights) // 2] or 0.01

    rows: list[dict] = []
    for page in sorted({w["page"] for w in words}):
        page_words = sorted((w for w in words if w["page"] == page),
                            key=lambda w: (w["y0"], w["x0"]))
        slope = 0.0
        # rough skew estimate: regress y against x over the whole page
        n = len(page_words)
        if estimate_slope and n > 8:
            mx = sum(w["x0"] for w in page_words) / n
            my = sum(w["y0"] for w in page_words) / n
            num = sum((w["x0"] - mx) * (w["y0"] - my) for w in page_words)
            den = sum((w["x0"] - mx) ** 2 for w in page_words) or 1e-9
            cand = num / den
            if abs(cand) < math.tan(math.radians(6)):
                slope = cand

        buckets: list[list[dict]] = []
        anchor = None
        for w in sorted(page_words, key=lambda w: w["y0"] - slope * w["x0"]):
            k = w["y0"] - slope * w["x0"]
            if anchor is None or abs(k - anchor) > mh * 0.65:
                buckets.append([w])
                anchor = k
            else:
                buckets[-1].append(w)
                anchor = sum(x["y0"] - slope * x["x0"] for x in buckets[-1]) / len(buckets[-1])

        for b in buckets:
            b.sort(key=lambda w: w["x0"])
            rows.append({
                "page": page,
                "text": " ".join(w["text"] for w in b),
                "words": b,
                "y0": min(w["y0"] for w in b),
                "y1": max(w["y1"] for w in b),
            })
    return rows


def read(pdf_path: str) -> dict:
    """
    Returns everything later phases need: doc type, words with boxes, visual
    rows, and the OCR confidence when OCR was used.
    """
    words, chars, mean_conf = _text_words(pdf_path)
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        page_count = len(pdf.pages)

    doc_type = "digital"
    ocr_conf = None
    if chars < 60 * page_count:
        doc_type = "scanned"
        words, chars, mean_conf = _ocr_words(pdf_path)
        ocr_conf = round(mean_conf * 100, 1)

    return {
        "doc_type": doc_type,
        "page_count": page_count,
        "words": words,
        "rows": words_to_lines(words, estimate_slope=(doc_type == "scanned")),
        "chars": chars,
        "ocr_confidence": ocr_conf,
    }


def locate(rows: list[dict], needle: str, page_hint: int | None = None):
    """
    Find the smallest run of words whose joined text contains `needle`, and
    return its normalised bounding box. This is what turns an extracted value
    into a highlight the reviewer can see on the page.
    """
    if not needle:
        return None
    target = "".join(str(needle).split()).upper()
    if not target:
        return None

    for row in rows:
        if page_hint and row["page"] != page_hint:
            continue
        ws = row["words"]
        squashed = ["".join(w["text"].split()).upper() for w in ws]
        for i in range(len(ws)):
            acc = ""
            for j in range(i, min(i + 8, len(ws))):
                acc += squashed[j]
                if target in acc:
                    run = ws[i:j + 1]
                    return {
                        "page": row["page"],
                        "x0": min(w["x0"] for w in run),
                        "x1": max(w["x1"] for w in run),
                        "y0": min(w["y0"] for w in run),
                        "y1": max(w["y1"] for w in run),
                    }
                if len(acc) > len(target) + 24:
                    break
    return None


def row_box(row: dict) -> dict:
    return {"page": row["page"],
            "x0": min(w["x0"] for w in row["words"]),
            "x1": max(w["x1"] for w in row["words"]),
            "y0": row["y0"], "y1": row["y1"]}
