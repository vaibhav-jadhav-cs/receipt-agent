# One-Tap Outputs

Group receipts into a **Batch** (either from `@ReceiptAgentBot` on Telegram or on the **Batches** page in the web app) and produce one of three ready-to-use outputs:

1. **CA-Ready GST Pack** (`POST /batches/{batchId}/outputs/gst-pack`)
   - Scopes the async `accountant_pack` job to the batch's receipts.
   - Includes a summary sheet, GST breakup (CGST/SGST/IGST by rate), vendor GSTIN list with format validity flags, an **ITC Eligibility (Heuristic — for CA Review)** column, missing-GSTIN warnings, a **Needs Attention** list at the top, and predictably named original receipt files inside the ZIP.
   - Never claims legal or tax accuracy; always labeled for CA review.

2. **Employee Reimbursement Summary** (`POST /batches/{batchId}/outputs/reimbursement`)
   - Groups bills by category and by day.
   - Flags potentially non-reimbursable items using configurable keyword rules (e.g., `alcohol`, `liquor`, `tobacco`, `personal`).
   - Supports optional employee name, purpose, trip dates, and per-diem comparison.
   - Generates a formula-injection-safe `.xlsx` claim sheet stored in S3 and returned via a short-lived presigned URL.

3. **Roommate / Trip Split** (`POST /batches/{batchId}/split/parse` + `PUT /batches/{batchId}/split`)
   - Parses instructions like `"split with Rahul and Priya"` or `"Aman 50, rest equal"` into a strict schema.
   - Computes exact `Decimal` shares in code with deterministic paise remainder distribution so shares always sum to the included total.
   - Supports per-bill exclusions, minimum-transfer debt simplification, and shareable summary + UPI deep-link text.

## Telegram Flow (Graceful Degradation)
- When `EnableTelegram=true`: send `/batch` (or forward a photo/album after a 90s quiet window), then send `/done` to receive the progress summary (`"N bills received, R read, L needs a look"`) and inline action buttons (`Fix the N`, `Make pack`, `Split`, `Reimburse`).
- When `EnableTelegram=false`: every batch workflow works identically from the **Batches** page in the web app.

## New SAM Parameters
- `BatchMaxItems` (default `100`): maximum receipts allowed in a single batch.
- `BatchQuietSeconds` (default `90`): quiet window in seconds before a new Telegram photo opens a fresh batch.
