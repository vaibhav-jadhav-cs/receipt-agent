# Live Write & Paid API Test Plan (`receipt-agent-dev`)

> **WARNING — DO NOT RUN AUTOMATICALLY:** Every step below either writes/deletes AWS resources/data or calls paid AWS/LLM APIs (`Textract`, `Gemini`, `Bedrock`, `SES`). Nothing in this plan has been executed.
>
> **Repository Status Gap:** `Feature 11` (`EnableSmokeClient`, `smoke_test.py`, `load_check.py`, `make_sample_receipts.py`, `EnableTelegram`, `set_telegram_webhook.py`) is **not yet implemented** on `master`. Steps marked `[PENDING FEATURE 11]` are blocked until Feature 11 is built and deployed.

---

## Global Prerequisites
- Deployed stack `receipt-agent-dev` in `us-east-1` with `--profile receipt-dev` and latest `sam deploy` applied (including Feature 10 & QA local fixes).
- Valid Cognito test user `sub` (`COGNITO_SUB`):
  ```powershell
  C:\Program` Files\Amazon\AWSCLIV2\aws.exe cognito-idp list-users `
    --user-pool-id us-east-1_ZG6MX201Y `
    --profile receipt-dev --region us-east-1 `
    --query "Users[].{Username:Username,Sub:Attributes[?Name=='sub'].Value|[0]}"
  ```
- Active virtual environment Python: `.\.venv\Scripts\python.exe`.

---

## Step 1: End-to-End Smoke Test `[PENDING FEATURE 11]`
- **Status:** Blocked — `EnableSmokeClient` parameter and `scripts/smoke_test.py` do not exist in the repo yet.
- **Exact phrase to authorize once Feature 11 is built:** `"run live test: step 1 smoke test"`
- **Planned Sequence:**
  1. Build with `.\scripts\build.ps1`.
  2. Redeploy with `EnableSmokeClient=true` (restoring `ALLOW_USER_PASSWORD_AUTH` cleanly).
  3. Run `.\.venv\Scripts\python.exe scripts\smoke_test.py --stack-name receipt-agent-dev --profile receipt-dev --region us-east-1`.
  4. Immediately redeploy with `EnableSmokeClient=false` so smoke-test auth client mode is disabled again.
- **Expected Output:** Sign-in -> presigned S3 upload -> `ProcessReceipt` completion (`EXTRACTED`/`PROCESSED`) -> `GET /expenses/{id}` -> `PATCH` -> `DELETE` smoke cleanup exits `0`.
- **Estimated Cost:** ~\$0.01–\$0.03 (1 Textract `AnalyzeExpense` call + minimal DynamoDB/Lambda/Gemini calls).
- **Cleanup:** Delete temporary test user/receipt item if smoke script exits early; ensure `EnableSmokeClient=false` redeploy runs even on failure.

---

## Step 2: Concurrency & Throttle Load Check `[PENDING FEATURE 11]`
- **Status:** Blocked — `scripts/load_check.py` does not exist in the repo yet.
- **Exact phrase to authorize once Feature 11 is built:** `"run live test: step 2 load check"`
- **Planned Sequence:** Run `.\.venv\Scripts\python.exe scripts\load_check.py --stack-name receipt-agent-dev --profile receipt-dev --region us-east-1`.
- **Expected Output:** Concurrent read requests pass `< 2s` p95 with zero 5xx errors; intentional burst above `ApiThrottleRate` triggers clean `429` throttling.
- **Estimated Cost:** < \$0.01 (API Gateway + Lambda invocations + DynamoDB reads only).
- **Cleanup:** None required for read-only endpoints; clean any synthetic receipts if upload load is enabled.

---

## Step 3: Synthetic Sample Receipts & Extraction Check `[PENDING FEATURE 11 FOR GENERATOR]`
- **Status:** `scripts/make_sample_receipts.py` is not built yet; `sample-data/` currently contains `README.md` and `sample_receipt_1..3.expected.json` (add matching synthetic `.jpg`/`.png`/`.pdf` bill files first, or build `make_sample_receipts.py`). Once matching image files exist:
- **Exact phrase to authorize:** `"run live test: step 3 extraction eval"`
- **Prerequisites:** At least one `<name>.jpg|png|pdf` with sibling `<name>.expected.json` under `sample-data/`.
- **Exact Command:**
  ```powershell
  .\.venv\Scripts\python.exe scripts\eval_extraction.py --sample-dir sample-data --profile receipt-dev --region us-east-1 --confirm-cost
  ```
- **Expected Output:** Per-field match rates and mean Textract confidence for original vs OCR-preprocessed images, exit code `0`. Writes **zero** rows to DynamoDB or S3.
- **Estimated Cost:** \$0.01 per Textract `AnalyzeExpense` page x 2 variants (original + preprocessed).
- **Cleanup:** None needed in AWS; optional cleanup of generated local synthetic images under `sample-data/`.

---

## Step 4: Seed Demo Data & Verify Read-Only Analytics/Delete-Demo Cleanup
- **Exact phrase to authorize:** `"run live test: step 4 seed demo data"` (and `"run live test: step 4 delete demo data"` to clean up).
- **Prerequisites:** Target Cognito user `sub`.
- **Exact Commands:**
  ```powershell
  # 4a. Seed 6 months of tagged isDemo=true expenses/budgets/warranties/prices
  .\.venv\Scripts\python.exe scripts\seed_demo_data.py --user-id <COGNITO_SUB> --months 6 --profile receipt-dev --region us-east-1 --confirm

  # 4b. Cleanup ONLY isDemo=true records when done
  .\.venv\Scripts\python.exe scripts\delete_demo_data.py --user-id <COGNITO_SUB> --profile receipt-dev --region us-east-1 --confirm
  ```
- **Expected Output:** Seeds deterministic Indian expenses, GST breakups, budgets, warranties, and price history tagged `isDemo=true`; cleanup removes only `isDemo=true` items leaving real user data intact.
- **Estimated Cost:** < \$0.02 (DynamoDB on-demand writes/deletes; zero LLM/Textract calls).
- **Cleanup:** Run `delete_demo_data.py` with `--confirm`.

---

## Step 5: AI Model Evaluation Harnesses (`categorisation`, `voice_edit`, `chat`)
- **Exact phrase to authorize:** `"run live test: step 5 eval harnesses"`
- **Prerequisites:** Active `LlmProvider=gemini` key at `/receipt-agent/dev/gemini-api-key` in SSM (`us-east-1`) or approved Bedrock model IDs.
- **Exact Commands:**
  ```powershell
  # 5a. Categorisation agent accuracy & prompt-injection eval
  .\.venv\Scripts\python.exe scripts\eval_categorisation.py --provider gemini --model-id gemini-2.5-flash --profile receipt-dev --region us-east-1

  # 5b. Speak-to-fix Hinglish/Devanagari/ASRL/injection eval (42 cases)
  .\.venv\Scripts\python.exe scripts\eval_voice_edit.py --provider gemini --model-id gemini-2.5-flash --profile receipt-dev --region us-east-1

  # 5c. Chat Q&A numeric faithfulness eval (requires target userId / demo data)
  .\.venv\Scripts\python.exe scripts\eval_chat.py --provider gemini --model-id gemini-2.5-flash --profile receipt-dev --region us-east-1
  ```
- **Expected Output:** Accuracy report >= target thresholds, 0 prompt-injection breaches, token counts logged, exit code `0`.
- **Estimated Cost:** ~\$0.05–\$0.25 total on Gemini Flash (depends on free-tier quota vs billed calls).
- **Cleanup:** Read-only against local eval fixtures / DynamoDB reads; zero S3/DynamoDB mutations.

---

## Step 6: Throwaway Second-Account Privacy Export & Permanent Account Deletion Test
- **Exact phrase to authorize:** `"run live test: step 6 account deletion test"`
- **Prerequisites:** Create a **brand-new disposable second Cognito user** (never your primary account), sign in with that disposable user at `http://localhost:5173`, upload 1 synthetic receipt, and add 1 manual subscription + 1 budget.
- **Procedure:**
  1. Go to `Settings -> Privacy & data`, click **Download my data**, wait for `DONE`, and verify ZIP contents contain `tables/*.json` and `uploads/...`.
  2. In Danger Zone, check **"Also permanently delete my login account"**, type `DELETE MY DATA`, click **Delete my data permanently**.
  3. Immediately confirm another write action (`POST /categories`) returns HTTP `423 ACCOUNT_DELETING`.
  4. Wait for 90s two-pass verification to reach `DONE` and auto-sign-out.
- **Expected Output:** Zero DynamoDB rows across all 17 tables for that disposable `sub`, zero S3 objects/versions under all 4 prefixes (`uploads/`, `processed/`, `vault/`, `exports/`), and `aws cognito-idp admin-get-user` returns `UserNotFoundException`.
- **Estimated Cost:** ~\$0.01 (1 upload + async worker run).
- **Cleanup:** Self-cleaning (account & all data are permanently erased).

---

## Step 7: Telegram Staged Enablement (Optional) `[PENDING FEATURE 11]`
- **Status:** Blocked — `EnableTelegram` SAM parameter, webhook Lambda, and `scripts/set_telegram_webhook.py` are not built yet.
- **Exact phrase to authorize once Feature 11 is built:** `"run live test: step 7 telegram enablement"`
- **Planned Sequence:** Store bot token & webhook secret in SSM SecureString, redeploy with `EnableTelegram=true`, run `scripts/set_telegram_webhook.py --profile receipt-dev --region us-east-1`, link throwaway user via UI code, test `/start`, receipt photo upload, and `/summary`.
- **Estimated Cost:** ~\$0.01 per test message/photo.
- **Cleanup:** Unlink chat in Settings or redeploy with `EnableTelegram=false`.

---

## Step 8: Amazon SES Test Email Verification
- **Exact phrase to authorize:** `"run live test: step 8 ses test email"`
- **Prerequisites:** Verified `SenderEmail` identity in Amazon SES (`us-east-1`), plus verified recipient email if SES account is in Sandbox mode; deploy with `SenderEmail=<verified-email>`.
- **Procedure (UI or Authenticated API):** Open `Settings -> Reminders` in the signed-in browser UI and click **Send test email** (`POST /me/prefs/test-email`).
- **Expected Output:** UI displays `"Test email sent to your verified Cognito email address"` (`emailStatus: SENT`), or `"SES_REJECTED"` cleanly if sandbox recipient verification is missing.
- **Estimated Cost:** < \$0.001 (1 SES email).
- **Cleanup:** None required.
