# Receipt Agent Security Architecture & Threat Model

This document summarizes the security controls, trust boundaries, IAM verification, and threat mitigations implemented across Receipt Agent.

## 1. Protected Assets & Trust Boundaries

| Asset | Sensitivity | Storage / Transport | Primary Controls |
|---|---|---|---|
| Cognito JWTs & user identity (`sub`, `email`) | High | HTTPS TLS 1.2+ | Cognito Authorizer on HTTP API, `GenerateSecret: false`, `PreventUserExistenceErrors: ENABLED`, optional TOTP MFA (`MfaMode`) |
| Original receipt images/PDFs & vault proofs | High (financial/PII) | S3 SSE-AES256 (`ReceiptsBucket`) | All public access blocked, `BucketOwnerEnforced`, `DenyInsecureTransport` TLS policy, 5-min presigned URLs |
| Expense records, GST breakup, notes, tags | High (financial/PII) | DynamoDB (17 tables) | `PAY_PER_REQUEST` encryption at rest, PITR enabled, optional `DeletionProtection`, strict `userId == JWT sub` scoping |
| Gemini Dev API Key (when `LlmProvider=gemini`) | Critical | SSM `SecureString` | Parameter name only in env vars; `ssm:GetParameter` scoped to 1 parameter ARN; in-memory cache; `redact_sensitive_text` |
| Exports & Accountant Packs | High | S3 `exports/{userId}/` | Tagged auto-expiry (1-2 days), 15-min presigned URL, per-day rate caps, CSV/XLSX formula-injection escaping |

**Trust Boundaries:**
1. **Browser SPA -> API Gateway HTTP API:** Authenticated by Cognito JWT Authorizer (`DefaultAuthorizer: CognitoAuthorizer`). Explicit `AllowedOrigins` CORS and route throttling (`ApiThrottleRate`/`ApiThrottleBurst` + stricter AI/export/privacy limits). Zero wildcard `*` origins.
2. **API Lambda -> Data Stores:** Lambdas NEVER read `userId` from body or query string; `extract_user_id(event)` reads `requestContext.authorizer.jwt.claims.sub` only and returns `404` for foreign keys.
3. **Receipt OCR/Text -> LLM Prompts:** Untrusted receipt text, vendor names, item names, notes, and voice transcripts are strictly fenced as data, filtered through deterministic schema/allowlist checks, and **never** include database write tools.

---

## 2. Threat Model (9 Threat Categories)

| # | Threat | Impact | Mitigation in Receipt Agent | Verification / Test |
|---|---|---|---|---|
| 1 | Broken Access Control / IDOR | Cross-user expense/receipt/file access | Every HTTP route requires `CognitoAuthorizer` (verified against `backend/config/public_routes.json`); `userId` always comes from JWT `sub`; foreign keys return `404`; S3 keys prefixed by `{userId}/`. | `test_all_http_routes_require_jwt_unless_explicitly_public` (`test_security_hardening.py`) |
| 2 | Cursor Manipulation / Replay | Forged or cross-user pagination leaks | `encode_user_cursor` embeds `uid` + HMAC-SHA256 tag; `decode_user_cursor` rejects unsigned, tampered, or foreign cursors with HTTP `400`. | `test_pagination_cursors_bound_to_user_and_reject_tampering` (`test_security_hardening.py`) |
| 3 | PII & Credential Log Leakage | Sensitive financial data / keys in CloudWatch | Structured `JsonFormatter` + `safe_log` strips `vendorName`, `notes`, `transcript`, `tags`, `email`, `lineItems`, `rawText`, `body`, `event`, `s3Key`, `fileName` and redacts URL credentials/API keys. Static AST scan blocks `print()`. | `test_pii_sentinels_never_logged_across_handlers_and_static_hygiene`, `test_ssm_api_key_fetch_caches_in_memory_and_redacts_secrets` |
| 4 | Prompt Injection via Receipts/Chat/Voice | Fraudulent amounts, leaked cross-user rows, unwanted mutations | Untrusted-data system prompts; deterministic field registry (`editable_fields.py`) & category allowlist; closure-bound read-only Chat tools; `ExpenseDrafts` 2-step user confirmation gate + code-level intent gate. | `test_prompt_injection_ignored` (`test_voice_edit.py`, `test_bedrock_vision.py`, `test_drafts_and_chat_v2.py`) |
| 5 | Formula Injection / Path Traversal / XSS | Spreadsheet macro execution, directory escape, script injection | Export CSV/XLSX text cells starting with `= + - @ \t \r` prefixed with `'` while preserving numeric cells; `filename_sanitize.py` blocks `..`, `/`, `\`, Windows reserved names (`CON`, `NUL`, etc.); React escapes all text (zero `dangerouslySetInnerHTML`). | `test_exports.py`, `test_filename_sanitising_table_and_collisions` (`test_accountant_pack.py`) |
| 6 | Over-Privileged IAM Roles | Lateral movement across tables, buckets, or accounts | Least-privilege per-Lambda policies generated & verified by `scripts/iam_audit.py` into `docs/iam-audit.md`; zero `Action: "*"` / `:*`; only 2 documented AWS-mandated `Resource: "*"` exceptions (`textract:AnalyzeExpense`, CloudWatch/X-Ray). | `test_iam_audit_zero_violations_and_secret_scan_clean`, `scripts/iam_audit.py` |
| 7 | Insecure Transport & Storage Exposure | Eavesdropping or public bucket leak | `ReceiptsBucketPolicy` denies `aws:SecureTransport: false`; `PublicAccessBlockConfiguration` enables all 4 flags; `BucketOwnerEnforced`; SSE-AES256; explicit `AllowedOrigins` CORS. | `test_template_cors_tls_cognito_and_deletion_protection_hardening` |
| 8 | API / LLM Cost Abuse & DoS | Wallet exhaustion or API flooding | API Gateway `DefaultRouteSettings` + strict per-route limits (`/chat`, `/voice-edit`, `/presign`, `/exports*`, `/me/data*`), plus atomic DynamoDB `UsageCounters` caps across uploads, AI fallback, categorisation, chat, health ping, voice edit, and data exports. | `test_accountant_pack.py`, `test_privacy_and_deletion.py`, `test_upload_and_preprocess.py` |
| 9 | Accidental Deletion / Incomplete Erasure | Data loss or leftover orphan data | Toggleable `DeletionProtection=true` across all 17 tables + S3 lifecycle limits; `DELETE /me/data` locks writes (`423 ACCOUNT_DELETING`), deletes 17 tables + 4 S3 prefixes (all versions/delete markers) across two verification passes + global Cognito sign-out & user deletion. | `test_data_delete_locks_writes_resumes_two_pass_and_isolates_other_users` (`test_privacy_and_deletion.py`) |

---

## 3. Authentication & Token Lifetimes

Configured in `CognitoUserPool` and `CognitoUserPoolClient` (`template.yaml`):
- **Access Token Validity:** `60 minutes`
- **ID Token Validity:** `60 minutes`
- **Refresh Token Validity:** `30 days`
- **App Client Secret:** Disabled (`GenerateSecret: false`, public SPA PKCE/SRP client)
- **User Enumeration Protection:** `PreventUserExistenceErrors: ENABLED`
- **MFA (`MfaMode`):** Defaults to `OFF` for development; set `MfaMode=OPTIONAL` in production to enable TOTP authenticator apps (`SOFTWARE_TOKEN_MFA`).

---

## 4. Dependency & Secret Hygiene

- All Python Lambda `requirements.txt` and `backend/layers/strands/requirements-linux.txt` specify exact `==` pinned versions.
- `.github/dependabot.yml` enables weekly automated updates for `pip`, `npm` (`/frontend`), and `github-actions`.
- `scripts/secret_scan.py` scans working files, `frontend/dist`, and git commit blobs for secrets/tokens.
- Run locally before any release:
  - `.\.venv\Scripts\python.exe scripts\secret_scan.py`
  - `.\.venv\Scripts\python.exe scripts\iam_audit.py`
  - `.\.venv\Scripts\pip-audit.exe`
  - `cd frontend && npm audit --omit=dev`
