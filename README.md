# AP Workbench — a queue that drains

**Zamp AI Solutions Analyst case study · Problem Statement 1 (Finance / AP) · Submission B**

AP Workbench treats invoice processing as a **queue**, not a pipeline. Invoices
arrive, a machine phase scores each one against a policy, and anything the
policy will not clear on its own lands in a reviewer's work queue with the
document, the evidence and a recommended action already attached. The
reviewer's job shrinks from *investigate* to *confirm or correct*.

The central screen is the invoice itself. Every extracted value is drawn as a
highlighted box over the ink it came from, so nobody has to ask where a number
came from. Click a field and it lights up on the page; click the page and the
field scrolls into view.

---

## Run it

**Windows**

```
run.bat
```

**macOS / Linux**

```
./run.sh
```

Then open <http://127.0.0.1:8000>.

The script makes a virtual environment, installs dependencies, generates the
nine test invoices on first run, and starts Flask. First run takes a few
minutes because the OCR model downloads; after that it starts in seconds.

By hand:

```
python -m venv .venv
.venv\Scripts\activate              # or: source .venv/bin/activate
pip install -r requirements.txt
python tools/generate_invoices.py
python app.py
```

Python 3.10+. No database server, no API key, no system packages. OCR is
`rapidocr-onnxruntime`, which pip-installs with its own model, so there is no
Tesseract binary to chase.

### Checking it without the browser

```
python tools/run_corpus.py
```

Resets the database, runs all nine invoices, asserts the queue each lands in,
then asserts that posting two of three lines on the over-billed invoice
produces two posting records, and that re-submitting an already-processed
invoice is blocked.

---

## The demo, in order

Run them from the board in this sequence.

| # | Sample | What it shows | Lands in |
|---|---|---|---|
| 1–4 | The four history invoices | Clean exact matches; builds the board so it looks like a month of work | Ready to post |
| 5 | Tax-inclusive prices | **EC-1** — 18% above the PO on its face, and completely correct | Ready to post |
| 6 | No PO reference | **EC-2** — the process infers the PO and shows the rejected candidate | Needs review |
| 7 | Bank details changed | **EC-3** — everything checks out and the answer is still *do not pay* | Blocked |
| 8 | One line over | **EC-4** — approve two lines, hold the third, draft the vendor query | Needs review |

A scanned image is kept in reserve to show that one code path handles both
digital and scanned documents.

**Reset demo** on the board clears every document and restores the purchase
orders to their opening balances.

---

## The four edge cases

Each was chosen because the *naive* automation gets it confidently wrong,
which is a stronger thing to demonstrate than a case where it simply fails.

### EC-1 · Tax embedded on the invoice, excluded on the PO

`inv-05-taxflip.pdf` quotes unit prices inclusive of 18% GST. PO-7792 was
raised tax-exclusive. On its face the invoice is 18% over the PO and every
line looks overcharged.

Phase 4 tests the tax posture first: the line values sum to the stated
**total** rather than to a taxable value, so the posture is `embedded`. Both
sides are restated tax-exclusive at the PO line's own rate, and every line then
matches to the paisa. Score 0.

Open the Reconciliation tab and the posture is stated in one line above the
table. Without that step the process rejects a valid invoice and starts an
argument with a vendor over nothing.

### EC-2 · No purchase-order reference anywhere

`inv-06-nopo.pdf` is clean, legible and correct, and carries no PO number. The
vendor has two open POs.

Candidate scoring runs over both — 60% weight on how closely the remaining
balance matches, 40% on line-description similarity. The winner scores far
ahead of the runner-up, so this is an inference rather than an ambiguity.

The process does **not** post it silently. `S08` fires at weight 40, which puts
it in Needs review with the recommendation *confirm the inferred purchase
order*. Both candidates are listed with their scores, the loser included — a
reviewer needs to see what was rejected to trust what was chosen. Confirming
writes a vendor-level hint, so the next invoice matching that description
pattern associates automatically.

### EC-3 · Bank details changed since the last invoice

`inv-07-bankchange.pdf` is identical in substance to an invoice already paid
from the same vendor. The PO matches, the line reconciles exactly, extraction
confidence is 0.96. A totals-and-lines automation pays it and the money goes
to an attacker.

The bank check compares the remittance block to the account on the vendor
record, finds account 9043 against 5521 on file, raises `S05` at weight 70, and
the hard override forces **Blocked** whatever the rest of the score says.

Two details worth pointing at in the demo:

- The blocked record carries a *specific* instruction: verify by phone using
  the number held in the vendor master, **not** a number printed on the
  invoice.
- The drafted alert is addressed **internally**, to the buyer. A process that
  emails the vendor to ask "did you change your bank account?" has emailed the
  attacker. The Risk tab labels the message audience for exactly this reason.

### EC-4 · One line of three over price and over receipt

`inv-08-overbill.pdf` bills two lines exactly and a third at a 9% price
increase for 23 units against 20 received.

Those are two independent problems, and the model treats them as two: `S10`
(30) for the price variance and `S11` (35) for the quantity. 65 lands in the
Review band. Collapsing them into a single verdict would have hidden half the
risk — an earlier version of this build did exactly that and scored it 35.

The workbench then offers **partial approval**. Lines 1 and 2 are pre-ticked
from `recommended_lines`; the action button reads *Approve 2 of 3 lines*.
Submitting writes two records — an approved posting for ₹31,400 and a disputed
record for ₹7,774 — updates the PO quantities for the approved lines only, and
drafts a vendor query quoting the agreed unit price and the received quantity
against what was billed.

Line 3 is drawn in red **on the invoice itself**, which explains the case
faster than any amount of text.

---

## How it works

### Six phases

| # | Phase | What it does |
|---|---|---|
| 1 | Intake | Hash, store, create the row synchronously, detect a byte-identical duplicate |
| 2 | Document understanding | Rasterise pages for the viewer; words with normalised boxes from the text layer or OCR; label-anchored extraction |
| 3 | Enrichment | Vendor resolution, bank check, logical duplicate check, tax posture, PO candidates |
| 4 | Reconciliation | Line-by-line, both sides restated tax-exclusive |
| 5 | Score and route | Twelve signals → score → band → queue → a specific recommended action |
| 6 | Human resolution | Confirm, correct a field, choose a different PO, approve selected lines, block |

Phases 1–5 run in a worker thread; the UI polls `/progress`, which reads the
append-only `actions` table. Phases 3–5 re-run in under a second when a
reviewer corrects a field, which is what makes correction feel like editing
rather than resubmitting.

### Bounding boxes are the point

For a digital PDF, word boxes come from the text layer. For a scan, they come
from OCR. Either way they are normalised to the page, so the overlay is just
a percentage-positioned div over the page image.

Rows are reconstructed by grouping words on `y − slope · x`. Skew is only
estimated for scanned pages: a text layer has no skew, and regressing y on x
over a page whose left column is text and whose right column is numbers
invents one and tears the rows apart. That was a real bug during the build and
it is worth knowing why the flag exists.

### Label-anchored extraction

Every field is found by locating its label and capturing the value that
follows, not by scanning a row for anything that looks like a value. Three of
the four layouts put several labelled values on one physical row, and the
remittance block must never be read as an amount.

Totals are matched only at the **start** of a row. That single rule is what
stops `Line value (inclusive of GST @ 18%)` on the EC-1 invoice from being
read as a tax amount.

Each field carries the literal text it was read from, and `verify()` drops
anything whose quote is not actually in the document. Catching a hallucinated
value belongs in code, not in a model's good behaviour.

### Why a weighted score rather than a rule table

An invoice with an inferred PO match (40), a small line variance just over
tolerance (30) and an anomalous value (20) trips no single rule that would stop
a payment on its own. Together it scores 90 and stops. Three weak anomalies on
one document is itself the anomaly.

The honest counter-argument — weighted scores are harder to explain than rules,
and finance teams distrust what they cannot reconstruct — is handled by never
showing the number alone. The Risk tab renders the score as a stacked bar of
contributing signals, each with the observation that raised it in plain
English.

Two hard overrides sit above the bands, and both are fraud controls rather than
quality controls:

- A bank-detail mismatch blocks, whatever the score.
- An unapproved vendor never reaches Ready to post.

A confirmed duplicate sits outside the model entirely. It is not a risk, it is
a stop — and the database enforces it with a partial unique index on
`(vendor_id, invoice_number)` where the queue is not `blocked`, so no code path
can post one.

### Policy is data

<http://127.0.0.1:8000/policy> edits the twelve weights, the three band
thresholds and the two overrides. Drag a band threshold and the strip
underneath re-colours live, showing where every document processed so far would
have landed. That turns policy tuning from guesswork into a decision with a
number attached.

Documents keep the policy version they were decided under. Silently re-scoring
history when a slider moves would destroy the audit trail.

---

## Project layout

```
app.py                  Flask entrypoint
core/
  store.py              SQLite schema, seeding, append-only action log
  document.py           page rasterisation, word boxes, OCR, row grouping
  extract.py            label-anchored extraction and box resolution
  reconcile.py          vendor, bank, tax posture, PO candidates, line verdicts
  scoring.py            the twelve signals, bands and routing
  jobs.py               the six phases and the human resolutions
  api.py                Flask routes and the message composer
web/                    three pages, one stylesheet, no build step
seed/                   vendors.json and purchase_orders.json
samples/                the nine generated invoices
tools/
  generate_invoices.py  four layout families plus a scan
  run_corpus.py         headless regression including partial approval
config/policy.json      weights, bands, overrides, tolerances
storage/                SQLite, stored PDFs, rendered page images
```

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/documents` | Upload; returns `{document_id}` immediately |
| `GET` | `/api/documents/{id}/progress` | Phase-by-phase progress, read from the action log |
| `GET` | `/api/documents/{id}` | Full record: fields with boxes, lines, reconciliation, signals, candidates, audit, drafted message |
| `GET` | `/api/documents/{id}/page/{n}` | Rendered page image |
| `PATCH` | `/api/documents/{id}/fields` | Correct a field; phases 3–5 re-run |
| `POST` | `/api/documents/{id}/po` | Choose a different candidate and learn the association |
| `POST` | `/api/documents/{id}/approve` | Body carries approved line numbers; empty means all |
| `POST` | `/api/documents/{id}/block` | Reason required |
| `GET` | `/api/metrics` | Board metrics and exception analytics |
| `GET` `PUT` | `/api/policy` | Read and write the policy |
| `POST` | `/api/policy/preview` | Band preview over documents already processed |
| `POST` | `/api/demo/reset` | Reset to the seeded state |

---

## Assumptions

| Assumption | If it is wrong |
|---|---|
| The vendor master holds current bank details | The fraud signal inverts into noise; needs a verification workflow first |
| Goods receipts exist on PO lines | Fall back to a two-way match; `S11` becomes unavailable |
| One reviewer, no segregation of duties | Needs roles and per-role approval limits |
| A single tax rate per line | Needs a per-component tax breakdown in reconciliation |
| Invoice currency equals PO currency | An FX signal plus a rate source and a date convention |
| Boxes are reliable enough to anchor the UI | Verified before anything else was built; fallback is a side-by-side layout |

## Deliberately not built

- **No real email send.** Messages are drafted and previewed. The templating
  and the audience routing — which is the part with judgment in it — are done.
- **No ERP posting.** Postings are written to a table in an importable shape.
- **No learning loop active.** Corrections are captured in a `corrections`
  table and nothing reads them yet. The PO association hint is the one small
  exception, and it works.
- **Multi-invoice PDF splitting designed, not built.** The schema carries
  `parent_document_id`; the splitter does not exist.
- **Weights are hand-set, not fitted.** With no labelled history there is
  nothing to fit them against, which is why the policy screen exists.

## What comes next

1. **Close the learning loop.** The `corrections` table already collects
   field-level model-versus-human pairs. First use: per-vendor extraction
   hints. Second: fitted signal weights once a few hundred decisions exist.
2. **Vendor self-service.** The query emails become a link where the vendor
   supplies the missing field directly, removing the slowest step in the whole
   process — waiting for a reply to an email.
3. **Approval hierarchy** with per-role limits and delegation.
4. **Duplicate check at intake,** before extraction, so a document that will be
   blocked anyway never costs a vision call.
5. **Contract and rate-card checking,** extending reconciliation past the PO to
   the underlying agreement, which is where the next tranche of recovered money
   actually is.
