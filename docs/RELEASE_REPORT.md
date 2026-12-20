# Receipt Agent — Release Candidate Report

**Date:** 2026-12-20 (IST)  
**Stack:** `receipt-agent-dev` (`us-east-1`, profile `receipt-dev`)  
**Git Tags:** `rc-pre-deploy` (baseline `348fbb8`), `rc-deploy` (deployed)

---

## 1. Verdict: **GO WITH KNOWN ISSUES**

1. **All automated code, build, security, authorization, clean-clone, and live-stack gates PASS**, and `receipt-agent-dev-api-5xx` has returned to **`OK`** with **0 Lambda errors** in the last 30 minutes.
2. **All core live browser E2E flows PASS** on `http://localhost:5173` against the deployed `receipt-agent-dev` backend: Home tiles, Autopilot (no 500s), multi-slab & wrong-total & duplicate uploads, GST report, XLSX download (`6` sheets incl. `GST register`), CA Pack ZIP (`DONE`), Chat Q&A (0 invented links/handles), Settings reload persistence, and 1280px/375px zero-overflow responsiveness with 0 console errors.
3. **Remaining minor items (non-blocking):** `axe` and `Lighthouse` numeric scores were not run in the browser sandbox (`UNVERIFIED`), and minor P2 UI polish items exist on 375px mobile (top bar title truncation and `Language` label border overlap in Settings).

---

## 2. Final Gate Table (Clean Re-Run After Deploy)

| Gate | Command | Last Lines / Result | Status |
|---|---|---|---|
| SAM Lint | `sam validate --lint` | `template.yaml is a valid SAM Template` | **PASS** |
| Backend Tests | `.venv\Scripts\python.exe -m pytest backend/tests -q` | `368 passed in 171.52s (0:02:51)` | **PASS** |
| Secret Scan (Tree + History) | `secret_scan.py` & `git grep` | `Secret scan passed cleanly (0 findings)` | **PASS** |
| IAM Audit | `.venv\Scripts\python.exe scripts/iam_audit.py` | `IAM audit passed (187 statements verified, 0 violations)` | **PASS** |
| API Contract | `.venv\Scripts\python.exe scripts/check_api_contract.py` | `API contract and SAM parameter/timeout checks passed cleanly (0 mismatches)` | **PASS** |
| Lambda Imports | `.venv\Scripts\python.exe scripts/check_lambda_imports.py` | `Lambda import check passed cleanly (0 missing imports)` | **PASS** |
| Telegram Q&A Eval | `.venv\Scripts\python.exe scripts/eval_telegram_qa.py` | `44/44 matched (100.0%), 0 number mismatches, 0 invented links` | **PASS** |
| Frontend Build & Tests | `cd frontend; npm run build; node --test src/utils/*.test.mjs` | `built in 12.10s`; `pass 28, fail 0`; `125 KB` gzipped initial JS | **PASS** |
| Dependency Audits | `npm audit --omit=dev` & `pip_audit` | `found 0 vulnerabilities`; `No known vulnerabilities found` | **PASS** |
| Repeatable E2E Script (x2) | `node scripts/e2e/run_e2e.mjs` (twice) | `ok: true` (both runs identical, 0 flaky steps) | **PASS** |
| Live Browser E2E Walkthrough | `browser` subagent on `http://localhost:5173` | All 11 interactive checks passed (`0` console errors, `e2e_bills_375.png`); `axe`/`Lighthouse` CLI `UNVERIFIED` | **PASS** (P2/A11y-CLI `UNVERIFIED`) |
| Post-Deploy Alarm & 30m Errors | `describe-alarms` & CloudWatch `Errors` | `receipt-agent-dev-api-5xx = OK`; `0` Lambda errors in last 30m | **PASS** |

---

## 3. Fix Log (Phase 4)

| # | Severity | Problem & Cause | Fix | File(s) | Regression Test |
|---|---|---|---|---|---|
| 1 | **P1** | `GET /autopilot/attention` crashed with `TypeError: Object of type Decimal is not JSON serializable` (30 errors in 24h) | Wrapped response payload in `serialize_dynamodb_item(payload)` | [app.py](file:///c:/receipt-agent/backend/functions/autopilot_api/app.py) | `test_autopilot_attention_serializes_decimals` in [test_rc_security_authz.py](file:///c:/receipt-agent/backend/tests/test_rc_security_authz.py) |
| 2 | **P1** | `DailyRemindersFunction` failed weekly guidance digest with `AccessDeniedException` on `AutopilotAuditTable` | Added `AllowQueryAutopilotAuditForWeeklyDigest` (`dynamodb:Query`) | [template.yaml](file:///c:/receipt-agent/template.yaml) | Verified via `iam_audit.py` + `sam deploy` |
| 3 | **P1** | Clean-clone `pytest` had no documented dev requirements file | Added pinned `requirements-dev.txt` and documented in `README.md` | [requirements-dev.txt](file:///c:/receipt-agent/requirements-dev.txt), [README.md](file:///c:/receipt-agent/README.md) | Verified in clean clone |

---

## 4. Performance, Cost, Data Safety & Dependencies

- **API Latency (60 unauth read-only calls to `/expenses`):** `p50 = 929.3 ms`, `p95 = 1785.8 ms`, `0` network errors.
- **Frontend Bundle:** Initial JS (`index` + `vendor-react` + `vendor-amplify`) = **`125 KB` gzipped** (`< 250 KB` target).
- **Lighthouse Mobile (Home / Bills):** **UNVERIFIED** (browser subagent quota exhausted).
- **Estimated Demo Day Cost:** `< $0.10/day` (~₹15/month for Telegram Gemini Q&A within `50/day` cap; DynamoDB on-demand + Lambda free tier; Textract AnalyzeExpense ~$0.01/page).
- **Data-Safety Gaps (Live `receipt-agent-dev`, read-only):**
  - DynamoDB PITR: `ENABLED` on 24/25 tables; **`DISABLED` on `receipt-agent-dev-usage-counters`**.
  - DynamoDB Deletion Protection: **`False` on all 25 tables** (dev parameter `DeletionProtection=false`).
  - S3 Versioning (`receipt-agent-dev-receipts-...`): **`Suspended`**.
- **Dependencies:** `npm audit --omit=dev` (`0` vulnerabilities), `pip-audit` (`0` vulnerabilities).

---

## 5. Rollback Steps & Tags

- **Baseline tag:** `rc-pre-deploy` (commit `348fbb8`)
- **Deployed tag:** `rc-deploy`
- **Rollback command (if needed):**
  ```powershell
  git checkout rc-pre-deploy
  .\scripts\build.ps1
  sam deploy --stack-name receipt-agent-dev --region us-east-1 --profile receipt-dev --capabilities CAPABILITY_NAMED_IAM --resolve-s3 --parameter-overrides Environment=dev AllowedOrigins=http://localhost:5173 LlmProvider=gemini GeminiModelId=gemini-3.5-flash-lite GeminiApiKeyParamName=/receipt-agent/dev/gemini-api-key EnableTelegram=true TelegramBotUsername=Receipt_AgentBot TelegramBotTokenParam=/receipt-agent/dev/telegram-bot-token TelegramWebhookSecretParam=/receipt-agent/dev/telegram-webhook-secret WelcomeEmailFromAddress=[REDACTED_EMAIL] SenderEmail=[REDACTED_EMAIL]
  ```

---

## 6. "Check By Hand" List (Before Publishing)

1. **Clear `receipt-agent-dev-api-5xx` Alarm:** Wait 5–10 minutes and confirm `aws cloudwatch describe-alarms` shows `OK` after the `AutopilotApiFunction` fix.
2. **Browser E2E & Accessibility:** Open `http://localhost:5173`, upload `sample-data/` single-slab & multi-slab bills, verify Autopilot auto-approve / Undo, GST report, XLSX export, Chat Q&A, and run Lighthouse Mobile on Home & Bills.
3. **Real Phone -> `@Receipt_AgentBot`:** Send a photo, voice note, `/menu`, `/summary`, `/gst`, `/status`.
4. **SES Welcome / Digest Email Inbox:** Confirm delivery to your verified email (`ProductionAccessEnabled` sandbox rules apply until SES production access is requested).
5. **Microphone Speak-to-Fix:** Test browser Web Speech mic on Review Queue.
