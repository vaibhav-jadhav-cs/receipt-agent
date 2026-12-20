# Receipt Agent — Telegram Assistant

## Overview
`@ReceiptAgentBot` turns Telegram into a fast, zero-setup bill assistant for Receipt Agent. Linked users can send photos/PDFs of bills, ask questions in English, Hindi, or Hinglish (text or voice), record quick manual expenses with Draft + Confirm, and receive proactive reminders.

## Flows

### 1. Single-Bill Flow (Default)
1. User sends a photo or PDF (or forwards a bill).
2. `telegram_webhook` verifies `X-Telegram-Bot-Api-Secret-Token`, dedupes by `update_id`, pre-checks type/size/magic bytes, and replies immediately with `"Reading your bill..."` (`< 2s`).
3. File is uploaded to S3 (`uploads/{userId}/{receiptId}/original.*`) with `source="telegram"`, `telegramChatId`, and `telegramMessageId` on `Receipts`.
4. A 90-second SQS delay check (`TelegramDelayQueue` -> `TelegramNotifyFunction`) sends `"Still reading this one, I'll message you when it is done."` if processing is still in flight.
5. When `ProcessReceiptStateMachine` finishes (`MarkProcessed` or `MarkFailed`), `TelegramNotifyFunction` edits the `"Reading your bill..."` message into the **Bill Card** (or a friendly retake prompt).

### 2. Batch Mode
Batch mode starts **only** when:
- The user runs `/batch`, OR
- A Telegram `media_group_id` (album) arrives (grouped into one edited batch message), OR
- 3+ files arrive within 30 seconds.
Finish with `/done` for `[Fix the N]`, `[Make pack]`, `[Split]`, `[Reimburse]`.

### 3. Plain-Language Q&A, Voice Notes & Typed Bills
- **Typed bills** (e.g. `"Paid ₹500 to Sharma Tea Stall for tea"`): creates a `PENDING` draft in `DraftExpensesTable` with `[Confirm]` / `[Cancel]`.
- **Voice notes** (`<= 60s`, `<= 5 MB`): transcribed in-memory via `llm_provider.transcribe_audio` and audio bytes are discarded immediately. Shows `"I heard: ..."`; read-only questions run immediately, write intents ask `[Yes, do it]` / `[Edit]`.
- **Q&A**: routed to `ChatAgentFunction` with per-chat session, `"this bill"` resolution, `guidanceLanguage` support, and a fail-closed output guard stripping invented `@handles`, URLs, and emails.

## Commands
All slash commands are deterministic (zero LLM cost) and registered via `scripts/set_telegram_webhook.py` (`setMyCommands`):
- `/start` — Link account & quick tour
- `/menu` — 6-button quick menu tailored to `PERSONAL` vs `BUSINESS`
- `/help` — Available commands (hides disabled features)
- `/summary` — Current month spend summary
- `/gst` — Current month GST breakup (CGST/SGST/IGST & ITC-ready)
- `/recent` — Last 5 bills with inline pagination (`Prev` / `Next`)
- `/due` — Supplier payables due/overdue (explains how to enable if turned off)
- `/warranty` (`/warranties`) — Active & expiring warranties
- `/budget` (`/budgets`) — Category budget usage
- `/insight` — Weekly adaptive spending guidance (`Why?`, `Don't show this again`)
- `/subscriptions` — Active subscriptions
- `/pack` — Monthly CA GST pack link
- `/batch`, `/done` — Multi-bill batch session
- `/undo` — Undo last Autopilot action
- `/settings` — View My Setup summary
- `/status` — Webhook health, last bill time, delay queue depth (no secrets)
- `/unlink` — Unlink chat (with `[Confirm unlink]` / `[Cancel]`)

## Bill Card Buttons & Smart Follow-Ups
- `[Confirm]` / `[Fix now]` (when `NEEDS_REVIEW` -> guided `[Confirm category]`, `[Confirm total]`, `[Mark as verified]`)
- `[Undo]`, `[Category]`, `[Edit total]`, `[Paid / On credit]` (plus one-time prompt if payment mode is unknown), `[Link refund]` (when refund match exists), `[Details]`, `[Open in app]`

## Proactive Messages
- Respects `channels`, quiet hours (default `22:00–08:00 IST`), `guidanceLanguage`, and per-user daily idempotency.
- Morning digest (only when actionable items exist), 30/7-day warranty reminders, 1-day subscription renewals, weekly guidance, and monthly CA pack ready.
- Every proactive message includes `[Snooze 1 day]` and `[Don't remind me about this]`.

## Limits, Safety & Cost Controls
- **Auth:** Verified `X-Telegram-Bot-Api-Secret-Token` + linked `chatId -> userId`. Unlinked chats receive only linking instructions. Private groups are ignored unless `allowTelegramGroup = true` in My Setup.
- **Injection & Escaping:** All vendor/item/user text is control-character stripped and HTML-escaped (`escape_telegram_html`). Callback data (`<= 64 bytes`) is validated against `(userId, expenseId)`.
- **Daily Caps:** `TELEGRAM_QA_DAILY_CAP=50` LLM answers/day, `TELEGRAM_VOICE_DAILY_CAP=20` voice notes/day, `MAX_UPLOAD_SIZE_BYTES=10 MB`, voice `<= 60s / 5 MB`.
- **Reliability:** `TelegramNotifyDlq` (`maxReceiveCount: 3`) + CloudWatch alarms (`TelegramWebhookErrorsAlarm`, `TelegramNotifyErrorsAlarm`).
