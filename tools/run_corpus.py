"""
Headless regression over the AP Workbench corpus.

    python tools/run_corpus.py          # seed four, then the four edge cases
    python tools/run_corpus.py -v       # print each phase

Asserts the queue each invoice lands in, and for the partial-approval case
asserts that posting two of three lines produces two posting records.
"""
from __future__ import annotations

import os
import sys
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import jobs, store  # noqa: E402

PLAN = [
    ("inv-01-brightpath.pdf", "ready_to_post", "history, exact match"),
    ("inv-02-caraway.pdf", "ready_to_post", "history, exact match"),
    ("inv-03-meridian.pdf", "ready_to_post", "history, exact match"),
    ("inv-04-solstice.pdf", "ready_to_post", "history, correct bank details"),
    ("inv-05-taxflip.pdf", "ready_to_post", "EC-1 prices include GST, PO is tax-exclusive"),
    ("inv-06-nopo.pdf", "needs_review", "EC-2 no PO reference anywhere"),
    ("inv-07-bankchange.pdf", "blocked", "EC-3 remittance account changed"),
    ("inv-08-overbill.pdf", "needs_review", "EC-4 one line over price and over receipt"),
    ("inv-09-scanned.pdf", "ready_to_post", "spare: image-only scan"),
]


def main():
    verbose = "-v" in sys.argv
    store.init(reset=True)
    print(f"Running {len(PLAN)} invoice(s) against a freshly seeded database.\n")

    failures = 0
    results = {}
    for name, expected, why in PLAN:
        src = os.path.join(store.SAMPLES, name)
        if not os.path.exists(src):
            raise SystemExit(f"missing {name} — run tools/generate_invoices.py first")
        ctx = jobs.start(src, name, source="corpus")
        doc = store.q1("SELECT * FROM documents WHERE id = ?", (ctx.doc_id,))
        got = doc["queue"]
        results[name] = ctx
        ok = got == expected
        failures += 0 if ok else 1
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<24} {got:<24} "
              f"score {str(doc['risk_score']):>3}  {why}")
        if verbose:
            for a in store.q("SELECT action, payload FROM actions WHERE document_id = ? "
                             "AND action LIKE 'phase_%' ORDER BY id", (ctx.doc_id,)):
                import json
                p = json.loads(a["payload"] or "{}")
                print(f"        {a['action']:<20} {p.get('ms', 0):>6}ms  {p.get('summary', '')}")
        if not ok:
            for s in store.q("SELECT code, weight, explanation FROM signals "
                             "WHERE document_id = ?", (ctx.doc_id,)):
                print(f"        {s['code']} ({s['weight']}): {s['explanation'][:110]}")
        if verbose:
            print()

    # --- EC-4: partial approval must produce two posting records -----------
    print("\nPartial approval check on inv-08-overbill.pdf")
    doc_id = results["inv-08-overbill.pdf"].doc_id
    doc = store.q1("SELECT recommended_action, recommended_lines FROM documents WHERE id=?",
                   (doc_id,))
    import json
    rec_lines = json.loads(doc["recommended_lines"] or "[]")
    print(f"  recommended action : {doc['recommended_action']}")
    print(f"  recommended lines  : {rec_lines}")
    out = jobs.post(doc_id, rec_lines)
    print(f"  posted             : {out['amount_approved']} across {len(out['approved'])} line(s)")
    print(f"  disputed           : {out['amount_disputed']} across {len(out['disputed'])} line(s)")
    if doc["recommended_action"] != "approve_lines" or len(out["disputed"]) != 1:
        print("  [FAIL] expected two clean lines approved and one disputed")
        failures += 1
    else:
        print("  [PASS] two records written from one invoice")

    # --- duplicate: re-running a posted invoice must be blocked -----------
    print("\nDuplicate check: re-submitting inv-02-caraway.pdf")
    ctx = jobs.start(os.path.join(store.SAMPLES, "inv-02-caraway.pdf"),
                     "inv-02-caraway-resent.pdf", source="corpus")
    d = store.q1("SELECT queue, recommended_action FROM documents WHERE id=?", (ctx.doc_id,))
    ok = d["queue"] == "blocked"
    failures += 0 if ok else 1
    print(f"  [{'PASS' if ok else 'FAIL'}] queue={d['queue']} action={d['recommended_action']}")

    print()
    if failures:
        print(f"{failures} check(s) failed.")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
