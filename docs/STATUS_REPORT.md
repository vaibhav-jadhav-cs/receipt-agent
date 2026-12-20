# Receipt Agent — Project Status Report

**Audit Date:** 2026-12-19  
**Mode:** Strictly Read-Only (no code modified, no deploys, no secrets inspected)

---

## 1. Feature Inventory

| Feature | Status | Evidence |
|---|---|---|
| Auth (Cognito) | **DONE** | `template.yaml` (`CognitoUserPool`, `CognitoUserPoolClient`, `CognitoAuthorizer`), `frontend/src/pages/Login.jsx`, `backend/functions/welcome_email/app.py`, `backend/tests/test_welcome_email.py` |
| Upload & Textract pipeline | **DONE** | `backend/functions/presign_upload/app.py`, `mark_uploaded/app.py`, `extract_textract/app.py`, `preprocess/app.py`, `backend/statemachine/process_receipt.asl.json`, `frontend/src/pages/Upload.jsx`, `Receipts.jsx`, `test_pipeline.py` |
| Validation & review queue | **DONE** | `backend/functions/validate/app.py`, `review_api/app.py`, `common/python/validation.py`, `frontend/src/pages/ReviewQueue.jsx`, `ExpenseReview.jsx`, `test_validation.py`, `test_review_api.py` |
| LLM fallback | **DONE** | `backend/functions/extract_bedrock_vision/app.py`, `merge_results/app.py`, `common/python/llm_provider.py`, `common/python/merge.py`, `test_bedrock_vision.py`, `test_llm_provider.py`, `test_merge.py` |
| Categorisation that learns | **PARTIAL** | `backend/functions/categorize_agent/app.py`, `categories_api/app.py`, `common/python/vendor_key.py`, `test_categorize_agent.py`; `ByVendorKey` GSI on `ExpensesTable` is commented out in `template.yaml` (line 461) |
| Analytics & dashboard | **DONE** | `backend/functions/analytics_api/app.py`, `common/python/analytics.py`, `frontend/src/pages/Dashboard.jsx`, `AccessibleChart.jsx`, `test_analytics_and_tools.py` |
| Chat agent | **DONE** | `backend/functions/chat_agent/app.py`, `drafts_api/app.py`, `frontend/src/pages/Chat.jsx`, `test_chat_agent.py`, `test_drafts_and_chat_v2.py` |
| Insights | **DONE** | `backend/functions/compute_insights/app.py`, `frontend/src/pages/Insights.jsx`, `test_insights_engine.py` |
| GST breakup | **DONE** | `common/python/parsing.py`, `common/python/validation.py`, `frontend/src/pages/GstReport.jsx`, `scripts/backfill_tax_breakup.py`, `test_parsing.py`, `test_backfill_tax_breakup.py` |
| Exports (CSV/XLSX) | **DONE** | `backend/functions/export/app.py`, `frontend/src/pages/Export.jsx`, `test_exports.py` |
| Tags / notes / search / budgets | **DONE** | `backend/functions/list_expenses/app.py`, `budgets_api/app.py`, `frontend/src/pages/Expenses.jsx`, `Budgets.jsx`, `test_organise_and_search.py`, `test_budgets_and_feature2_analytics.py` |
| Speak-to-fix | **DONE** | `backend/functions/voice_edit/app.py`, `frontend/src/components/SpeakToFix.jsx`, `frontend/src/utils/voiceEdit.js`, `test_voice_edit.py` |
| Warranty vault | **DONE** | `backend/functions/enrich/app.py`, `create_warranty_items/app.py`, `warranty_api/app.py`, `frontend/src/pages/Warranty.jsx`, `test_warranty.py` |
| Refunds & payment method | **DONE** | `backend/functions/enrich/app.py`, `analytics_api/app.py`, `frontend/src/pages/ExpenseReview.jsx`, `Expenses.jsx`, `test_refunds_and_payment_method.py` |
| Price memory | **DONE** | `backend/functions/record_prices/app.py`, `prices_api/app.py`, `common/python/item_key.py`, `frontend/src/pages/PriceWatch.jsx`, `test_price_memory.py` |
| Monthly summary & alerts | **DONE** | `backend/functions/monthly_summary/app.py`, `daily_reminders/app.py`, `user_prefs/app.py`, `frontend/src/pages/Reports.jsx`, `Settings.jsx`, `test_monthly_summary_and_notifications.py` |
| Bulk upload | **DONE** | `backend/functions/presign_upload/app.py`, `get_receipt/app.py`, `frontend/src/pages/Upload.jsx`, `utils/uploadQueue.js`, `utils/imageCompress.js`, `test_upload_and_preprocess.py` |
| Accountant pack | **DONE** | `backend/functions/jobs_api/app.py`, `jobs_worker/app.py`, `frontend/src/pages/Export.jsx`, `test_accountant_pack.py` |
| Subscriptions | **DONE** | `backend/functions/subscriptions_api/app.py`, `frontend/src/pages/Subscriptions.jsx`, `test_subscriptions.py` |
| Privacy export / delete | **DONE** | `backend/functions/jobs_api/app.py`, `jobs_worker/app.py`, `frontend/src/pages/Settings.jsx`, `test_privacy_and_deletion.py` |
| Telegram bot (optional) | **DONE** | `backend/functions/telegram_webhook/app.py`, `telegram_link_api/app.py`, `backend/config/public_routes.json`, `frontend/src/pages/Settings.jsx`, `scripts/set_telegram_webhook.py`, `test_telegram_webhook.py` *(not yet deployed)* |
| Observability | **PARTIAL** | `template.yaml` has `ProcessReceiptLogGroup` (`RetentionInDays: 14`), Step Functions X-Ray `Tracing: Enabled: true` + `Logging: ALL`, and `JsonFormatter`/`safe_log` in `common/python/utils.py`; **0** `AWS::CloudWatch::Alarm` resources defined |
| Chat anti-hallucination guard (`app_help` + `@handles`/URL/email output guard) | **MISSING** | `backend/functions/chat_agent/app.py` has `redact_error_message` and data `@tool` functions, but **no** `app_help` tool and **no** output guard filtering `@handles`, URLs, or emails in assistant replies |

---

## 2. Frontend vs API Contract (`scripts/check_api_contract.py`)

- **Backend HttpApi routes:** `68`
- **Frontend API calls:** `68`
- **Mismatches:** `0`
- **Unused backend routes (by frontend):** `1` — `POST /telegram/webhook` (`TelegramWebhookFunction`, intentionally invoked by Telegram servers rather than the web frontend).

---

## 3. Local Verification Results

| Check | Result | Details |
|---|---|---|
| `.\.venv\Scripts\python.exe -m pytest backend/tests -q` | **PASSED** | `284 passed` in `106.20s` |
| `cd frontend && npm run build` | **PASSED** | `✓ built in 11.08s` (`dist/assets/index-CMPnFK5B.js` 1,165.79 kB — Vite chunk size warning > 500 kB) |
| `.\.venv\Scripts\python.exe scripts/secret_scan.py` | **PASSED** | `0 findings` |
| `.\.venv\Scripts\python.exe scripts/iam_audit.py` | **PASSED** | `150 statements verified, 0 violations` |
| `.\.venv\Scripts\python.exe scripts/check_api_contract.py` | **PASSED** | `0 mismatches` (`68` routes) |
| `sam validate --lint` | **PASSED** | `C:\receipt-agent\template.yaml is a valid SAM Template` |

---

## 4. Known Gaps, TODOs & New-User Friction

1. **No `TODO`/`FIXME` in first-party code:** `0` matches across `backend/functions`, `backend/layers/common`, and `frontend/src`.
2. **Missing Chat Anti-Hallucination Guard:** `chat_agent/app.py` lacks an `app_help` tool (for app/bot questions like `@ReceiptAgentBot`) and an output guard stripping/blocking hallucinated `@handles`, URLs, or emails.
3. **Commented-Out `ByVendorKey` GSI:** `ExpensesTable` in `template.yaml` (line 461) has `ByVendorKey` commented out after an earlier multi-GSI CloudFormation update error, while IAM policies (lines 1181, 1463, 3015) still reference it.
4. **Placeholder Bedrock Defaults:** `BedrockModelId`, `CategorizerModelId`, and `ChatModelId` default to `PLACEHOLDER_SET_*` in `template.yaml` (lines 52, 59, 66); deploying with `LlmProvider=bedrock` without overriding them will fail model calls.
5. **SES Sandbox & Empty Sender Defaults:** `SenderEmail` and `WelcomeEmailFromAddress` default to `""`. When set in an SES Sandbox account, new users whose email is not SES-verified will hit `MessageRejected` (handled gracefully without blocking signup, per `welcome_email/app.py`).
6. **Zero CloudWatch Alarms:** No `AWS::CloudWatch::Alarm` resources exist in `template.yaml`.
7. **Live Deployed Data:** Earlier live QA (`docs/QA_LIVE_REPORT.md`) noted the deployed demo account had `0` seeded receipts/expenses; a brand-new user starts with an empty dashboard until they upload bills or run `seed_demo_data.py`.

---

## 5. Deploy Readiness & Pending Local Changes

Since the last deployed stack (`receipt-agent-dev`), the following local commits and uncommitted changes exist and **require a `sam build` + `sam deploy`**:
- **Recent local UI commits (not pushed; frontend runs locally on Vite, though `Settings.jsx` & `client.js` now call new `/me/telegram` backend routes):**
  - `72dc1a3`..`656055a` & `203b3ab`..`348fbb8` (Fintech UI restyle across `AppShell`, `Login`, `Dashboard`, `Upload`, `Expenses`, `ExpenseReview`, `Chat`, `EmptyState`).
- **Uncommitted backend & frontend additions (must be deployed for live backend parity):**
  - `template.yaml`, `backend/config/public_routes.json` — `TelegramLinksTable`, `TelegramLinkCodesTable`, `TelegramLinkApiFunction` (`/me/telegram`, `/me/telegram/link-code`, `DELETE /me/telegram`), `TelegramWebhookFunction` (`POST /telegram/webhook` + S3/DynamoDB receipt upload), `WelcomeEmailFunction` (`CognitoUserPool` `PostConfirmation` trigger + `WelcomeEmailFromAddress`).
  - `backend/functions/telegram_webhook/`, `backend/functions/telegram_link_api/`, `backend/functions/welcome_email/`
  - `frontend/src/api/client.js`, `frontend/src/pages/Settings.jsx` (Telegram Bot link/disconnect UI)
  - `scripts/set_telegram_webhook.py`, `backend/tests/test_telegram_webhook.py`, `backend/tests/test_welcome_email.py`
  - **Post-deploy step required:** Run `scripts/set_telegram_webhook.py --drop-pending-updates` after `sam deploy` so Telegram registers `POST {ApiUrl}/telegram/webhook`.
