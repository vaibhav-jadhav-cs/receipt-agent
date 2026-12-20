# Setup Wizard & "My setup"

## Overview
New users see a one-time, mobile-first Setup Wizard (`/welcome`) right after sign-up until they finish or tap **Skip for now**. Existing users (`setupCompletedAt` not set) are never forced into the wizard; they see a dismissible **"Finish your setup (1 minute)"** card on the Dashboard (auto-hidden after 3 dismissals).

## Wizard Flow
1. **Account Type (`accountType`)**: *"How will you use Receipt Agent?"* — **Personal** (`PERSONAL`) or **Shop / Business** (`BUSINESS`).
2. **Type-Specific Screens (2–4)** — only the chosen type's screens are shown:
   - **Shop / Business (`BUSINESS`)**:
     1. *Business basics*: optional shop name, business type (`KIRANA`, `WHOLESALE`, `RESTAURANT`, `SERVICES`, `OTHER`), optional GSTIN (soft format/checksum check).
     2. *How you buy*: supplier credit (`YES` / `SOMETIMES` / `NO`) and typical bill size (`SMALL` / `MEDIUM` / `LARGE`).
     3. *Reports*: CA/accountant flag (`hasAccountant`) + optional email (monthly GST pack reminder only; never emails the accountant automatically).
   - **Personal (`PERSONAL`)**:
     1. *Basics*: multi-select goals (`HOUSEHOLD`, `WORK_CLAIMS`, `WARRANTIES`, `SUBSCRIPTIONS`).
     2. *Help level*: Budgets (`AUTO` from history vs `MANUAL`).
     3. *Reminders*: warranty expiry, subscription renewals, weekly spending note.
3. **Channels & Language**: In-app only / Telegram (if `EnableTelegram=true`) / Email (only if `SenderEmail` is configured), English / Hinglish, quiet hours (default `21:00`–`08:00` `Asia/Kolkata`), digest cadence.
4. **Autopilot**: plain-language choice (*Handle routine bills for me* vs *Ask me every time*).
5. **Summary**: *"Here is what I'll do for you automatically"* checklist + **Start** button.

Autosave runs via `PUT /me/setup` after each screen so refreshing resumes at `setupWizardStep`.

## Preset Table (`backend/layers/common/python/setup_presets.py`)
All numeric limits live exclusively in `setup_presets.py`:

| Account Type | Bill Size Band | Safety Limit (INR) | New-Supplier Limit (INR) |
|---|---|---:|---:|
| `PERSONAL` | — | ₹10,000 | ₹3,000 |
| `BUSINESS` | `SMALL` | ₹10,000 | ₹3,000 |
| `BUSINESS` | `MEDIUM` | ₹1,00,000 | ₹25,000 |
| `BUSINESS` | `LARGE` | ₹5,00,000 | ₹50,000 |

## Stored Data (`UserPrefs` table)
- `setupProfile`: `accountType`, `businessType`, `shopName`, `gstin`, `buysOnCredit`, `billSizeBand`, `hasAccountant`, `accountantEmail`, `trackGoals`, `budgetMode`, `channels`, `language`, `quietHours`, `digestFrequency`, `digestDay`, `digestHour`, `autopilotEnabled`, `showAllFeatures`.
- `savedSetupProfiles`: preserves the other account type's answers when switching between `PERSONAL` and `BUSINESS`.
- `setupCompletedAt`, `setupVersion`, `setupWizardStep`, `setupDismissCount`.
- `autopilotSettings`, `alertTypes`, `guidanceChannel`, `guidanceLanguage`, `accountantPackReminder`.
- `shopName`, `gstin`, and `accountantEmail` are included in the `UserPrefs` privacy export/delete flow and are never logged.

## Changing Presets
Edit `BILL_SIZE_PRESETS` in [setup_presets.py](file:///c:/receipt-agent/backend/layers/common/python/setup_presets.py) (or `ACCOUNT_TYPE_DEFAULTS` in `autopilot_policy.py` for Personal), then run `pytest backend/tests/test_setup_wizard.py`.
