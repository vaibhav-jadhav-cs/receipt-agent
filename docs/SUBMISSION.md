# Receipt Agent — Final Submission

## Live Demo

- **Public URL:** https://main.d1cbeqf2fvqn5t.amplifyapp.com
- **Frontend Hosting:** AWS Amplify Hosting (`main` branch, SPA rewrite configured)
- **Sign-Up:** Sign up directly with any email address; a verification code is emailed to you via Cognito/SES.
- **Environment Note:** Runs on an AWS `dev` serverless stack (`us-east-1`) with per-user daily quotas for AI chat, categorisation, vision fallback, and CA pack generation.

## Key Capabilities

- **Upload & Extraction Pipeline:** Cognito JWT authentication, presigned S3 upload, Step Functions (`ProcessReceipt`), Amazon Textract `AnalyzeExpense`, multi-slab GST extraction, LLM vision fallback, and duplicate detection.
- **Autopilot & Human Review:** Deterministic policy engine (`SAFE` / `FULL` / `OFF`) with 30-day one-tap undo, audit log, soft GSTIN verification warnings, and split-view Review Queue.
- **CA Filing Exports & Accountant Pack:** 6-sheet CA Filing Excel workbook (`Summary`, `Purchase_Register_GSTR2B`, `Expenses_NonStock`, `Credit_Debit_Notes`, `GSTR3B_Summary`, `HSN_Summary`) with live `SUM`/`SUMIFS` formulas, Tally/Busy CSV import, renamed bill folders (`02_Purchase_Bills/`, `03_Expense_Bills/`), and `README_FOR_CA.txt`.
- **Natural-Language Analytics & Assistant:** "Model plans, code computes" assistant using `Decimal` math in `Asia/Kolkata`, adaptive spending guidance, price watch, budgets, subscriptions, warranty vault, and optional Telegram bot (`@Receipt_AgentBot`) integration.
