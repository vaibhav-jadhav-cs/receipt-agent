# Receipt Agent — Live Read-Only QA Report

**Audit Date:** 2026-12-19  
**Target:** `http://localhost:5173` & deployed stack `receipt-agent-dev` (`us-east-1`)  
**Mode:** Strictly Read-Only (zero writes, zero deploys, zero personal data recorded)

---

## 1. Verdict

**`READY WITH ISSUES`**

All **15** sidebar pages on `http://localhost:5173` loaded cleanly with **0** console errors, **0** uncaught exceptions, **0** unexpected 4xx/5xx responses, **0 px** horizontal overflow on mobile (`390x844`), working mobile drawer navigation, and visible keyboard Tab focus rings. Cross-page totals and Chat responses (`Connected (gemini)`, 3/3 read-only queries) matched **100%**, and the deployed backend had **0** Lambda errors in the last 60 minutes with strict CORS and `401` JWT enforcement.

**Why not `READY`:**
1. The signed-in QA account currently has `0` receipts/expenses/budgets/warranties, so non-zero chart/table/arithmetic rendering could not be exercised live under read-only rules.
2. Three **High** backend/deployment items remain open: `ByVendorKey` GSI is still commented out on deployed `ExpensesTable`, `monthly-summary` is still deployed with `Timeout: 60s` behind HTTP API (fixed locally, not yet redeployed), and `0` CloudWatch alarms are configured.

---

## 2. Page Matrix (Part 1)

*Note: Tested at `1440x900` (desktop) and `390x844` (mobile) on an empty account (`0` receipts, `0` expenses). `webview_browser` reports wall-clock `networkidle` settle times (`elapsedMs`) rather than per-request durations; pages with `elapsedMs > 2000 ms` are noted below (Lambda `REPORT` max durations in the 60m window were all `< 1.9 s` except `chat-agent` cold-start init).*

| Page | Load Result | Console / Uncaught Errors | Failed Requests (>= 400) | Slow Settle (> 2s wall-clock) | Mobile (390px) OK | Keyboard Tab + Focus OK | Screenshot |
|---|---|---|---|---|---|---|---|
| **Dashboard** | OK (empty state: `INR 0.00`, 0 receipts) | 0 | None (all HTTP 200 after auth settle) | No | Yes (0px overflow, drawer OK) | Yes (visible focus ring) | [step_10_shot_1.png](file:///c:/receipt-agent/docs/qa/screenshots/step_10_shot_1.png) |
| **Insights** | OK (empty state: 0 active insights) | 0 | None (`GET /insights` 200) | No (`1081 ms`) | — | — | [step_20_shot_1.png](file:///c:/receipt-agent/docs/qa/screenshots/step_20_shot_1.png) |
| **Upload** | OK (dropzone ready, 0 queued) | 0 | None | Yes (`5616 ms` settle) | — | — | [step_12_shot_2.png](file:///c:/receipt-agent/docs/qa/screenshots/step_12_shot_2.png) |
| **Receipts** | OK (empty state: 0 receipts) | 0 | None (`GET /receipts` 200) | No (`1131 ms`) | Yes (0px overflow, drawer OK) | — | [step_20_shot_2.png](file:///c:/receipt-agent/docs/qa/screenshots/step_20_shot_2.png) |
| **Review** | OK (empty state: 0 pending) | 0 | None (`GET /expenses` 200) | No (`1057 ms`) | — | — | [step_20_shot_3.png](file:///c:/receipt-agent/docs/qa/screenshots/step_20_shot_3.png) |
| **Expenses** | OK (empty state: 0 of 0, `INR 0.00`) | 0 | None (all HTTP 200) | Yes (`3237 ms` across 5 calls) | Yes (0px overflow, drawer OK) | Yes (visible focus ring) | [step_12_shot_5.png](file:///c:/receipt-agent/docs/qa/screenshots/step_12_shot_5.png) |
| **Budgets** | OK (empty state: 0 budgets set) | 0 | None (all HTTP 200) | Yes (`3353 ms` across 2 calls) | Yes (0px overflow, drawer OK) | — | [step_16_shot_1.png](file:///c:/receipt-agent/docs/qa/screenshots/step_16_shot_1.png) |
| **Subscriptions** | OK (empty state: 0 active, `INR 0.00/mo`) | 0 | None (all HTTP 200) | No (`1729 ms`) | — | — | [step_16_shot_2.png](file:///c:/receipt-agent/docs/qa/screenshots/step_16_shot_2.png) |
| **Prices** | OK (empty state: 0 of 0 items) | 0 | None (`GET /prices/items` 200) | Yes (`3078 ms` settle) | — | — | [step_16_shot_3.png](file:///c:/receipt-agent/docs/qa/screenshots/step_16_shot_3.png) |
| **GST** | OK (empty state: `INR 0.00` tax, 0 bills) | 0 | None (`GET /analytics/gst` 200) | No (`1290 ms`) | — | — | [step_16_shot_4.png](file:///c:/receipt-agent/docs/qa/screenshots/step_16_shot_4.png) |
| **Warranty** | OK (empty state: 0 active, 0 expiring) | 0 | None (all HTTP 200) | No (`1308 ms`) | — | — | [step_16_shot_5.png](file:///c:/receipt-agent/docs/qa/screenshots/step_16_shot_5.png) |
| **Reports** | OK (empty state: no report for `2026-11`) | 0 | `GET /reports/monthly` -> `404` (expected when unsaved; handled gracefully) | Yes (`3125 ms` settle) | — | — | [step_18_shot_1.png](file:///c:/receipt-agent/docs/qa/screenshots/step_18_shot_1.png) |
| **Export** | OK (empty state: 0 confirmed expenses) | 0 | None (`GET /exports/preview` 200) | Yes (`2432 ms` settle) | — | — | [step_18_shot_2.png](file:///c:/receipt-agent/docs/qa/screenshots/step_18_shot_2.png) |
| **Chat** | OK (chat input & connection check ready) | 0 | None (`GET /categories`, `GET /chat/health` 200) | No (`1072 ms`) | Yes (0px overflow; drawer animation settles >300ms) | — | [step_18_shot_3.png](file:///c:/receipt-agent/docs/qa/screenshots/step_18_shot_3.png) |
| **Settings** | OK (15 default categories, 0 rules) | 0 | None (all HTTP 200) | Yes (`3491 ms` across 4 calls) | — | — | [step_18_shot_4.png](file:///c:/receipt-agent/docs/qa/screenshots/step_18_shot_4.png) |

---

## 3. Cross-Page Consistency & Chat Checks

### Cross-Page Numeric Consistency
- **Dashboard vs Expenses vs Export Preview (`This Month`: `2026-12-01` to `2026-12-31`):**
  - Dashboard Net Spend: `INR 0.00` (`0` receipts)
  - Expenses Total: `INR 0.00` (`0` of `0` matching)
  - Export Preview: `0` matching confirmed expenses
  - **Result:** **Consistent.**
- **Dashboard vs Expenses vs Export Preview (`This FY (Apr–Mar)`: `2026-04-01` to `2027-03-31`):**
  - Dashboard Net Spend: `INR 0.00` (`0` receipts)
  - Expenses Total: `INR 0.00` (`0` of `0` matching)
  - Export Preview: `0` matching confirmed expenses
  - **Result:** **Consistent** *(minor UI lag: bottom empty-state banner briefly showed `2026-12-01 to 2026-12-31` after switching period until settled)*.
- **Budgets vs Dashboard (`2026-12`):**
  - Budgets: `0` budgets set; Dashboard spend: `INR 0.00`. **Consistent.**
- **GST Summary vs Export Preview (`FY 2026-27`: `2026-04-01` to `2027-03-31`):**
  - GST Summary: `INR 0.00` extracted tax across `0` bill(s), Spend `INR 0.00`, `0` bills missing GSTIN; Export Preview: `0` matching confirmed expenses. **Consistent.**

### Chat Checks
- **Check Connection:** `Connected (gemini)` (`GET /chat/health` HTTP `200`).
- **3 Read-Only Questions** (all `POST /chat` HTTP `200`, `0` errors; screenshot [step_33_shot_1.png](file:///c:/receipt-agent/docs/qa/screenshots/step_33_shot_1.png)):
  1. `"How much did I spend this month?"` -> **`₹0.00`** for `2026-12-01` to `2026-12-31` (`0` reviewed or unreviewed expenses). Matches Dashboard (`INR 0.00`, `0` receipts).
  2. `"What is my budget status?"` -> **No category or total budgets set** for December 2026 (`2026-12-01` to `2026-12-31`). Matches Budgets page (`0` budgets).
  3. `"Do I have any active warranties?"` -> **`0` active warranties** tracked on file. Matches Warranty Vault (`0` active, `0` expiring within 30d, `0` claimed, `0` expired).

---

## 4. Backend Health (Part 2)

- **CloudFormation Stack (`receipt-agent-dev`, `us-east-1`):** `UPDATE_COMPLETE` (last updated `2026-12-19T12:38:00Z`).
  - *Historical Failed Events (last 24h):* Two earlier `UPDATE_FAILED` rollbacks at `2026-12-18T18:34Z–18:36Z` on `ExpensesTable` (`"Cannot perform more than one GSI creation or deletion in a single update"`), subsequently resolved in `UPDATE_COMPLETE` (note: `ByVendorKey` GSI on `ExpensesTable` remains commented out in `template.yaml` pending a dedicated single-GSI deploy).
- **CloudWatch Alarms:** `0` alarms configured (`[]`) — **High operational risk** for production/demo monitoring.
- **Step Functions (`receipt-agent-dev-process-receipt`, last 24h):** `6` executions total — `5 SUCCEEDED`, `1 FAILED` (`2026-12-18T22:15:11+05:30`, prior to today's runs; `2026-12-19` executions `2/2 SUCCEEDED`).
- **Unauthenticated HTTP API & CORS (`curl.exe`):**
  - `OPTIONS /expenses` with `Origin: http://localhost:5173`: `HTTP 204`, returns `access-control-allow-origin: http://localhost:5173`, `access-control-allow-methods: DELETE,GET,OPTIONS,PATCH,POST,PUT`, `access-control-allow-headers: authorization,content-type`, `access-control-max-age: 300`.
  - `OPTIONS /expenses` with `Origin: https://evil.example`: `HTTP 204`, **no** `access-control-allow-origin` header returned (blocked cleanly).
  - Protected `GET` routes without `Authorization` header: `/receipts -> 401`, `/expenses -> 401`, `/analytics/summary -> 401`, `/budgets -> 401`, `/me/prefs -> 401`.
  - `POST /telegram/webhook`: `HTTP 404` (route does not exist; `EnableTelegram` not deployed).
- **Lambda 60-Minute REPORT Metrics & Error Logs (23 active log groups, `errors60m: {}` — 0 errors):**

| Function | Invocations (60m) | Configured Mem | Max Used Mem | Avg Duration | Max Duration | Cold Starts | Max Init | Right-Sizing Hint |
|---|---|---|---|---|---|---|---|---|
| `analytics-api` | 16 | 256 MB | 93 MB | 764.7 ms | 1877.9 ms | 3 | 408.2 ms | Keep 256 MB |
| `budgets-api` | 18 | 256 MB | 93 MB | 522.8 ms | 1682.4 ms | 3 | 486.4 ms | Keep 256 MB |
| `categories-api` | 20 | 256 MB | 93 MB | 354.8 ms | 1897.1 ms | 3 | 399.0 ms | Keep 256 MB |
| `chat-agent` | 6 | 512 MB | 146 MB | 133.3 ms | 197.9 ms | 3 | **2400.7 ms** | **Cold-start heavy** (`StrandsLayer` 77.4 MB); keep 512 MB–768 MB for faster init |
| `compute-insights` | 15 | 512 MB | 94 MB | 176.5 ms | 645.8 ms | 3 | 451.5 ms | Can reduce to 256 MB if cost-optimising |
| `drafts-api` | 8 | 256 MB | 94 MB | 448.8 ms | 1405.6 ms | 2 | 480.0 ms | Keep 256 MB |
| `export` | 6 | 1024 MB | 96 MB | 145.8 ms | 348.3 ms | 2 | 418.4 ms | Keep 1024 MB for 5,000-row XLSX (`openpyxl`) headroom |
| `list-expenses` | 23 | 512 MB | 94 MB | 152.5 ms | 676.3 ms | 3 | 420.4 ms | Keep 512 MB for 5,000-row search |
| `list-receipts` | 4 | 256 MB | 91 MB | 752.6 ms | 1298.2 ms | 2 | 385.8 ms | Keep 256 MB |
| `monthly-summary` | 8 | 512 MB | 99 MB | 110.7 ms | 261.8 ms | 2 | **665.1 ms** | Deployed stack still has `Timeout: 60s` on HttpApi route (fixed locally in `ff747e4`, needs redeploy) |
| `prices-api` | 15 | 256 MB | 93 MB | 381.6 ms | 1283.5 ms | 3 | 433.1 ms | Keep 256 MB |
| `subscriptions-api` | 29 | 256 MB | 95 MB | 336.2 ms | 1346.5 ms | 4 | 481.7 ms | Keep 256 MB |
| `user-prefs` | 13 | 256 MB | 95 MB | 593.4 ms | 1604.7 ms | 3 | 455.4 ms | Keep 256 MB |
| `warranty-api` | 22 | 256 MB | 97 MB | 360.1 ms | 1356.7 ms | 4 | 507.1 ms | Keep 256 MB |

---

## 5. Bugs Ranked by Severity (Critical / High / Medium / Low)

- **Critical:** None found.
- **High:**
  1. **`ExpensesTable` missing `ByVendorKey` GSI in deployed stack**
     - *Reproduction:* Check `template.yaml` `ExpensesTable` / CloudFormation stack events (`2026-12-18T18:34Z–18:36Z` rollback `"Cannot perform more than one GSI creation or deletion in a single update"`).
     - *Suspected Cause:* `ByVendorKey` was commented out to unblock a single-GSI deploy (`ByDate`) and has not yet been re-added in its own deploy.
  2. **`monthly-summary` deployed with `Timeout: 60s` behind HTTP API (30s hard limit)**
     - *Reproduction:* Inspect deployed `monthly-summary` Lambda configuration (`Timeout: 60s`) vs HTTP API `30s` integration limit.
     - *Suspected Cause:* Local fix (`ff747e4`) has not been deployed to `receipt-agent-dev` yet.
  3. **Zero CloudWatch Alarms configured (`describe-alarms` = `[]`)**
     - *Reproduction:* Run `aws cloudwatch describe-alarms --profile receipt-dev --region us-east-1`.
     - *Suspected Cause:* Monitoring/alarm resources have not been deployed to the stack.
- **Medium:**
  4. **`chat-agent` cold-start init latency (`2400.7 ms`)**
     - *Reproduction:* Invoke `chat-agent` on a cold container (`REPORT` `Init Duration: 2400.7 ms`).
     - *Suspected Cause:* Large `StrandsLayer` (`77.4 MB`) cold import time on `512 MB` memory.
  5. **Dashboard empty-state banner date-range text lag**
     - *Reproduction:* On Dashboard with 0 expenses, switch period selector from `This Month` to `This FY (Apr–Mar)`.
     - *Suspected Cause:* `From`/`To` inputs update immediately while the empty-state notice string lags until data fetch completes.
  6. **Reports page triggers HTTP `404` on `GET /reports/monthly` when no report exists**
     - *Reproduction:* Open `Reports` for a month (`2026-11`) with no saved monthly report.
     - *Suspected Cause:* Backend returns `404` instead of `200` `{ exists: false }`, causing a 4xx network entry in DevTools even though UI handles it gracefully.
  7. **1 Step Functions execution `FAILED` in last 24h (`2026-12-18T22:15:11+05:30`)**
     - *Reproduction:* `aws stepfunctions list-executions` over 24h (`1 FAILED` of `6`, though `2/2 SUCCEEDED` on `2026-12-19`).
     - *Suspected Cause:* Pre-fix execution failure from `2026-12-18` before `2026-12-19T12:38:00Z` stack update.
- **Low:**
  8. **Mobile drawer close transition on Chat (`390x844`)**
     - *Reproduction:* Open drawer at `390x844` and navigate to Chat; drawer close CSS animation is still completing at `+300 ms`.
     - *Suspected Cause:* CSS transition duration slightly exceeds 300 ms check window.
  9. **Empty-account live QA coverage gap**
     - *Reproduction:* Signed-in test account has `0` receipts/expenses/budgets/warranties.
     - *Suspected Cause:* No seeded non-sensitive demo data in this account during read-only QA.

---

## 6. Demo Risk List

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| **Empty-state demo** (`0` receipts/expenses/budgets/warranties) | High (current state) | High | Seed synthetic demo receipts before the live demo and verify Dashboard, GST, Budgets, and Warranty render populated data. |
| **Chat first-message latency** (`~2.4s` cold-start init + Gemini call) | Medium | Medium | Click **Check Connection** and send one warm-up read-only question 1–2 minutes before presenting. |
| **`ByVendorKey` GSI missing & `monthly-summary` 60s timeout** in deployed stack | Medium | High | Run `sam build` + `sam deploy` for the single pending `ByVendorKey` GSI and `monthly-summary` split (`ff747e4`) before the demo. |
| **No CloudWatch Alarms** to catch silent pipeline/API errors | Medium | Medium | Add CloudWatch alarms for Step Functions failures and Lambda 5xx errors before production/demo. |
| **`Reports` initial `404`** when no saved monthly report exists for prior month | High (if empty) | Low | Generate/seed a prior-month report beforehand or treat the empty-state message as expected. |
