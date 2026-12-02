"""
Phase 5 — the risk model.

Twelve named signals, each worth a fixed weight, summed into a score and
mapped to a policy band. The score never appears without its decomposition:
a finance team will not accept a number they cannot reconstruct, so every
signal carries the observation that raised it in plain English.

Duplicates sit outside the model. A confirmed duplicate is not a risk, it is a
stop. Mixing it into a weighted score would be a modelling error.
"""
from __future__ import annotations

import json
import os
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POLICY_PATH = os.path.join(ROOT, "config", "policy.json")

SIGNAL_TITLES = {
    "S01": "Mandatory field missing",
    "S02": "Low extraction confidence",
    "S03": "Vendor unresolved",
    "S04": "Vendor not approved",
    "S05": "Bank details differ from file",
    "S06": "Bank details recently changed",
    "S07": "No purchase order matched",
    "S08": "PO match inferred, not explicit",
    "S09": "Ambiguous PO candidates",
    "S10": "Line variance over tolerance",
    "S11": "Quantity exceeds goods received",
    "S12": "Value anomalous for this vendor",
}

QUEUES = {
    "ready_to_post": "Ready to post",
    "needs_review": "Needs review",
    "needs_vendor_response": "Needs vendor response",
    "blocked": "Blocked",
}


def load_policy() -> dict:
    try:
        with open(POLICY_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_policy(patch: dict) -> dict:
    cfg = load_policy()
    for key in ("weights", "bands", "tolerance", "fuzzy", "anomaly", "overrides"):
        if key in patch and isinstance(patch[key], dict):
            cfg.setdefault(key, {}).update(patch[key])
    for key in ("extraction_confidence_floor", "version"):
        if key in patch:
            cfg[key] = patch[key]
    with open(POLICY_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    return cfg


def _sig(code, weight, observed, explanation):
    return {"code": code, "title": SIGNAL_TITLES[code], "weight": int(weight),
            "observed": observed, "explanation": explanation}


def evaluate(ctx) -> list[dict]:
    """ctx carries everything phases 2-4 produced."""
    w = ctx.policy["weights"]
    out = []
    f = ctx.fields

    missing = [label for key, label in (("invoice_number", "invoice number"),
                                        ("invoice_date", "invoice date"),
                                        ("total", "invoice total"))
               if f[key]["value"] in (None, "")]
    if not (f["vendor_tax_id"]["value"] or f["vendor_name"]["value"]):
        missing.append("vendor identity")
    if missing:
        out.append(_sig("S01", w["S01"], ", ".join(missing),
                        "The invoice cannot be paid without " + ", ".join(missing)
                        + ". Nothing was guessed: each of these came back null because "
                          "there was no text on the document to quote."))

    floor = ctx.policy.get("extraction_confidence_floor", 0.75)
    if ctx.extraction_confidence < floor:
        out.append(_sig("S02", w["S02"], f"{ctx.extraction_confidence:.2f} < {floor}",
                        f"Lowest mandatory-field confidence is "
                        f"{ctx.extraction_confidence:.2f}, under the {floor} floor."))

    if not ctx.vendor:
        out.append(_sig("S03", w["S03"], "unresolved", ctx.vendor_match["why"]))
    elif ctx.vendor["status"] != "approved":
        out.append(_sig("S04", w["S04"], ctx.vendor["status"],
                        f"{ctx.vendor['legal_name']} is on file but its status is "
                        f"'{ctx.vendor['status']}', so it cannot be paid."))

    bank = ctx.bank
    if bank["status"] == "mismatch":
        out.append(_sig("S05", w["S05"], bank["why"],
                        "The remittance block does not match the account held on file: "
                        + bank["why"] + ". This is the signature of invoice-redirection "
                        "fraud and is invisible to any check that only looks at amounts."))
    elif bank.get("recently_changed"):
        out.append(_sig("S06", w["S06"], f"verified {bank.get('verified_on')}",
                        "The banking details on file were changed within the last 30 days."))

    if not ctx.po["po_number"]:
        out.append(_sig("S07", w["S07"], "none", ctx.po["why"]))
    elif ctx.po["by"] in ("inferred", "inferred_ambiguous", "learned_association"):
        out.append(_sig("S08", w["S08"], ctx.po["by"], ctx.po["why"]))
        if ctx.po["by"] == "inferred_ambiguous":
            out.append(_sig("S09", w["S09"], "two candidates within 5 points",
                            "More than one open purchase order fits this invoice equally "
                            "well, so the choice needs a human."))

    over_price = [r for r in ctx.recon if r.get("price_over")]
    over_qty = [r for r in ctx.recon if r.get("qty_over")]
    if over_price:
        out.append(_sig("S10", w["S10"],
                        f"{len(over_price)} line(s)",
                        "; ".join(f"Line {r['invoice_line_no']}: {r['note']}" for r in over_price)))
    if over_qty:
        out.append(_sig("S11", w["S11"], f"{len(over_qty)} line(s)",
                        "; ".join(f"Line {r['invoice_line_no']}: {r['note']}" for r in over_qty)))

    anomaly = ctx.policy.get("anomaly", {})
    if ctx.vendor and ctx.history_count >= anomaly.get("min_history", 3):
        total = f["total"]["value"]
        if total and ctx.history_avg and Decimal(str(total)) > Decimal(str(ctx.history_avg)) * Decimal(str(anomaly.get("multiple", 5.0))):
            out.append(_sig("S12", w["S12"], f"{total} vs avg {ctx.history_avg:.0f}",
                            f"This invoice is more than "
                            f"{anomaly.get('multiple', 5.0):g}x the vendor's 90-day average."))
    return out


def band_for(score: int, policy: dict) -> str:
    b = policy["bands"]
    if score < b["clear"]:
        return "clear"
    if score < b["light"]:
        return "light"
    if score < b["review"]:
        return "review"
    return "stop"


BAND_LABEL = {"clear": "Clear", "light": "Light", "review": "Review", "stop": "Stop"}


def route(ctx, signals: list[dict]) -> dict:
    """Score, band, queue, and the specific resolution the reviewer is offered."""
    policy = ctx.policy
    score = sum(s["weight"] for s in signals)
    band = band_for(score, policy)
    codes = {s["code"] for s in signals}
    reasons = []

    if ctx.duplicate_of:
        return {"score": score, "band": "stop", "queue": "blocked",
                "recommended_action": "block_duplicate", "recommended_lines": [],
                "reasons": [f"Invoice {ctx.fields['invoice_number']['value']} from this vendor "
                            f"was already processed as {ctx.duplicate_of}. A duplicate is a stop, "
                            f"not a risk, so it sits outside the score."],
                "headline": "Duplicate — already processed"}

    if "S05" in codes and policy["overrides"].get("bank_mismatch_blocks", True):
        return {"score": score, "band": "stop", "queue": "blocked",
                "recommended_action": "block_bank", "recommended_lines": [],
                "reasons": [next(s["explanation"] for s in signals if s["code"] == "S05"),
                            "Every other check on this invoice passed, which is exactly why "
                            "this control exists."],
                "headline": "Do not pay — remittance details changed"}

    if "S01" in codes:
        return {"score": score, "band": band, "queue": "needs_vendor_response",
                "recommended_action": "request_information", "recommended_lines": [],
                "reasons": [next(s["explanation"] for s in signals if s["code"] == "S01"),
                            "Matching and the remaining checks were still run, so the reviewer "
                            "can see this is a short fix rather than an investigation."],
                "headline": "Missing information"}

    if band == "stop":
        return {"score": score, "band": band, "queue": "blocked",
                "recommended_action": "block", "recommended_lines": [],
                "reasons": [s["explanation"] for s in signals],
                "headline": "Blocked on risk score"}

    clean = [r["invoice_line_no"] for r in ctx.recon
             if r.get("invoice_line_no") and not r.get("price_over")
             and not r.get("qty_over")
             and r.get("verdict") in ("ok", "variance_within_tolerance")]
    dirty = [r["invoice_line_no"] for r in ctx.recon
             if r.get("invoice_line_no") and (r.get("price_over") or r.get("qty_over"))]

    if band == "review":
        if clean and dirty:
            action, headline = "approve_lines", "Approve the clean lines, hold the rest"
            reasons = [f"Lines {', '.join(map(str, clean))} agree with the purchase order. "
                       f"Line{'s' if len(dirty) > 1 else ''} {', '.join(map(str, dirty))} "
                       f"do not.",
                       "Holding the whole invoice over one line is how AP teams end up with "
                       "angry vendors and late-payment fees."]
        elif ctx.po["by"] in ("inferred", "inferred_ambiguous"):
            action, headline = "confirm_po", "Confirm the inferred purchase order"
            reasons = [ctx.po["why"],
                       "The process has an opinion and shows its work; confirming it teaches "
                       "the association for next time."]
        else:
            action, headline = "review", "Needs a human"
            reasons = [s["explanation"] for s in signals]
        return {"score": score, "band": band, "queue": "needs_review",
                "recommended_action": action, "recommended_lines": clean,
                "reasons": reasons, "headline": headline}

    if ctx.vendor and ctx.vendor["status"] != "approved" and \
            policy["overrides"].get("unapproved_vendor_never_posts", True):
        return {"score": score, "band": band, "queue": "needs_review",
                "recommended_action": "review", "recommended_lines": [],
                "reasons": ["An unapproved vendor never reaches Ready to post, whatever the "
                            "score."],
                "headline": "Vendor not approved"}

    headline = "Ready to post" if band == "clear" else "Ready to post, flagged"
    reasons = ([s["explanation"] for s in signals]
               or ["Every signal is clear: the vendor, the purchase order, the bank details "
                   "and every line agree."])
    return {"score": score, "band": band, "queue": "ready_to_post",
            "recommended_action": "post", "recommended_lines":
                [r["invoice_line_no"] for r in ctx.recon if r.get("invoice_line_no")],
            "reasons": reasons, "headline": headline}
