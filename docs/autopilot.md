# Autopilot — Rules, Thresholds & Safety Design

Autopilot automates routine, high-confidence bills while escalating any doubtful expense to the **Needs your attention** inbox. Every automatic action is deterministic, audited in `AutopilotAuditTable`, and reversible with one tap for **30 days**.

## Levels & Opt-In
- **Existing users:** Start opted out (`optedIn: false`, `level: OFF`) until they opt in via the one-time **"Turn on Autopilot?"** card on the Dashboard or on the **Autopilot** page.
- **`OFF`:** No automatic approvals or merges.
- **`SAFE` (default on opt-in):** Auto-approves only when every safety gate passes.
- **`FULL`:** Same deterministic validation gates, with wider automation rules enabled.

## Configurable Constants (`autopilot_policy.py`)
| Constant | Default | Purpose |
| :--- | :--- | :--- |
| `DEFAULT_SAFETY_LIMIT_INR` | `₹10,000.00` | Per-user max total for auto-approval (editable in UI) |
| `DEFAULT_CONFIDENCE_THRESHOLD` | `80%` | Minimum extraction confidence |
| `VERY_HIGH_CONFIDENCE_THRESHOLD` | `92%` | Minimum confidence for an unknown vendor (in `SAFE`/`FULL`) |
| `VENDOR_MULTIPLIER_LIMIT` | `3x` | Blocks bills exceeding 3x the vendor's usual amount |
| `TRUST_RAMP_MIN_APPROVED` | `10` | Approved bills required to widen from `CONSERVATIVE` to `SAFE` |
| `TRUST_RAMP_MAX_CORRECTION_RATE` | `< 5%` | Max correction rate to graduate from `CONSERVATIVE` |
| `FALLBACK_CORRECTIONS_IN_WEEK` | `3` | Auto-approved corrections in 7 days triggers 1-level downgrade |
| `UNDO_TTL_DAYS` | `30` | Retention window for one-tap undo snapshots |

## Safety Design
1. **Fail closed:** Any single failed check (math mismatch, future date, unknown currency, duplicate, >3x usual vendor amount, >safety limit, or prompt-injection text) blocks auto-approval and writes a clear one-line `autopilotReason`.
2. **Untrusted receipt text:** Prompt-injection patterns inside vendor names, notes, or line items immediately block auto-approval and never raise confidence.
3. **Idempotent retries:** `SaveExpense` uses conditional `PutItem` (`attribute_not_exists(auditId)`) so Step Functions retries never double-apply or duplicate audit entries.
4. **Never auto-pays / never auto-emails accountant:** Due-date terms create `DRAFT` credit entries only; monthly close prepares the pack and notifies the user with one link.
