# Receipt Agent — Demo Script

## 45-Second One-Tap Outputs Demo

1. **Generate synthetic demo batch (0:00–0:05)**
   - Run `python scripts/make_sample_receipts.py` to create 6 synthetic bills in `sample-data/demo-batch/`.
2. **Create & upload batch in Web App or Telegram (0:05–0:15)**
   - Open **Batches** in the web app (or send `/batch` to `@ReceiptAgentBot` and forward the 6 images).
   - Point out automatic deduplication and the progress summary: `"6 bills received, 5 read, 1 needs a look"`.
3. **CA-Ready GST Pack (0:15–0:25)**
   - Click **CA GST Pack** -> highlight the attention list, GSTIN validity flags, and heuristic ITC column labeled *"for CA review"*.
4. **Employee Reimbursement (0:25–0:35)**
   - Click **Reimbursement** -> enter purpose + per-diem -> show `Biryani Blues` flagged for keyword review and download the `.xlsx` claim sheet.
5. **Roommate / Trip Split (0:35–0:45)**
   - Click **Split** -> enter `"Aman 50, rest equal with Rahul and Priya"` -> exclude the blurry fuel bill -> confirm to see exact paise shares, minimal transfers, and one-tap WhatsApp/UPI share text.

## Setup Wizard Demo Line
- *"Pick 'Shop / Business', answer 3 questions, and the app is configured — limits, GST reports, udhaar tracking, and reminders all ready in under a minute."*

## Autopilot Demo Line
- *"I uploaded 10 bills and reviewed 1 — Autopilot handled the 9 routine bills with a 30-day one-tap Undo and flagged only the 4x anomaly for me."*

## BotFather `/setcommands` List
Paste this into `@BotFather` (`/setcommands`) if setting commands manually (also registered automatically by `python scripts/set_telegram_webhook.py`):
```text
start - Link account & quick tour
menu - Show quick action menu
help - List available commands
summary - This month spend summary
gst - This month GST breakup
recent - Last 5 bills with actions
due - Due & overdue supplier bills
warranty - Active & expiring warranties
budget - Category budget status
insight - Weekly spending guidance
subscriptions - Active subscriptions
pack - CA GST pack for this month
batch - Start a multi-bill batch
done - Finish current batch
undo - Undo last Autopilot action
settings - View My Setup summary
status - Bot health & queue status
unlink - Unlink this Telegram chat
```

## 60-Second Telegram Assistant Demo
1. **Snap & Send a Bill (0:00–0:15)**
   - Send a photo of a tax invoice to `@ReceiptAgentBot`.
   - Point out the instant `"Reading your bill..."` reply (`< 2s`), which edits in place into the full **Bill Card** (vendor, GST slab breakup, category, Autopilot status, monthly context, and action buttons).
2. **One-Tap Fix or Undo (0:15–0:25)**
   - Tap **Details** for line items, or **Fix now** on a held bill to confirm category/total or mark GSTIN verified in one tap.
3. **Ask Anything in Hinglish or Voice (0:25–0:45)**
   - Ask `"is mahine ka GST kitna hua?"` or `"total of this bill"` -> show exact deterministic numbers with zero invented links.
   - Type `"Paid ₹500 to Sharma Tea Stall for tea"` -> show the **Draft** card with **Confirm / Cancel**.
4. **Commands & Quick Menu (0:45–1:00)**
   - Tap `/menu` to show the 6-button business/personal keyboard, `/recent` for paginated bills, and `/status` for webhook health.


