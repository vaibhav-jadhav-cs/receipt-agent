# Receipt Agent
### AI-Powered Receipt & Invoice Automation Platform

Receipt Agent is an AI-powered expense management and receipt automation platform designed for small businesses, freelancers, shop owners, and individuals.

It transforms physical receipts and digital invoices into structured financial records using AWS services, OCR, AI agents, and deterministic processing.

Beyond receipt extraction, it provides expense analytics, GST breakdowns, automated categorisation, conversational financial insights, warranty tracking, refund management, price monitoring, and accounting exports.

## Live Demo

| Resource | Details |
|---|---|
| **Live Application** | https://main.d1cbeqf2fvqn5t.amplifyapp.com
| **AWS Region** | `us-east-1` |
| **Authentication** | Amazon Cognito |
| **Storage** | Amazon S3 |
| **Processing** | AWS Step Functions |

**Getting Started:** Sign up using your email address and verify your account using the verification code sent to your inbox.

> **Demo Notice:** The application currently runs on a development AWS stack. AI features are subject to provider quotas, rate limits, and model availability.

---

## Key Features

### 1. Intelligent Receipt Processing
- Upload individual receipts or batches of up to 20 files.
- Extract invoice information using Amazon Textract AnalyzeExpense.
- AI-powered vision fallback for incomplete or low-confidence extraction.
- Extract vendor names, invoice dates, totals, GST details, and line items.
- Indian date format (DD/MM/YYYY) and INR amount normalisation.
- Receipt image bounding-box overlays for verification.
- Automatic duplicate detection using SHA-256 hashing.
- Manual review and correction workflow.

### 2. AI Expense Categorisation
- Automatically categorises expenses.
- Learns from user corrections and vendor history.
- Uses deterministic vendor rules to avoid unnecessary AI calls.
- Uses Strands Agents and Amazon Bedrock for unknown vendors.
- Supports custom user-defined categories.

### 3. Financial Analytics & GST Management
- Daily, monthly, and financial-year expense analytics.
- Indian financial year support (April–March).
- GST breakdown extraction: CGST, SGST, IGST, and CESS.
- Taxable value and tax consistency validation.
- Multi-currency support without mixing currencies.
- Category, tag, and expense-type analytics.
- Business and personal expense separation.

### 4. Conversational AI Financial Assistant

Ask questions about your expenses using natural language.

Examples:
- How much did I spend this month?
- Which vendor received the most money?
- Compare my spending with last month.
- Show my pending refunds.
- Which warranties are expiring?
- Explain why an expense was flagged.

**Technical capabilities:**
- Strands Agents on Amazon Bedrock.
- Read-only financial analysis tools.
- User-isolated queries.
- Structured chart and table responses.
- Conversation memory with 24-hour TTL.
- Maximum six tool calls per turn.

### 5. Expense Organisation & Search
- Custom tags and notes.
- Business and personal expense classification.
- Client and project tracking.
- Reimbursable expense management.
- Bulk expense updates.
- Advanced filters and keyword search.
- Pagination using secure opaque cursors.

### 6. Monthly Budgets & Spending Insights
- Create up to 30 monthly budgets.
- Category-specific and total spending limits.
- Budget utilisation tracking.
- Estimated month-end spending.
- Spending spike detection.
- Unusual transaction detection.
- Possible duplicate payment alerts.
- New vendor spending alerts.

### 7. Speak-to-Fix Voice Editing

Edit receipt information using voice commands.

Examples:
- Change the total to 1500.
- Set the vendor to Amazon.
- Mark this as a business expense.
- Add a grocery tag.

Features:
- English, Hindi, and Hinglish support.
- AI-powered structured field extraction.
- Deterministic command fallback.
- Interactive proposed changes.
- Confidence indicators and warnings.
- Manual approval before saving.
- 30-second undo functionality.

### 8. Warranty Vault & Reminders
- Automatically detect warranty-related information.
- Extract printed warranty details.
- AI suggestions for ambiguous warranty information.
- Preserve original receipt images.
- Store enhanced receipt copies.
- Track warranty expiration dates.
- Daily reminders for upcoming expirations.

### 9. Refund & Payment Tracking
- Detect invoices, credit notes, and returns.
- Identify payment methods such as UPI, cards, cash, and wallets.
- Suggest matching invoices for credit notes.
- Track pending refunds.
- Prevent over-refund linking.
- Calculate net spending after credit notes.

### 10. Price Memory & Price Watch
- Extract grocery product information from receipts.
- Normalise product names and pack sizes.
- Calculate unit prices per 100g, 100ml, or piece.
- Track historical product prices.
- Detect price increases.
- Identify potentially cheaper purchases.
- Manually merge or ignore product variants.

### 11. Reports & Accounting Exports

Generate accounting-ready reports.

**Supported formats:**
- Excel (.xlsx)
- CSV (.csv)
- PDF
- ZIP Accountant Pack

Exports include:
- Expense records.
- GST register.
- Line items.
- Category summaries.
- Business and personal expenses.
- Receipt originals.
- Missing receipt reports.

### 12. Subscription Management
- Automatically identify recurring payments.
- Detect weekly, monthly, quarterly, and yearly subscriptions.
- Track subscription price changes.
- Detect charges after cancellation.
- Pause, reactivate, ignore, or delete subscriptions.

### 13. Monthly Reports & Notifications
- Automated monthly expense summaries.
- Daily consolidated alert emails.
- Warranty expiration notifications.
- Budget alerts.
- Refund reminders.
- Subscription alerts.
- Optional AI-generated financial summaries with deterministic number validation.

### 14. Privacy & Data Management
- Export personal data.
- Permanently delete user data.
- User-specific DynamoDB records.
- S3 receipt and document management.
- Cognito authentication.
- JWT-protected API routes.
- Optional MFA.
- Secure pagination cursors.
- PII-safe application logging.

---

## Architecture

Receipt Agent uses a serverless AWS architecture with event-driven processing.

### Technology Stack

| Layer | Technologies |
|---|---|
| Frontend | React 19, Vite, Tailwind CSS |
| Charts | Recharts |
| Authentication | Amazon Cognito, AWS Amplify v6 |
| API | Amazon API Gateway HTTP API |
| Backend | Python 3.12, AWS Lambda |
| Infrastructure | AWS SAM, CloudFormation |
| Workflow | AWS Step Functions |
| OCR | Amazon Textract |
| AI | Amazon Bedrock, Strands Agents |
| Alternative AI Provider | Google Gemini (development/testing) |
| Database | Amazon DynamoDB |
| File Storage | Amazon S3 |
| Notifications | Amazon SES |
| Scheduling | Amazon EventBridge |
| Monitoring | Amazon CloudWatch |

### Receipt Processing Workflow

1. User uploads a receipt.
2. Frontend requests a presigned S3 upload URL.
3. Receipt is uploaded directly to Amazon S3.
4. S3 ObjectCreated event triggers the processing workflow.
5. AWS Step Functions orchestrates receipt processing.
6. Amazon Textract extracts receipt information.
7. AI vision fallback handles incomplete extraction when necessary.
8. Extracted information is merged and validated.
9. Expense categorisation is performed.
10. Structured expense data is saved in DynamoDB.
11. User reviews and confirms incomplete or low-confidence records.

### System Architecture

```mermaid
flowchart TD
    USER["User"] --> UI["React + Vite Frontend"]
    UI --> AUTH["Amazon Cognito"]
    UI --> API["API Gateway"]

    API --> UPLOAD["Presigned Upload API"]
    UPLOAD --> S3["Amazon S3"]

    S3 --> TRIGGER["S3 ObjectCreated"]
    TRIGGER --> SFN["AWS Step Functions"]

    SFN --> TEXTRACT["Amazon Textract"]
    TEXTRACT --> FALLBACK["AI Vision Fallback"]
    FALLBACK --> VALIDATE["Validation & Duplicate Detection"]
    VALIDATE --> CATEGORY["AI Categorisation Agent"]
    CATEGORY --> DB[("DynamoDB Expenses")]

    API --> ANALYTICS["Analytics API"]
    API --> CHAT["Conversational AI Agent"]
    API --> INSIGHTS["Insights Engine"]
    API --> EXPORT["Accounting Exports"]

    ANALYTICS --> DB
    CHAT --> DB
    CHAT --> BEDROCK["Amazon Bedrock"]
    INSIGHTS --> DB
    EXPORT --> S3
```

---

## Core Engineering Principles

### Model Plans, Code Computes

Receipt Agent separates AI interpretation from financial calculations.

**AI responsibilities:**
- Understanding receipt information.
- Handling incomplete OCR extraction.
- Categorising unknown vendors.
- Understanding natural-language financial questions.
- Proposing voice-based expense corrections.

**Deterministic code responsibilities:**
- Financial calculations.
- GST arithmetic validation.
- Currency separation.
- Duplicate detection.
- Budget calculations.
- Spending comparisons.
- Refund reconciliation.
- Subscription detection.

Financial calculations use Python `Decimal` rather than floating-point arithmetic.

### Security by Design

- Chat tools are bound to the authenticated Cognito user.
- AI tools cannot supply arbitrary user IDs.
- Chat financial queries are read-only.
- Expense drafts require explicit user confirmation.
- Voice edits propose changes instead of directly modifying records.
- Untrusted receipt text is treated as data, not instructions.
- Sensitive transcripts and receipt information are excluded from application logs.

---

## AI Provider Configuration

The application supports two AI provider configurations through a unified LLM abstraction.

| Provider | Purpose |
|---|---|
| Amazon Bedrock | Default provider |
| Google Gemini | Temporary development and testing fallback |

**Important:** Gemini mode is intended strictly for development and synthetic data while Bedrock access is pending. Do not send real customer receipts or personally identifiable information to an external provider through this configuration.

### Supported Model Parameters

| Parameter | Purpose |
|---|---|
| `BedrockModelId` | Receipt vision fallback |
| `CategorizerModelId` | Expense categorisation |
| `ChatModelId` | Conversational AI |

Model IDs are configurable through AWS SAM parameters.

### Cost Optimisation

- Analytics calculations require zero LLM calls.
- GST calculations require zero LLM calls.
- Known-vendor categorisation uses deterministic rules.
- AI fallback is reserved for incomplete or ambiguous extraction.
- Chat requests have bounded tool calls and daily usage limits.
- Optional AI enrichment features can be disabled.

---

## API Reference

### Authentication & Receipts

| Method | Endpoint | Description |
|---|---|---|
| POST | `/receipts/presign` | Generate upload URL |
| GET | `/receipts` | List receipts |
| GET | `/receipts/status` | Check processing status |

### Analytics & GST

| Method | Endpoint | Description |
|---|---|---|
| GET | `/analytics/summary` | Expense analytics |
| GET | `/analytics/gst` | GST summary |

### AI Chat

| Method | Endpoint | Description |
|---|---|---|
| POST | `/chat` | Ask financial questions |
| GET | `/chat/sessions/{id}` | Retrieve conversation |
| DELETE | `/chat/sessions/{id}` | Delete conversation |
| GET | `/chat/health` | Check AI service health |

### Expense Management

| Method | Endpoint | Description |
|---|---|---|
| PATCH | `/expenses/{id}` | Update expense |
| POST | `/expenses/bulk` | Bulk expense updates |
| GET | `/expenses` | Search and filter expenses |
| GET | `/tags` | Retrieve user tags |
| POST | `/expenses/{id}/voice-edit` | Generate voice-edit proposal |

### Budgets & Insights

| Method | Endpoint | Description |
|---|---|---|
| GET | `/budgets` | List budgets |
| POST | `/budgets` | Create budget |
| GET | `/budgets/status` | Budget utilisation |
| GET | `/insights` | Retrieve insights |
| POST | `/insights/refresh` | Refresh insights |
| POST | `/insights/{id}/dismiss` | Dismiss insight |

### Exports & Reports

| Method | Endpoint | Description |
|---|---|---|
| GET | `/exports/preview` | Preview export |
| GET | `/exports` | Generate export |
| POST | `/exports/accountant-pack` | Generate accountant ZIP |
| GET | `/reports/monthly` | Monthly report |
| POST | `/reports/monthly/send` | Email monthly report |

### Privacy

| Method | Endpoint | Description |
|---|---|---|
| GET | `/me/data-export` | Export personal data |
| DELETE | `/me/data` | Delete personal data |
| GET | `/me/prefs` | Retrieve user preferences |

Additional endpoints are available for warranties, refunds, subscriptions, price tracking, drafts, and payment methods.

---

## Installation & Local Development

### Prerequisites

Install the following:

- Python 3.12
- Node.js
- AWS CLI
- AWS SAM CLI
- Git
- An AWS account
- Docker Desktop (optional)

### 1. Clone Repository

```bash
git clone <YOUR_REPOSITORY_URL>
cd receipt-agent
```

### 2. Backend Setup

Windows PowerShell:

```powershell
python -m venv .venv

.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

.venv\Scripts\python.exe -m pytest backend/tests -q
```

### 3. Build Lambda Packages

Recommended Windows build:

```powershell
.\scripts\build.ps1
```

Alternative using Docker:

```powershell
sam validate --lint
sam build --use-container
```

**Important:** Lambda functions target Python 3.12 and x86_64. Native Python dependencies must be packaged for the Linux Lambda environment, not copied from Windows.

### 4. Frontend Setup

```powershell
cd frontend

npm install

npm run dev
```

Frontend development server:

```text
http://localhost:5173
```

---

## AWS Deployment

Configure your AWS CLI profile first:

```powershell
aws configure --profile receipt-dev
```

Deploy using AWS SAM:

```powershell
sam deploy `
  --stack-name receipt-agent-dev `
  --region us-east-1 `
  --profile receipt-dev `
  --capabilities CAPABILITY_NAMED_IAM `
  --resolve-s3 `
  --parameter-overrides "Environment=dev FrontendOrigin=http://localhost:5173 LlmProvider=bedrock BedrockModelId=<VISION_MODEL_ID> CategorizerModelId=<CATEGORIZER_MODEL_ID> ChatModelId=<CHAT_MODEL_ID>"
```

Replace model placeholders with model IDs or inference profiles available to your AWS account.

For Gemini development mode, configure the API key in AWS Systems Manager Parameter Store as a SecureString and deploy with `LlmProvider=gemini`.

Never commit API keys, AWS credentials, or other secrets to GitHub.

---

## Testing & Evaluation

The repository includes automated tests and evaluation scripts.

| Script | Purpose |
|---|---|
| `pytest backend/tests -q` | Backend automated tests |
| `scripts/eval_categorisation.py` | Evaluate categorisation |
| `scripts/eval_chat.py` | Evaluate financial chat responses |
| `scripts/eval_voice_edit.py` | Evaluate voice editing |
| `scripts/eval_extraction.py` | Compare receipt extraction |
| `scripts/iam_audit.py` | Audit IAM permissions |
| `scripts/secret_scan.py` | Scan for exposed secrets |

Additional scripts support synthetic expense seeding, data deletion, tax backfilling, enrichment, and price-history processing.

Some evaluation scripts invoke live AI or AWS services and may incur charges.

---

## Security & Privacy

Security is an important part of the architecture.

Implemented protections include:

- Amazon Cognito authentication.
- JWT authorisation.
- Explicit CORS origin configuration.
- Least-privilege IAM permissions.
- Encrypted S3 transport.
- User-bound DynamoDB queries.
- Secure pagination cursors.
- PII-safe logging.
- Spreadsheet formula-injection protection.
- Optimistic locking for expense updates.
- Atomic DynamoDB transactions for critical operations.
- Controlled data export and deletion.
- Optional multi-factor authentication.

Additional documentation:

- `docs/security.md` — Security threat model.
- `docs/iam-audit.md` — IAM permission audit.

---

## Limitations & Disclaimers

1. OCR and AI extraction may occasionally produce incorrect results. Review extracted information before confirming expenses.
2. GST information is extracted from source documents and should be verified before accounting or tax filing.
3. GST exports are accounting aids, not GST returns.
4. AI functionality depends on provider availability, permissions, and quotas.
5. The public demo runs on a development environment and may have usage restrictions.
6. Gemini mode is intended for synthetic development data only.
7. Financial insights are informational and are not professional accounting or financial advice.

---

## Future Scope

Potential future improvements include:

- Advanced accounting software integrations.
- Multi-user business workspaces.
- Role-based access for accountants and employees.
- Automated invoice reconciliation.
- Advanced financial forecasting.
- Additional notification channels.
- Improved multilingual receipt understanding.
- Production monitoring and operational dashboards.

---

## Project Overview

**Project Name:** Receipt Agent  
**Category:** AI / FinTech / Expense Automation  
**Architecture:** Serverless, Event-Driven  
**Cloud Platform:** Amazon Web Services  
**Frontend:** React + Vite  
**Backend:** Python + AWS Lambda  
**AI Framework:** Strands Agents  

Built to demonstrate how AI agents, OCR, serverless cloud architecture, and deterministic financial processing can work together to automate everyday expense management.

---

**If you find this project interesting, consider giving the repository a star.**
