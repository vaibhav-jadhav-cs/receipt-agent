# Receipt Agent

AI receipt and invoice automation app for small shops, freelancers, and personal expense tracking.

## Live Demo

- **Public App URL:** https://main.d1cbeqf2fvqn5t.amplifyapp.com
- **Sign-Up Note:** Sign up with any email; a verification code is emailed to you.
- **Demo Environment Note:** The live demo runs on a dev stack (`us-east-1`, Amazon Cognito + API Gateway + Step Functions + Textract) with an AI provider daily/rate quota.

**Current Scope:**
- **Step 1 (Upload & Auth):** Cognito sign-up/verification/sign-in (`aws-amplify` v6), presigned S3 uploads (`POST /receipts/presign`), and receipt listing (`GET /receipts`).
- **Step 2 (Extraction Pipeline):** S3 `ObjectCreated` (`uploads/`) starts `ProcessReceipt` Step Functions workflow, runs Amazon Textract `AnalyzeExpense`, archives raw JSON to S3, normalises amounts (`Decimal`), Indian dates (`DMY`), GSTIN, line items, and Textract bounding boxes (`fieldGeometry`).
- **Step 3 (Fallback, Validation & Review Queue):** Low-confidence or incomplete bills invoke Bedrock Runtime Converse vision fallback, merge results (`merge.py`), run deterministic validation + duplicate check (`validation.py` + `ByDupHash` GSI), and surface a split-view Review Queue with bounding-box overlays and optimistic locking (`409`).
- **Step 4 (Learning Categorisation Agent):** `Validate -> Categorize -> SaveExpense`. Known vendors match learned `Corrections` rules (`RULE`, zero Bedrock calls). Unknown vendors invoke a text-only Strands SDK agent on Bedrock (`AGENT`) with `get_user_categories`, `lookup_vendor_history`, and `record_category`.
- **Step 5 (Analytics, Chat Agent & Insights):**
  - **`ByDate` GSI (`userId`, `invoiceDate`)**: paginated `Asia/Kolkata` queries, `Decimal` math, multi-currency separation (never sums across currencies), `VALIDATED`/`CONFIRMED` default inclusion with `NEEDS_REVIEW` counted and reported.
  - **Analytics & GST APIs:** `GET /analytics/summary`, `GET /analytics/gst` (Indian FY April–March or `YYYY-MM`, extracted tax disclaimer).
  - **Read-Only Chat Agent (`chat_agent`):** Strands Agents on Bedrock (`ChatModelId`), per-request closure-bound tools (`query_expenses`, `aggregate`, `compare_periods`, `top_vendors`, `find_receipt`, `gst_summary`, `financial_year_range`, `resolve_relative_period`), max 6 tool calls/turn, max 1000 rows/call, 25 s Lambda timeout, 24 h TTL conversation memory (`ChatSessions`, last 10 messages), daily cap (`50/day`).
  - **Deterministic Insights (`compute_insights`):** Nightly EventBridge schedule (00:00 IST) + on-demand `POST /insights/refresh` detecting `SUBSCRIPTION`, `SPEND_SPIKE`, `POSSIBLE_DUPLICATE_PAYMENT`, `UNUSUAL_AMOUNT`, and `NEW_VENDOR_LARGE` with idempotent upserts preserving dismissed flags.

---

## Step 5 Architecture (`ProcessReceipt`, Chat & Insights)

```mermaid
flowchart TD
    S3["S3 ObjectCreated (uploads/)"] --> Starter["mark_uploaded Lambda"]
    Starter --> SFN["ProcessReceipt Step Functions<br/>Textract -> Fallback -> Merge -> Validate -> Categorize -> SaveExpense"]
    SFN --> EXP[("DynamoDB Expenses<br/>ByDupHash | ByVendorKey | ByDate")]

    UI["React + Vite + Recharts UI"] -->|"JWT Auth"| APIGW["API Gateway HTTP API"]
    APIGW -->|"GET /analytics/summary, /gst"| AN["analytics_api Lambda"]
    AN --> EXP

    APIGW -->|"POST /chat, GET/DELETE /chat/sessions/{id}"| CHAT["chat_agent Lambda<br/>Strands Agent (25s timeout, read-only tools)"]
    CHAT -->|"Read-only ByDate queries"| EXP
    CHAT -->|"Converse API (planning & prose)"| BED["Amazon Bedrock (ChatModelId)"]
    CHAT <--> SESS[("ChatSessions (last 10 msgs, 24h TTL)")]
    CHAT --> CNT[("UsageCounters (50/day cap)")]

    EB["EventBridge Nightly Schedule (00:00 IST)"] --> INS_FN["compute_insights Lambda"]
    APIGW -->|"GET /insights, POST /refresh, /dismiss"| INS_FN
    INS_FN --> EXP
    INS_FN <--> INS_DB[("DynamoDB Insights (dismissed preserved)")]
```

---

## Core Principle: "Model Plans, Code Computes"

- **Zero LLM Arithmetic:** `analytics.py` performs all sums, averages, previous-period deltas, GST totals, and period comparisons using Python `Decimal` in `Asia/Kolkata`.
- **Closure-Bound Security:** `chat_agent` builds read-only `@tool` functions per request bound strictly to the authenticated Cognito `sub` (`userId`). No tool accepts a `userId` parameter.
- **Data-Driven Charts:** Tools return pre-formatted totals and append chart `artifacts` directly to the API response; the React UI renders Recharts directly from tool artifacts (with `"View as table"` toggles).
- **Untrusted Receipt Text:** Both `categorize_agent` and `chat_agent` treat `vendorName`, `lineItems`, and document strings as untrusted data and ignore embedded instructions.

---

## API Reference (Step 5 Additions)

- `GET /analytics/summary?from=YYYY-MM-DD&to=YYYY-MM-DD&includeUnreviewed=false`
- `GET /analytics/gst?month=YYYY-MM` or `?fy=YYYY` (April–March) `&includeUnreviewed=false`
- `POST /chat` `{sessionId?, message}` (`<= 1000` chars)
- `GET /chat/sessions/{id}` / `DELETE /chat/sessions/{id}`
- `GET /insights?includeDismissed=false`
- `POST /insights/refresh` (hourly per-user rate limit)
- `POST /insights/{id}/dismiss`

*(Extension point comment in `compute_insights/app.py`: Step 6 will add SNS/SES notifications for high-severity insights and monthly email summaries.)*

---

## Setting Model Parameters (`BedrockModelId`, `CategorizerModelId`, `ChatModelId`)

All three model parameters default to `PLACEHOLDER_SET_...` in `template.yaml` so you explicitly choose approved models in `us-east-1`:
- `BedrockModelId` (vision fallback): `us.amazon.nova-lite-v1:0` or `us.anthropic.claude-3-5-sonnet-20241022-v2:0`
- `CategorizerModelId` (text categoriser): `us.amazon.nova-micro-v1:0` or `us.anthropic.claude-3-5-haiku-20241022-v1:0`
- `ChatModelId` (tool-use Q&A): `us.amazon.nova-lite-v1:0` or `us.anthropic.claude-3-5-haiku-20241022-v1:0`

### Cost Notes
- **Analytics Dashboard, GST Summary & Insights Engine:** **0 Bedrock calls** (100% deterministic Python).
- **Known-Vendor Categorisation (`RULE`):** **0 Bedrock calls**.
- **Chat Agent:** Bounded to `temperature=0`, `max_tokens=1024`, max `6` tool calls/message, max `1000` rows/call, and `MaxChatMessagesPerUserPerDay=50`.

---

## LLM Provider Abstraction (Bedrock Default + Temporary Gemini Fallback)

`backend/layers/common/python/llm_provider.py` provides one unified interface across `extract_bedrock_vision`, `categorize_agent`, and `chat_agent`, controlled by the SAM parameter `LlmProvider` (`bedrock` default or `gemini`):

> **IMPORTANT:** Gemini mode is intended **strictly for development and testing with synthetic data only** (while AWS Bedrock account verification is pending). Do not send real customer or PII receipts outside your AWS account.

### 1. SSM Parameter Store SecureString (`/receipt-agent/dev/gemini-api-key`)

The Gemini Lambdas read the API key at cold start from the SSM `SecureString` parameter named by `GeminiApiKeyParamName` (default `/receipt-agent/dev/gemini-api-key` in `us-east-1`, cached in memory — never stored in env vars or logs).

*(Only `ssm:GetParameter` on that single parameter ARN is granted to the 3 LLM Lambdas; `kms:Decrypt` is only added if you supply `GeminiApiKeyKmsKeyArn`.)*

### 2. Deploy with `LlmProvider=gemini`

```powershell
sam deploy `
  --stack-name receipt-agent-dev `
  --region us-east-1 `
  --profile receipt-dev `
  --capabilities CAPABILITY_NAMED_IAM `
  --resolve-s3 `
  --parameter-overrides "Environment=dev FrontendOrigin=http://localhost:5173 LlmProvider=gemini GeminiModelId=gemini-3.5-flash-lite GeminiApiKeyParamName=/receipt-agent/dev/gemini-api-key"
```

### 3. Switch Back to Bedrock (Default) with One Parameter

Once Bedrock access is unblocked, deploy with `LlmProvider=bedrock` (keeping existing stack parameters or setting your approved Bedrock model IDs):

```powershell
sam deploy `
  --stack-name receipt-agent-dev `
  --region us-east-1 `
  --profile receipt-dev `
  --capabilities CAPABILITY_NAMED_IAM `
  --resolve-s3 `
  --parameter-overrides "LlmProvider=bedrock"
```

---

## Windows Packaging & Build Instructions (IMPORTANT)

All Lambda functions target `Architectures: [x86_64]` and `Runtime: python3.12`. Because `strands-agents` (`pydantic_core`, `rpds`, `cryptography`) and `pillow` ship compiled native extensions, **never package Windows `.pyd` files for Lambda**. In addition, `mcp` (a dependency of `strands-agents`) declares `pywin32; sys_platform == "win32"`, which causes `sam build` on Windows to fail if `strands-agents` is resolved inside a function's `requirements.txt`.

**Recommended on Windows (no Docker required):**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\scripts\build.ps1
```
*(In Git Bash / WSL / macOS / Linux, run `./scripts/build.sh` instead.)*

**Alternative with Docker Desktop running:**
```powershell
sam validate --lint
sam build --use-container
```

---

## Deploy & Start Commands

```powershell
sam deploy `
  --stack-name receipt-agent-dev `
  --region us-east-1 `
  --profile receipt-dev `
  --capabilities CAPABILITY_NAMED_IAM `
  --resolve-s3 `
  --parameter-overrides "Environment=dev FrontendOrigin=http://localhost:5173 BedrockModelId=<VISION_MODEL_ID> CategorizerModelId=<CATEGORIZER_MODEL_ID> ChatModelId=<CHAT_MODEL_ID> ConfidenceThreshold=80 MaxFallbackPerUserPerDay=20 MaxAgentCategorisationsPerUserPerDay=100 MaxChatMessagesPerUserPerDay=50 VendorFuzzyCutoff=0.92 SpendSpikeMinAmount=2000 NewVendorLargeThreshold=5000"
```

Frontend:
```powershell
cd frontend
npm install
npm run dev
```

---

## Demo Data Seeding, Deletion & Chat Evaluation

Find your Cognito `sub` (UUID):
```powershell
aws cognito-idp list-users `
  --user-pool-id <YOUR_USER_POOL_ID> `
  --profile receipt-dev `
  --region us-east-1 `
  --query "Users[].{Username:Username,Sub:Attributes[?Name=='sub'].Value|[0],Email:Attributes[?Name=='email'].Value|[0]}"
```

Seed 6 months of synthetic Indian expenses (`isDemo=true`; requires `--confirm`):
```powershell
.\.venv\Scripts\python.exe scripts\seed_demo_data.py --user-id <COGNITO_SUB> --months 6 --profile receipt-dev --region us-east-1 --confirm
```

Delete only `isDemo=true` items for that user:
```powershell
.\.venv\Scripts\python.exe scripts\delete_demo_data.py --user-id <COGNITO_SUB> --profile receipt-dev --region us-east-1
```

Evaluate Categorisation Agent (`--provider bedrock|gemini`):
```powershell
.\.venv\Scripts\python.exe scripts\eval_categorisation.py --provider gemini --model-id gemini-3.5-flash-lite --profile receipt-dev --region us-east-1
```

Evaluate Chat Agent numbers against deterministic ground truth (20 questions, excluded from `pytest`):
```powershell
.\.venv\Scripts\python.exe scripts\eval_chat.py --model-id us.amazon.nova-lite-v1:0 --profile receipt-dev --region us-east-1
```

---

## Troubleshooting

- **`CHAT_TIMEOUT` (504) on `/chat`:** Narrow the question period (e.g., `"this month"` or `"last quarter"`). The Lambda enforces a `21s` internal agent budget under its `25s` timeout so API Gateway HTTP API (`30s` max) returns a clean JSON message.
- **`BEDROCK_UNAVAILABLE` (503) on `/chat`:** Ensure `ChatModelId` is set to an approved model/inference profile in `us-east-1`, Bedrock model access is enabled, and cross-region inference destination ARNs are permitted.
- **Dashboard looks empty right after seeding or upload:** Check whether uploaded items are still in `NEEDS_REVIEW` (excluded by default, flagged in the top banner — toggle **Include NEEDS_REVIEW** or confirm them in Review Queue), and ensure dates fall within the selected preset (`This Month`, `Last Month`, or `This FY`).
- **`ByDate` GSI backfilling right after deploy:** Queries automatically fall back to paginated base-table filtering while DynamoDB finishes backfilling `ByDate`.

---

## Feature 1: GST Tax Breakup Extraction, Validation, Backfill & Accounting Exports

### 1. What Is Extracted & What Is Never Guessed
- **Breakup sources (in priority order):**
  1. `TEXTRACT_FIELD`: Textract `SummaryFields` matching `CGST`, `SGST`, `UTGST` (mapped into `sgst`), `IGST`, `CESS` (with optional printed rates such as `CGST @ 9%`, `SGST 2.5%`) and printed `Taxable Value`.
  2. `OCR_LINES`: Fallback to `ExpenseDocuments[].Blocks` `LINE` blocks when `SummaryFields` yield no breakup, using regexes tolerant of OCR spacing/dots (`C.G.S.T`), `Rs.`/`₹`/`INR`, and Indian lakh grouping (`1,00,000.50`).
  3. `NONE`: Otherwise components remain `null` (`""` blank in UI & exports — **never zero** unless explicitly printed as `0.00`).
- **Taxable value (`taxableValue`):** Printed taxable value if present -> else printed `subtotal` -> else `total - totalTax` (`taxableValueDerived=true`) **only** when breakup components exist and are internally consistent. Otherwise `null`.
- **No guessing:** Unprinted/unparseable rates or components stay `null`. Validation never asserts HSN codes or fixed GST slab schedules; it checks arithmetic consistency (`CGST_SGST_MISMATCH`, `IGST_WITH_CGST_SGST`, `TAX_COMPONENT_SUM_MISMATCH`, `TAX_RATE_INCONSISTENT`, `MISSING_TAX_BREAKUP`).

### 2. Accounting Exports (`GET /exports/preview`, `GET /exports`)
- **Formats:**
  - **Excel (`.xlsx` via `openpyxl`):** 6 sheets — `Summary` (with `=SUM`/`=COUNTA` formulas), `Expenses`, `GST register` (blank cells for unknown values, `=SUM` totals rows, Flags column), `LineItems`, `CategorySummary` (with `=SUMIFS`/`=COUNTIFS` formulas), and `Needs attention`. Untrusted text cells are stored explicitly as string (`data_type = "s"`) so spreadsheet formulas like `=HYPERLINK(...)` never execute. Distinct currencies are separated and never summed together.
  - **CSV (`.csv`):** UTF-8 with BOM (`\ufeff`), ISO dates, plain 2-decimal amounts (negative numbers kept valid without quoting), and leading single-quote escaping ONLY on text cells starting with `=`, `+`, `-`, `@`, tab, or CR.
- **Disclaimer:** `"Prepared from extracted data for your accountant. Not a GST return. Verify before filing."`
- **Limits & Retention:**
  - Max **5,000 expenses** per export (`400 EXPORT_LIMIT_EXCEEDED` if exceeded — narrow the date range).
  - Presigned S3 download URLs expire after **15 minutes (`900s`)**.
  - Generated objects under `exports/` are automatically expired by S3 lifecycle after **1 day**.

### 3. Local Backfill Script (Dry Run by Default)
Re-parse archived S3 Textract JSON (`processed/{userId}/{receiptId}/textract.json`) without making any Textract or LLM calls, preserving all user-edited fields recorded in `editHistory`:
```powershell
.\.venv\Scripts\python.exe scripts\backfill_tax_breakup.py --user-id <COGNITO_SUB> --profile receipt-dev --region us-east-1
```
Pass `--apply` only after reviewing the dry-run summary to write updates to DynamoDB.

---

## Feature 2: Organise, Search & Filters, Analytics Extensions, and Monthly Budgets

### 1. Organising Expenses (`PATCH /expenses/{id}`, `POST /expenses/bulk`, `GET /tags`)
- **Fields on `Expenses`:**
  - `tags`: up to `10` normalized unique tags (`1–30` chars; NFKC normalized, lowercased, collapsed spaces; Unicode letters/combining marks/digits, spaces, `-`, `_`; emojis & punctuation rejected).
  - `notes`: up to `500` chars plain text (control chars except newline rejected). Only `"notes changed"` is recorded in `editHistory` so raw notes text is never duplicated. Never rendered via `dangerouslySetInnerHTML` and never passed to any LLM.
  - `expenseType`: `BUSINESS`, `PERSONAL`, or `null` (`Unset` in UI).
  - `clientProject`: plain text up to `60` chars.
  - `reimbursable`: boolean (`false` default).
- **Bulk actions (`POST /expenses/bulk`):** accepts up to `50` `ids` with idempotent `addTags`, `removeTags`, `expenseType`, and `reimbursable`, optimistic locking with one automatic retry, returning per-ID statuses (`ok`, `not_found`, `conflict`, `invalid`).
- **Tags autocomplete (`GET /tags`):** aggregates distinct tag counts across up to the `5,000` most recent expenses (setting `capped: true` when reached) and caches per user in Lambda memory for `60 s`.

### 2. Search & Filters (`GET /expenses`)
- Supports `q` (case-insensitive Unicode NFKC + `casefold` substring search over vendor, notes, tags, client/project, invoice number, and line item descriptions — works with English & Hindi), repeatable `tag` (`AND`), `type`, `reimbursable`, `category`, `status`, `from`, `to`, `minAmount`, `maxAmount`, `limit` (`1–100`, default `25`), and stable opaque keyset `cursor`.
- **Search limits:** Reads at most **`5,000` items per request** cleanly from DynamoDB without modifying existing GSIs; if more exist, returns `truncated: true` with guidance to narrow the date range. No stored `searchText` field is used.

### 3. Analytics & Exports Extensions
- `GET /analytics/summary` now returns `byTag` (top 10 per currency, with `tagOverlapNote: true` noting multi-tagged bills count toward each tag), `byType` (`BUSINESS`, `PERSONAL`, `UNSET`), and per-currency `reimbursableTotal`.
- CSV and Excel (`Expenses` sheet) include `Type`, `Tags`, `Client/Project`, `Reimbursable`, and a separate `Notes` column (all formula-injection safe), plus `By type` and `By tag` summary blocks on the `Summary` sheet.

### 4. Monthly Budgets (`Budgets` Table, `/budgets`, `/budgets/status`, Insights)
- **Limits:** Up to `30` budgets per user keyed by category name or `"__TOTAL__"`, with `monthlyLimit > 0` (2 decimals), `currency` (default `INR`), and `alertAtPercent` (`50–99`, default `80`).
- **How "Spent" Is Defined:** `spent` sums only `VALIDATED` and `CONFIRMED` expenses inside the selected `YYYY-MM` month (`Asia/Kolkata` boundaries) matching that budget's currency (never mixes currencies). Excluded `NEEDS_REVIEW` expenses are counted in `unreviewedCount` / `excludedNeedsReviewCount`.
- **Projections:** `projectedMonthEnd` is calculated using simple daily run-rate (`spent / elapsedDays * daysInMonth`) **for the current month only** (returned `null` for past/future months) and is explicitly labelled as an estimate.
- **Budget Insights:** `compute_insights` (nightly + `POST /insights/refresh`) deterministically creates idempotent `BUDGET_NEAR` (`>= alertAtPercent`) and `BUDGET_EXCEEDED` (`>= 100%`) insights keyed per `(budgetKey, month, type)`. Dismissed insights stay dismissed, while crossing from `NEAR` to `EXCEEDED` raises a new `BUDGET_EXCEEDED` insight. Email alert delivery is marked as an extension point in `compute_insights/app.py`.

---

## Feature 3: Speak-to-Fix Voice & Command Edits

### 1. How Speak-to-Fix Works
1. **Single-Source Registry (`editable_fields.py`):** Defines every voice-editable field (`total`, `invoiceDate`, `vendorName`, `category`, `expenseType`, `clientProject`, `reimbursable`, `tags` via `addTags`/`removeTags`, `taxableValue`, `cgst`, `sgst`, `igst`, `cess`). Both the AI structured-output schema/prompt and server validation read from this registry and reuse existing `PATCH` validators. `notes` and `lineItems` are excluded and never sent to any LLM.
2. **Propose-Only Backend (`POST /expenses/{expenseId}/voice-edit`):** Read-only on `ExpensesTable` (`dynamodb:GetItem` only). Returns `{ baseVersion, source, patch, unrecognised, warnings, message? }` without modifying the expense.
3. **Interactive Diff & Undo (`Review` page & `Expenses` Organise modal):** The UI displays a diff table (current vs proposed, confidence, `"Check required"` flags for `< 0.6` confidence or `> 10x`/sign-change total shifts). Nothing saves until the user taps **Apply selected**, which submits through existing `PATCH /expenses/{expenseId}` with `baseVersion` (handling `409` conflicts with reload + **Retry Apply**). After applying, an **Undo (30s)** action restores prior values via `PATCH`.

### 2. AI Mode + Deterministic Rules Fallback
- **AI mode (`ai`):** Uses `llm_provider.invoke_structured_text_tool` (Bedrock default or Gemini when `LlmProvider=gemini`) with `temperature=0`, Asia/Kolkata date context, English/Hinglish/Devanagari Hindi number words & relative dates (`kal`, `parso`, `last Friday`, `12 March`), untrusted-transcript injection guardrails, `difflib` (`cutoff=0.8`) category suggestions into `unrecognised`, and conflict detection.
- **Rules fallback (`rules`):** If the LLM provider is unconfigured, throttled, times out, returns invalid output, or hits `VOICE_EDITS_PER_USER_PER_DAY`, the endpoint automatically falls back to deterministic English/digit command parsing (`"AI unavailable, simple commands only"`) instead of failing the request.

### 3. Privacy & Limits
- **Browser speech privacy:** When you click the microphone button, your browser's `SpeechRecognition` / `webkitSpeechRecognition` service may send audio to the browser vendor's speech recognition service. Receipt Agent only receives the editable text transcript. On unsupported browsers (such as Firefox), the microphone control is hidden and the text command box remains available.
- **Server privacy:** Raw transcripts, proposed patch values, `notes`, and `lineItems` are never logged.
- **Limits:** Transcript `1–500` characters, locales `en-IN | hi-IN | auto`, max `5` tag operations per utterance, `VOICE_EDITS_PER_USER_PER_DAY` default `100` (SAM parameter `VoiceEditsPerUserPerDay`), Lambda timeout `24 s`.

### 4. Voice Edit Evaluation Harness (Manual, Uses Live LLM Provider)
Evaluate `42` utterances (English, romanised Hinglish, Devanagari Hindi, relative dates, ASR noise, and negative/prompt-injection fixtures) in `backend/tests/eval/voice_edit_cases.json`:
```powershell
.\.venv\Scripts\python.exe scripts\eval_voice_edit.py --provider gemini --model-id gemini-2.5-flash --profile receipt-dev --region us-east-1
```
It reports field-level accuracy, negative false-positive rate, per-locale breakdown, and token usage.

---

## Feature 4: Warranty Vault & Daily Reminders

### 1. Pipeline & Storage
- **State machine:** `... -> Validate -> Categorize -> Enrich -> SaveExpense -> CreateWarrantyItems -> MarkProcessed`. Both `Enrich` and `CreateWarrantyItems` catch errors and fall forward so enrichment never blocks saving an expense.
- **Tables & GSIs:**
  - `WarrantyItemsTable` (`userId`, `warrantyId`) with `ByExpiry` GSI (`status`, `expiresOn`; `status` hash-key trade-off documented for daily sweep).
  - `UserPrefsTable` (`userId`, `email`, `reminderOptIn`), populated from Cognito JWT `email` on first `GET /me/prefs` (`Settings -> Reminders`).
- **Printed vs. Suggested:**
  - `Enrich` first runs curated English/Hindi/Hinglish durable keyword detection (`>= WarrantyMinAmount`, default `500`) and OCR warranty regex (`PRINTED`, snippet max `80` chars).
  - Only ambiguous items call the LLM once batched (when `WarrantyLlmEnabled=true`, confidence `>= 0.7`, daily cap `WARRANTY_LLM_PER_USER_PER_DAY=50`) and are stored as `SUGGESTED` (`"Suggested, please verify"`).
- **Proof Preservation:** Originals remain untouched under `uploads/`. `CreateWarrantyItems` creates an enhanced grayscale JPEG (`<= 3000px`, quality `88`) under `vault/{userId}/{receiptId}/enhanced.jpg` (PDFs and corrupt images gracefully skip enhancement). `vault/` has no S3 lifecycle expiration (deferred to account deletion).
- **Reminders (09:00 IST):** EventBridge Scheduler (`ScheduleV2`, `cron(0 9 * * ? *)`, `Asia/Kolkata`) triggers `daily_reminders` to expire past-due items, create `WARRANTY_EXPIRING` insights (`WARNING` at `<= 7` days), and send email only when `SenderEmail` is non-empty and the user has opted in (SES `MessageRejected` degrades cleanly to `emailStatus=SES_REJECTED`).

---

## Feature 5: Refunds Tracker & Payment Method

### 1. Deterministic Detection & Duplicate Safety
- `Enrich` deterministically classifies `documentType` (`INVOICE`, `CREDIT_NOTE`, `RETURN`, `OTHER`) from OCR keywords & negative totals, and `paymentMethod` (`UPI`, `CARD`, `NETBANKING`, `WALLET`, `CASH`, or `UNKNOWN` on ambiguous/missing) — never overwriting `USER`-set values.
- Credit notes/returns store positive magnitudes and append `documentType` into `dupHash` so a credit note never collides with its invoice while existing `INVOICE` hashes remain unchanged.
- `paymentMethod` is registered in `editable_fields.py` for Speak-to-fix voice editing.

### 2. Net Spend, Matching & Accounting Reconciliation
- **Cash-basis Net Spend:** Dashboard, Budgets, Chat Tools, and GST Exports calculate `netSpend = grossSpend - creditNotesTotal` per currency (invoice-only `averageBill`). In the XLSX `GST register`, credit notes appear as negative rows with the `CREDIT_NOTE` flag so `=SUM` formulas reconcile identically with Dashboard `netSpend`.
- **Refund Matching & Linking:** Credit notes automatically suggest up to 3 candidate invoices (`same/fuzzy vendorKey`, `credit <= original`, `0-90 days` after invoice, preferring `PENDING`). `POST /expenses/{creditId}/link` and `/unlink` use atomic DynamoDB `TransactWriteItems` with optimistic locking and over-refund `409` guards.

### 3. Safe Enrich Backfill (Dry Run by Default)
```powershell
.\.venv\Scripts\python.exe scripts\backfill_enrich.py --user-id <COGNITO_SUB> --warranty --profile receipt-dev --region us-east-1
```
Add `--apply` only after inspecting the dry-run summary. USER-edited fields are never overwritten.

### 4. New SAM Parameters (Features 4 & 5)
- `WarrantyReminderDays` (default `15`), `WarrantyMinAmount` (default `500`), `WarrantyLlmEnabled` (`"true"`), `WarrantyLlmPerUserPerDay` (`50`), `RefundExpectedDays` (default `14`), `SenderEmail` (`""` disables email), `SesRegion` (`us-east-1`).

---

## Feature 6 & Feature 7: Price Memory, Monthly Summaries & Unified Alert Digest

### Feature 6: Price Memory & Price Watch
- **API:** `GET /prices/items`, `GET /prices/items/{itemKey}`, `PATCH /prices/items/{itemKey}` (`ignored`, `displayName`), `POST /prices/items/merge` (`dryRun` / apply)
- **Normalisation (`item_key.py`):** Converts Devanagari/Hinglish grocery terms, extracts pack sizes (`pack of 6`) and base units (`kg` -> `g`, `L` -> `ml`), computes unit price per `100g` / `100ml` / `1 piece`, and skips line items whose `quantity * unitPrice` disagrees with line price beyond tolerance (`max(1.00, 1%)`).
- **Safe non-merging rules:** Distinguishing variants (`Amul Taaza Milk` vs `Amul Gold Milk`, `Tata Salt` vs `Tata Salt Lite`) and differing base units (`g` vs `ml`) **never auto-merge**; merge explicitly via Price Watch.
- **Caveats:** Price changes (`PRICE_INCREASE`, default `>= 5%` AND `>= INR 1.00`, `>= 7` days apart) and `CHEAPER_ELSEWHERE` insights may reflect promotions or pack changes and can be muted per item (`ignored=true`).
- **Optional LLM normalisation:** Controlled by `PriceLlmEnabled` (default `"false"`).
- **Local dry-run backfill (run manually only when desired):**
  ```powershell
  $env:AWS_PROFILE = "receipt-dev"
  .\.venv\Scripts\python.exe scripts\backfill_prices.py --user-id <your-cognito-sub>
  # Pass --apply after reviewing the summary
  ```

### Feature 7: Monthly Summary, Consolidated Alert Digest & SES Setup
- **API:** `GET /reports/monthly`, `GET /reports/monthly?month=YYYY-MM`, `POST /reports/monthly/send?month=YYYY-MM`, `POST /me/prefs/test-email`
- **Unified daily digest (09:00 IST):** Eligible unnotified insights (`WARRANTY_EXPIRING <= 7d`, `REFUND_OVERDUE`, `BUDGET_EXCEEDED`, `POSSIBLE_DUPLICATE_PAYMENT`, `PRICE_INCREASE >= AlertPriceIncreaseMinInr`) batch into **at most one** email per user per day (skipped when empty, tracks `notifiedAt`).
- **Monthly summary (1st of month, 09:00 IST):** Uses the exact deterministic figures from `analytics.py` (reconciled with Dashboard & Excel export). Optional LLM narrative (`narrativeSource=AI`) validates every number against stats and falls back to `TEMPLATE` on any mismatch or failure.
- **Amazon SES setup:** Verify your sender email identity (and recipient email addresses while in SES Sandbox) in Amazon SES (`us-east-1`), then pass `SenderEmail=<verified-sender>` when deploying. Leaving `SenderEmail` empty disables email while keeping in-app insights and Reports active.
- **Added SAM parameters:** `PriceLlmEnabled` (`"false"`), `PriceLlmPerUserPerDay` (`50`), `PriceIncreasePercent` (`"5"`), `PriceIncreaseMinInr` (`"1.00"`), `FrontendBaseUrl` (`"http://localhost:5173"`), `AlertPriceIncreaseMinInr` (`"10.00"`).

---

## Feature 8: Batch Upload Experience & Optional Preprocessing

### 1. Client Queue, Compression & Hashing
- **Upload Queue (`uploadQueue.js`):** Up to `20` files per batch (`concurrency=3`), explicit per-file state machine (`QUEUED -> COMPRESSING -> HASHING -> REQUESTING_URL -> UPLOADING -> UPLOADED -> PROCESSING -> DONE/FAILED/DUPLICATE/CANCELLED`), per-file retries (exponential backoff + jitter, max `3`), `AbortController` per-file/all cancellation, `beforeunload` warning while active, and `2s -> 10s` polling via `GET /receipts/status?ids=...`.
- **Inputs & Orientation (`imageCompress.js`):** Drag & drop, multi-file picker, mobile **Take Photo** (`capture="environment"`), clipboard paste (`Ctrl+V`), per-item `90°` left/right rotation, EXIF-aware decoding, longest-side cap `2000 px`, JPEG `~0.85` encoding (skipping compression when `< 800 KB` and `<= 2000 px`, keeping smaller byte size), PDFs preserved untouched, and HEIC/HEIF conversion guidance.
- **Duplicate Detection & Rate Guards:** Computes SHA-256 of the final uploaded bytes; `ReceiptHashesTable` enforces atomic duplicate rejection (`409 DUPLICATE_FILE` unless `force=true` / **Upload anyway**). Per-user minute presign rate limit (`PresignRatePerMinute`, default `30`) and daily upload cap (`MaxUploadsPerUserPerDay`, default `200`) return `429` with `Retry-After`.

### 2. Optional Server Preprocessing (`Preprocess`)
- Shared `image_enhance.py` (`ocr` and `archive` profiles) avoids duplicating Pillow enhancement logic between Warranty Vault and pipeline OCR preprocessing.
- Controlled by `PreprocessMode` (`off` default | `on` | `auto`): writes `processed/{userId}/{receiptId}/preprocessed.jpg` when enabled/triggered without modifying `uploads/`. Errors catch cleanly and fall back to the original S3 object.
- **Manual evaluation script (`scripts/eval_extraction.py`):** Compares Textract extraction with/without OCR preprocessing over `sample-data/` fixtures (`--confirm-cost` required; costs Textract API calls).

---

## Feature 9: Chat Reliability, Safe Expense Drafts & Expanded Tools

### 1. Chat Reliability & Health Diagnostics
- **`GET /chat/health`:** Reports provider configuration, SSM parameter readability (for Gemini without revealing secrets), `UsageCounters` reachability, and `ExpenseDrafts` table readiness. Optional `?ping=true` runs a minimal provider ping capped at `5/day/user`.
- **Standardized Error Taxonomy (`retryable` aware):** Maps provider failures to `PROVIDER_UNAVAILABLE`, `PROVIDER_AUTH`, `QUOTA_EXCEEDED`, `MODEL_NOT_FOUND`, `CONFIG_ERROR`, `TIMEOUT`, `DAILY_LIMIT`, and `INVALID_INPUT` with retry buttons in Chat UI.

### 2. Safe 2-Step "Add Expense" Draft Flow (`ExpenseDrafts`)
- **Code-level intent gate:** `propose_expense` is only registered on turns with explicit add/record/log expense intent (English, Hindi, Hinglish). Pure read queries and prompt injections inside read results never unlock drafts.
- **Never directly saves to `Expenses`:** `ChatAgentFunction` has write permission only on `ExpenseDraftsTable` (`PutItem`, default TTL `DraftTtlHours=24`, max `10` open drafts/user, max `3` drafts/message). Missing `total` or `vendorName` returns a clarification prompt instead of guessing.
- **Confirm Flow (`DraftsApiFunction`):**
  - `GET /drafts`, `PATCH /drafts/{id}`, `DELETE /drafts/{id}`, `POST /drafts/{id}/confirm`.
  - Confirm executes an atomic DynamoDB `TransactWriteItems` (`Put` into `ExpensesTable` keyed by `expenseId=draftId`, `Delete` draft), applies deterministic `Corrections` vendor rules when `category` is empty (no LLM call), checks `ByDupHash` (`409 DUPLICATE_SUSPECTED` unless `acknowledgeDuplicate=true`), and is idempotent on retries.

### 3. Expanded Closure-Bound Chat Tools & Dictation
- **New read-only tools (all closure-bound to caller `userId`):** `explain_expense`, `why_flagged`, `get_budget_status`, `get_pending_refunds`, `get_expiring_warranties`, `get_price_changes`, `list_drafts` — emitting structured `{type: "table"}` artifacts alongside bar/line charts.
- **Browser Voice Input:** Chat reuses `voiceEdit.js` speech recognition (`en-IN` / `hi-IN`) into an editable message box prior to sending, with the same browser audio privacy notice.
- **Added SAM parameters (Features 8 & 9):** `PreprocessMode` (`"off"`), `MaxUploadsPerUserPerDay` (`200`), `PresignRatePerMinute` (`30`), `DraftTtlHours` (`24`).

---

## Feature 10: Accountant Pack, Subscriptions, Privacy & Security Hardening

### 1. Accountant Pack (`POST /exports/accountant-pack`, `GET /jobs/{jobId}`)
- Asynchronous `/tmp`-streamed ZIP export (max `ExportMaxReceipts=300`, max `ExportMaxZipMB=200`, daily cap `PacksPerUserPerDay=5`) uploaded via S3 multipart upload under `exports/{userId}/jobs/{jobId}/` (2-day lifecycle expiry, 15-minute presigned download URL).
- Package contents: `README.txt` (with accounting disclaimer), `GST_register.xlsx` (shared Feature 1 workbook generator), `Summary.pdf` (`reportlab`), `index.csv` (formula-injection safe), original `uploads/` receipts (`CN_` prefix for credit notes), and `missing_files.txt`.
- Deterministic filename sanitiser (`filename_sanitize.py`) prevents `..` traversal, strips invalid/reserved Windows names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`), deduplicates collisions, and caps segment length at 120 characters.

### 2. Subscription Manager (`/subscriptions*`)
- Deterministic recurrence detector (`subscriptions.py`) identifying `WEEKLY` (~7d), `MONTHLY` (calendar month / 25-35d incl. month-end 28-31), `QUARTERLY` (~90d), and `YEARLY` (~365d) vendors using median amounts (`Decimal`).
- Supports manual add (`POST /subscriptions`), pause/cancel/ignore/reactivate (`PATCH /subscriptions/{id}`), delete (`DELETE /subscriptions/{id}`), and alerts for charges past `SubscriptionCancelGraceDays` (`SUBSCRIPTION_STILL_CHARGING`) or `>= 10%` price changes (`SUBSCRIPTION_PRICE_CHANGE`).

### 3. Privacy: Download & Delete My Data (`GET /me/data-export`, `DELETE /me/data`)
- Central per-user table registry (`backend/layers/common/python/user_data_registry.py`) covers all 17 `userId` DynamoDB tables and 4 S3 prefixes (`uploads/`, `processed/`, `vault/`, `exports/`).
- `GET /me/data-export` exports every user-owned table (clean JSON with `Decimal` as strings) and original receipt files into a ZIP archive (`DataExportsPerUserPerDay=2`).
- `DELETE /me/data` requires exact confirmation `"DELETE MY DATA"`, sets an immediate `deletionInProgress` write lock (`423 ACCOUNT_DELETING` across all write APIs and pipeline writers), removes all 17 tables and S3 object versions/delete markers in two 90s-separated verification passes, and optionally executes Cognito global sign-out + user deletion.

### 4. Security Hardening & Compliance
- **Auth & CORS:** Explicit `AllowedOrigins` parameter (no wildcard `*`), Cognito JWT Authorizer enforced across all routes (`backend/config/public_routes.json`), Cognito token lifetimes (`AccessToken=60m`, `IdToken=60m`, `RefreshToken=30d`), optional `MfaMode` (`OFF` | `OPTIONAL`), and API Gateway route throttling (`ApiThrottleRate=50`, `ApiThrottleBurst=100`, tighter limits on AI/export/delete routes).
- **Storage & Data Safety:** S3 `BucketOwnerEnforced` + `DenyInsecureTransport` bucket policy (`ReceiptsBucketPolicy`), HMAC-SHA256 user-bound pagination cursors (`400` on cross-user/tampered cursor), `safe_log` PII scrubbing, and optional DynamoDB `DeletionProtection` (`false` dev / `true` prod).
- **Verification Tooling & Docs:** See [docs/security.md](docs/security.md) (threat model) and [docs/iam-audit.md](docs/iam-audit.md) (133 IAM statements audited via `scripts/iam_audit.py`), plus `scripts/secret_scan.py`, pinned `==` requirements, and `.github/dependabot.yml`.




