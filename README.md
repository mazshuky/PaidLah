# PaidLah

Paid event sign-up management for Malaysian university club committees.

Members sign up via a shareable link and upload their DuitNow receipt
screenshot. The app reads the receipt with OCR, auto-matches the amount,
and flags each sign-up as **Paid**, **Mismatch** (wrong amount or duplicate
receipt), or **Pending** (no receipt) — so the treasurer no longer manually
matches WhatsApp screenshots to names.

**Live demo:** https://paidlah-six.vercel.app (data is ephemeral on the
serverless deploy — see [Deploy to Vercel](#deploy-to-vercel)).

## Workflow at a glance

![PaidLah schematic workflow](docs/workflow.png)

Two lanes, no logins for members:

- **Member**: opens the shared sign-up link (`/s/<code>`), enters name /
  matric / phone and uploads their DuitNow receipt screenshot.
- **The engine**: OCR reads the receipt (amount, date, reference, recipient,
  account), then fraud checks run — duplicate images, duplicate reference
  numbers, edited screenshots (perceptual hash), wrong recipient, stale
  dates — and the amount is compared to the fee. Every sign-up lands in one
  of four states: **Paid** (amount matches), **Partial** (underpaid — the
  member re-uploads), **Mismatch** (flagged for the committee), or
  **Overpaid** (refund due).
- **Committee**: unlocks the dashboard with the event's 4-digit passcode,
  reviews statuses with receipt previews and one-tap approve/reject, marks
  refunds, then pulls the auto-generated financial report and the attendee
  CSV.

`sign-up → OCR receipt → auto-match → verify → report`

(Regenerate the diagram with `python make_diagram.py`.)

## Quick start

```bash
pip install -r requirements.txt   # or: pip install flask rapidocr-onnxruntime pillow segno
python app.py
```

Then open **http://127.0.0.1:5000** in your browser. Local uploads accept
images up to 8 MB; on the Vercel deploy the cap is 4 MB.

## How to run an event

1. **Create event** (`/create`): name, date, start time, venue, fee (RM),
   a 4-digit committee passcode, and optionally your DuitNow QR image.
2. The dashboard opens. **Share the sign-up link** (or the generated QR
   code) with members — WhatsApp it to the club group.
3. Members enter name, matric no., phone and upload their receipt
   screenshot. No login needed.
4. Watch sign-ups come in on the dashboard: status badges, stats
   (paid / pending / total RM collected), receipt preview, one-tap
   approve/reject.
5. **Export CSV** for your attendee list.
6. Open the **Financial report** (dashboard → Financial report) for the
   auto-generated summary: net collected, total collected, total refunded,
   unconfirmed amounts, expected total, a status breakdown with receipt-app
   counts, and a full per-person payment ledger. Use **Print / Save as PDF**
   to hand the treasurer a clean paper trail — the print layout strips the
   app chrome automatically.

## The auto-matcher

For each uploaded receipt the app:

- OCRs the image (RapidOCR, runs locally, no internet needed) and extracts
  amount, date/time, reference number, recipient name, account number, and
  which app produced the receipt (Maybank2u, CIMB, TNG eWallet, DuitNow,
  RHB, RytBank, Boost, GrabPay, ShopeePay).
- Compares the amount to the event fee → **Paid** if it matches, **Partial**
  (underpaid) or **Overpaid** otherwise, with the difference spelled out.
- Detects duplicates by exact image hash **and** reference number — if two
  people submit the same transfer, the second is flagged **Mismatch** and
  the note names the original submitter.
- Detects edited or re-used screenshots with perceptual hashing (dHash):
  a photoshopped or re-saved copy of someone's receipt still hashes close
  to the original, even with different file bytes.
- If you set an *expected recipient* when creating the event, receipts paid
  to any other name or account number are flagged with the mismatch shown.
- Receipts dated long before the event was created (90+ days) are flagged
  as possibly re-used.
- Receipts that OCR can't confidently read → **Mismatch** so a human checks
  it (committee can still approve with one tap).

### Partial payments & refunds

- Someone pays RM 15 instead of RM 20 → their status page shows **Partial**
  with "short RM 5.00" and an upload form to submit the corrected receipt;
  re-uploading re-runs all checks automatically.
- Overpaid (e.g. RM 25 for a RM 20 event) → the dashboard shows a **Refund**
  button; marking a refund records the amount and time, the member's page
  shows "Your payment of RM 25.00 has been refunded", and the dashboard
  tracks the total refunded alongside total collected.

Committee decisions (approve/reject/refund) always stick; auto-matching
only re-evaluates sign-ups the committee hasn't decided on yet.

## Security model (MVP)

- Members need no login; each sign-up gets a secret token URL for its
  status page — don't lose it.
- Committee functions sit behind a per-event 4-digit passcode (stored in a
   session cookie).
- Receipts are served from the `uploads/` directory with path traversal
  blocked.
- Deleting an event (Settings → Delete event) requires typing the event code
  to confirm, then removes all sign-ups, receipts, and the QR image.

This is intentionally simple for club use — don't run sensitive data
through it. `PAIDLAH_SECRET` (set as a Vercel env var on the deploy; a
key file locally otherwise) keeps committee sessions alive across
restarts and cold-starts — without it, every restart invalidates the
passcode login.

## Project layout

| File | Purpose |
|---|---|
| `app.py` | Flask app: routes, DB, auto-match classifier |
| `ocr.py` | OCR + receipt field extraction, image hashing |
| `translations.py` | English / Bahasa Melayu UI strings |
| `templates/` | Mobile-first pages (Jinja2) |
| `static/` | Stylesheet, pixel logo, favicons |
| `tests.py` | Unit tests: parsing, fraud checks, matching (59 tests) |
| `e2e.py` | End-to-end tests through real OCR (24 tests) |
| `docs/workflow.png` | Schematic workflow diagram |
| `make_diagram.py` | Regenerates `docs/workflow.png` |
| `api/` | Vercel serverless bundle: WSGI entry (`api/index.py`), bundled copies of the app, OCR models, and the vendored `rapidocr_onnxruntime` package |
| `vercel.json` / `.vercelignore` | Deploy configuration and deploy exclusions |
| `requirements.txt` | Dependencies (headless opencv for serverless) |

## Deploy to Vercel

```bash
npx vercel deploy --prod
```

Live at **https://paidlah-six.vercel.app**. The whole app runs as one
serverless Python function (`api/`) — templates, static assets, the OCR
models, and the `rapidocr_onnxruntime` package are bundled with it.

**Persistence via Turso (libSQL):** the deploy stores events and
sign-ups in a hosted [Turso](https://turso.tech) database (open-source
SQLite fork, free tier, no credit card) — data survives cold-starts.
Set `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` environment variables to
enable it; without them the app falls back to local SQLite (`paidlah.db`).
Locally, run with SQLite — it's faster and needs nothing.

**Serverless notes:**

- Receipt images are stored as BLOBs in Turso too (`receipt_blobs`
  table, ~50–200 KB each after the 1600px JPEG downscale) and served
  from `/uploads/<name>` — they survive cold-starts just like the
  metadata. Deleting an event or re-uploading a receipt removes the
  blobs. Free-tier headroom: ~9 GB ≈ tens of thousands of receipts.
- Receipt uploads are capped at 4 MB (Vercel's request-body limit is
  4.5 MB); most phone screenshots compress well below that after the
  app downscales them to 1600px JPEG.
- `requirements.txt` vendors rapidocr's dependencies with
  `opencv-python-headless` (the GUI flavor needs `libxcb`, absent on
  Vercel) — the package itself is bundled in `api/` so its non-headless
  dependency never gets installed. `turso_serverless` (pure Python,
  DB-API over HTTPS) provides the hosted-DB driver.

`app.py` honours `PAIDLAH_DB`, `PAIDLAH_UPLOADS` and `PAIDLAH_MAX_UPLOAD`
environment variables, which `api/index.py` sets for serverless paths.

## Tests

```bash
python tests.py   # unit tests, fast
python e2e.py     # full flow with real OCR on rendered receipt images
```

## Notes

- Receipt images are downscaled to max 1600px wide and re-saved as JPEG
  (max upload 8 MB locally). OCR handles Maybank2u, CIMB, TNG eWallet,
  DuitNow, RHB, RytBank, Boost, GrabPay and ShopeePay style receipts in
  English and Malay.
- UI language toggles EN ⇄ BM via the button in the header (`?lang=`).
- Data lives in `paidlah.db` (SQLite); images in `uploads/`. Both paths are
  overridable with `PAIDLAH_DB` / `PAIDLAH_UPLOADS`.
- Event settings (rename, passcode, delete) live behind
  Dashboard → Settings.
