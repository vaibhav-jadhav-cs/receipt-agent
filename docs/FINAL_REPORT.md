# Receipt Agent — Final Readiness Report

## 1. Verdict: **READY WITH WARNINGS**
All 341 backend tests (84% common-layer coverage), 13 frontend tests, `sam validate --lint`, `sam build`, `secret_scan.py`, `iam_audit.py`, and `check_api_contract.py` pass with zero errors. No `Policies` transform or `Ref`/`GetAtt` bugs remain in `template.yaml`. **Warnings before deploy:** (1) `ExpensesTable` has 3 GSIs (`ByDupHash`, `ByVendorKey`, `ByDate`)—ensure the existing stack only adds ≤1 new GSI per update; (2) pass `LlmProvider=gemini` (default `bedrock` uses `PLACEHOLDER_*` IDs) and verify SSM parameters exist; (3) `Payables` (Phase 1) has backend APIs + tests only, no frontend page yet.

---

## 2. Feature Check by Importance

| Tier | Feature | Status | Evidence |
| :--- | :--- | :--- | :--- |
| **T1** | 1. Auth (Cognito sign-up/login + forgot password) | DONE | `template.yaml` UserPool, `Login.jsx`, `welcome_email/app.py`, `test_welcome_email.py` |
| **T1** | 2. Upload (photo/PDF) -> Textract pipeline | DONE | `presign_upload/app.py`, `process_receipt.asl.json`, `extract_textract/app.py`, `Upload.jsx`, `test_pipeline.py` |
| **T1** | 3. Validation + LLM fallback + review queue | DONE | `validate/app.py`, `extract_bedrock_vision/app.py`, `ReviewQueue.jsx`, `ExpenseReview.jsx`, `test_validation.py` |
| **T1** | 4. Categorisation that learns | DONE | `categorize_agent/app.py`, `categories_api/app.py`, `vendor_key.py`, `test_categorize_agent.py` |
| **T1** | 5. Dashboard & analytics | DONE | `analytics_api/app.py`, `analytics.py`, `Dashboard.jsx`, `test_analytics_and_tools.py` |
| **T1** | 6. Chat agent + anti-hallucination guard | DONE | `chat_agent/app.py` (`app_help` + output guard), `Chat.jsx`, `test_chat_agent.py` |
| **T1** | 7. Expenses list, edit & search | DONE | `list_expenses/app.py`, `review_api/app.py`, `Expenses.jsx`, `test_organise_and_search.py` |
| **T2** | 8. GST breakup + GST report | DONE | `parsing.py`, `validation.py`, `GstReport.jsx`, `test_parsing.py` |
| **T2** | 9. Exports + accountant pack (CSV/XLSX/ZIP) | DONE | `export/app.py`, `jobs_worker/app.py`, `pack_builder.py`, `Export.jsx`, `test_accountant_pack.py` |
| **T2** | 10. Speak-to-fix | DONE | `voice_edit/app.py`, `editable_fields.py`, `ExpenseReview.jsx`, `test_voice_edit.py` |
| **T2** | 11. Warranty vault | DONE | `warranty_api/app.py`, `create_warranty_items/app.py`, `Warranty.jsx`, `test_warranty.py` |
| **T2** | 12. Price memory / price watch | DONE | `prices_api/app.py`, `record_prices/app.py`, `PriceWatch.jsx`, `test_price_memory.py` |
| **T2** | 13. Insights & monthly summary | DONE | `compute_insights/app.py`, `monthly_summary/app.py`, `Insights.jsx`, `Reports.jsx`, `test_insights_engine.py` |
| **T2** | 14. Telegram bot (link, commands, uploads) | DONE | `telegram_webhook/app.py`, `telegram_link_api/app.py`, `Settings.jsx`, `test_telegram_webhook.py` |
| **T2** | 15. Supplier credit / udhaar tracker | PARTIAL | Phase 1 backend only (`payables_api/app.py`, `payables_ledger.py`, `test_payables_phase1.py`); no frontend UI yet |
| **T2** | 16. Adaptive guidance | DONE | `guidance_engine.py`, `analytics_api/app.py`, `Dashboard.jsx`, `daily_reminders/app.py`, `test_adaptive_guidance.py` |
| **T2** | 17. One-tap batch outputs (GST/Reimburse/Split) | DONE | `one_tap_outputs.py`, `batches_api/app.py`, `Batches.jsx`, `test_one_tap_outputs.py` |
| **T3** | 18. Refunds + payment method | DONE | `refunds.py`, `enrich/app.py`, `test_refunds_and_payment_method.py` |
| **T3** | 19. Tags / notes / budgets | DONE | `budgets_api/app.py`, `organise.py`, `Budgets.jsx`, `test_budgets_and_feature2_analytics.py` |
| **T3** | 20. Subscriptions | DONE | `subscriptions_api/app.py`, `subscriptions.py`, `Subscriptions.jsx`, `test_subscriptions.py` |
| **T3** | 21. Bulk upload | DONE | `uploadQueue.js`, `UploadDropzone.jsx`, `preprocess/app.py`, `test_upload_and_preprocess.py` |
| **T3** | 22. Reminders & email digests | DONE | `daily_reminders/app.py`, `notify.py`, `test_monthly_summary_and_notifications.py` |
| **T3** | 23. Settings & notification preferences | DONE | `user_prefs/app.py`, `Settings.jsx` |
| **T4** | 24. Privacy export / delete | DONE | `jobs_api/app.py`, `jobs_worker/app.py`, `user_data_registry.py`, `test_privacy_and_deletion.py` |
| **T4** | 25. Security (isolation, injection, rate limits) | DONE | `test_security_hardening.py`, `test_fuzz_properties.py`, `iam_audit.py` |
| **T4** | 26. Observability (alarms, logs, X-Ray) | DONE | `template.yaml` (CloudWatch alarms + SNS + Step Functions X-Ray/ALL logs) |
| **T4** | 27. Docs | DONE | `README.md`, `docs/{demo-script,one-tap-outputs,security,iam-audit,STATUS_REPORT,QA_LIVE_REPORT}.md` |
| **T4** | 28. UI polish | DONE | `tokens.css`, `base.css`, `components.css`, `AppShell.jsx`, `Logo.jsx`, `Icon.jsx`, `ShopAvatar.jsx` |

---

## 3. Local Checks & Test Results

| Check | Result | Details |
| :--- | :--- | :--- |
| `sam validate --lint` | PASS | `template.yaml` is a valid SAM template |
| `pytest backend/tests -q --cov=backend/layers/common/python` | PASS | **341 passed, 0 failed** (167.47s); **84%** coverage (7,732 stmts; lowest: `warranty.py` 71%, `item_key.py` 72%, `db.py` 76%) |
| `frontend`: `npm run build` | PASS | Built in 11.34s (`dist/assets/index-*.js` 1,188 kB) |
| `frontend`: `node --test src/utils/*.test.mjs` | PASS | **13 passed, 0 failed** (no `lint` script in `package.json`) |
| `python scripts/secret_scan.py` | PASS | 0 findings |
| `python scripts/iam_audit.py` | PASS | 168 statements verified, 0 violations |
| `python scripts/check_api_contract.py` | PASS | 0 mismatches (87 HttpApi routes, 79 frontend calls, 9 unused: 8 `/payables*` + `/telegram/webhook`) |
| `sam build --cached` | PASS | Build Succeeded in **13.33s** |
| Transform & Ref/GetAtt scan (`template.yaml`) | PASS | 0 `!If`/`NoValue` at top-level `Policies`, 0 missing `Ref`/`GetAtt` targets |

---

## 4. Findings: Blockers, Warnings & Nice-to-Have

- **BLOCKERS:** None (all local builds, tests, IAM, secret, and transform checks pass).
- **WARNINGS:**
  1. **DynamoDB GSI update limit (`template.yaml`, effort S):** `ExpensesTable` defines 3 GSIs (`ByDupHash`, `ByVendorKey`, `ByDate`). Adding >1 GSI in a single update fails CloudFormation; ensure existing stack already has `ByDupHash` and `ByDate` before deploying `ByVendorKey` (clean account creates all 3 fine).
  2. **SSM & LLM parameters (`template.yaml`, effort S):** Default `LlmProvider=bedrock` uses `PLACEHOLDER_*` model IDs. Deploy with `LlmProvider=gemini` and ensure `/receipt-agent/dev/gemini-api-key` (and Telegram SSM params if `EnableTelegram=true`) exist.
  3. **SES Sandbox (`template.yaml`, `welcome_email/app.py`, `daily_reminders/app.py`, effort S):** When `SenderEmail` / `WelcomeEmailFromAddress` are set in SES sandbox, unverified recipient emails fail silently (welcome email swallows errors; digests skip/fail safely). Leave empty to disable email cleanly.
  4. **Costs & schedules (`template.yaml`, effort S):** Two daily/monthly EventBridge schedules (`cron(0 9 * * ? *)`, `cron(0 9 1 * ? *)`), max Lambda memory 1024 MB (2 functions), `JobsWorker` ephemeral storage 2048 MB. All DynamoDB tables are on-demand (`PAY_PER_REQUEST`).
  5. **Uncommitted local changes (`git status`, effort S):** ~40 modified/untracked files exist locally; commit before deploying. `.env` and `docs/qa/screenshots/` are properly gitignored.
- **NICE-TO-HAVE:**
  1. **Payables Phase 2 frontend (`frontend/src/pages/`, effort M):** Add UI for the 8 `/payables*` routes.
  2. **Frontend `lint` & bundle code-splitting (`frontend/package.json`, effort S):** Add ESLint script and lazy-load heavy pages to reduce 1.19 MB bundle chunk.

---

## 5. Exact Deploy Order & Rollback

```powershell
# 1. Build (Windows-safe Linux wheels + SAM build)
.\scripts\build.ps1

# 2. Deploy (use placeholders for any secret/email; do NOT commit secrets)
sam deploy --stack-name receipt-agent-dev --region us-east-1 --profile receipt-dev `
  --capabilities CAPABILITY_IAM --resolve-s3 `
  --parameter-overrides `
    Environment=dev `
    AllowedOrigins=http://localhost:5173 `
    FrontendBaseUrl=http://localhost:5173 `
    LlmProvider=gemini `
    GeminiModelId=gemini-3.5-flash-lite `
    GeminiApiKeyParamName=/receipt-agent/dev/gemini-api-key `
    EnableTelegram=true `
    TelegramBotTokenParam=/receipt-agent/dev/telegram-bot-token `
    TelegramWebhookSecretParam=/receipt-agent/dev/telegram-webhook-secret `
    TelegramBotUsername=ReceiptAgentBot `
    SenderEmail="<VERIFIED_SES_EMAIL_OR_EMPTY>" `
    WelcomeEmailFromAddress="<VERIFIED_SES_EMAIL_OR_EMPTY>" `
    AlertEmail="<ALERT_EMAIL_OR_EMPTY>" `
    BatchMaxItems=100 `
    BatchQuietSeconds=90
```
- **Post-deploy:** (1) Register Telegram webhook: `python scripts/set_telegram_webhook.py` (with stack HTTP API URL); (2) Verify `SenderEmail` in SES (`us-east-1`) if using email; (3) Optional demo seed: `python scripts/seed_demo_data.py`.
- **Rollback:** CloudFormation automatic rollback on failed stack update, or redeploy previous git commit with `.\scripts\build.ps1` + `sam deploy`.

---

## 6. 10-Minute Live Smoke Test Checklist
1. **Auth:** Sign up a test user (or sign in) -> confirm Cognito login and Forgot Password flow.
2. **Upload & Pipeline:** Upload 1 sample bill on **Upload** -> confirm status transitions `UPLOADED` -> `PROCESSED`/`NEEDS_REVIEW`.
3. **Review & Speak-to-Fix:** Open **Review** -> test voice/text patch preview (do not save junk) and confirm edit/categorisation works.
4. **Dashboard & Adaptive Guidance:** Check **Dashboard** totals, "This week" guidance card, and "Why?" drawer.
5. **Chat:** Open **Chat** -> click **Check Connection**, ask *"What did I spend this month?"*, verify numbers match Dashboard and no fake `@handles`/URLs appear.
6. **GST & Export:** Open **GST** and **Export** -> preview GST register and download CSV/XLSX.
7. **One-Tap Batches:** Open **Batches** -> create batch, upload/attach bills from `scripts/make_sample_receipts.py`, run **CA GST Pack**, **Reimbursement**, and **Split**.
8. **Telegram (if enabled):** Settings -> **Connect Telegram Bot**, open `@ReceiptAgentBot`, send `/start <code>`, `/batch`, upload a photo, `/done`, `/insight`.

---

## 7. Demo Readiness Score: **9.0 / 10**
**Top 3 things that would raise it to 10/10:**
1. Deploy the pending local changes (`Batches`, `Adaptive Guidance`, `WelcomeEmail`, `ByVendorKey` GSI) and run the 10-minute live smoke test.
2. Commit the clean working tree locally so the deployed state matches git history.
3. Add a lightweight `Payables` (Udhaar) tab in the frontend (or keep it clearly scoped as API-ready).
