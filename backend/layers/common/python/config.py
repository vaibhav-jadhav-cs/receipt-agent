"""Shared configuration constants and environment accessors."""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from enum import StrEnum

MAX_UPLOAD_SIZE_BYTES: int = 10 * 1024 * 1024  # 10 MB
MAX_BEDROCK_IMAGE_BYTES: int = 3_750_000  # 3.75 MB Bedrock Converse inline image limit
MAX_BEDROCK_IMAGE_DIMENSION: int = 4096  # Max width/height before resizing for Bedrock
MAX_BEDROCK_PDF_BYTES: int = 4_500_000  # 4.5 MB Bedrock Converse inline PDF document limit
MAX_BEDROCK_FILE_BYTES: int = MAX_BEDROCK_PDF_BYTES
PRESIGN_EXPIRY_SECONDS: int = 300  # 5 minutes
PROCESSED_PREFIX: str = "processed"
EXPORTS_PREFIX: str = "exports"
EXPORT_PRESIGN_EXPIRY_SECONDS: int = 900  # 15 minutes
MAX_EXPORT_EXPENSES: int = 5000
EXPORT_DISCLAIMER: str = (
    "Prepared from extracted data for your accountant. Not a GST return. Verify before filing."
)
DEFAULT_DATE_ORDER: str = os.environ.get("DEFAULT_DATE_ORDER", "DMY").strip().upper()
MAX_EDIT_HISTORY_ENTRIES: int = 20
MAX_CATEGORY_RATIONALE_LEN: int = 200
LOW_CATEGORY_CONFIDENCE_THRESHOLD: float = 0.6

# Step 5: Analytics, Chat Agent & Insights configuration
IST_TIMEZONE_NAME: str = "Asia/Kolkata"
DEFAULT_CURRENCY: str = "INR"
INCLUDED_ANALYTICS_STATUSES: tuple[str, ...] = ("VALIDATED", "CONFIRMED")
GST_DISCLAIMER: str = "Based on extracted tax amounts. Verify with your accountant."
MAX_CHAT_MESSAGE_CHARS: int = 1000
MAX_CHAT_HISTORY_MESSAGES: int = 10
CHAT_SESSION_TTL_SECONDS: int = 24 * 60 * 60  # 24 hours
MAX_CHAT_TOOL_CALLS: int = 6
MAX_CHAT_ROWS_PER_CALL: int = 1000
CHAT_AGENT_TIMEOUT_SECONDS: float = 18.0
CHAT_BEDROCK_MAX_TOKENS: int = 1024
DEFAULT_SPEND_SPIKE_MIN_AMOUNT: Decimal = Decimal("2000")
DEFAULT_NEW_VENDOR_LARGE_THRESHOLD: Decimal = Decimal("5000")

# Feature 2: Organise, Search & Budgets configuration
MAX_TAGS_PER_EXPENSE: int = 10
MAX_TAG_LENGTH: int = 30
MAX_NOTES_LENGTH: int = 500
MAX_CLIENT_PROJECT_LENGTH: int = 60
MAX_BULK_EXPENSE_IDS: int = 50
MAX_SEARCH_SCAN_ITEMS: int = 5000
MAX_BUDGETS_PER_USER: int = 30
DEFAULT_BUDGET_ALERT_PERCENT: int = 80
BUDGET_TOTAL_KEY: str = "__TOTAL__"
TAGS_CACHE_TTL_SECONDS: float = 60.0

# Feature 3: Speak-to-fix Voice Edit configuration
VOICE_EDIT_MAX_TRANSCRIPT_CHARS: int = 500
VOICE_EDIT_ALLOWED_LOCALES: tuple[str, ...] = ("en-IN", "hi-IN", "auto")
VOICE_EDIT_MAX_TAG_OPS: int = 5
VOICE_EDIT_CONFIDENCE_CHECK_THRESHOLD: float = 0.6
VOICE_EDIT_MAX_TOKENS: int = 512
VOICE_EDIT_TIMEOUT_SECONDS: float = 20.0
DEFAULT_VOICE_EDITS_PER_USER_PER_DAY: int = 100

# Feature 4 & 5: Warranty Vault, Refunds & Payment Method configuration
VAULT_PREFIX: str = "vault"
MAX_WARRANTY_MONTHS: int = 120
MAX_PRINTED_WARRANTY_SNIPPET: int = 80
MAX_WARRANTY_ENHANCED_DIM: int = 3000
WARRANTY_ENHANCED_QUALITY: int = 88
DEFAULT_WARRANTY_REMINDER_DAYS: int = 15
DEFAULT_WARRANTY_MIN_AMOUNT: Decimal = Decimal("500")
DEFAULT_WARRANTY_LLM_PER_USER_PER_DAY: int = 50
DEFAULT_REFUND_EXPECTED_DAYS: int = 14
WARRANTY_STATUSES: tuple[str, ...] = ("ACTIVE", "CLAIMED", "IGNORED", "EXPIRED")
WARRANTY_SOURCES: tuple[str, ...] = ("PRINTED", "SUGGESTED", "USER")
DOCUMENT_TYPES: tuple[str, ...] = ("INVOICE", "CREDIT_NOTE", "RETURN", "OTHER")
CREDIT_DOCUMENT_TYPES: frozenset[str] = frozenset({"CREDIT_NOTE", "RETURN"})
PAYMENT_METHODS: tuple[str, ...] = ("CASH", "UPI", "CARD", "NETBANKING", "WALLET", "UNKNOWN")
PAYMENT_METHOD_SOURCES: tuple[str, ...] = ("PRINTED", "USER")
REFUND_STATUSES: tuple[str, ...] = ("NONE", "PENDING", "PARTIAL", "REFUNDED", "REJECTED")

# Feature 6: Price Memory & Price Watch configuration
DEFAULT_PRICE_LLM_ENABLED: bool = False
DEFAULT_PRICE_LLM_PER_USER_PER_DAY: int = 50
DEFAULT_PRICE_INCREASE_PERCENT: Decimal = Decimal("5")
DEFAULT_PRICE_INCREASE_MIN_INR: Decimal = Decimal("1.00")
DEFAULT_PRICE_CHEAPER_PERCENT: Decimal = Decimal("10")
PRICE_INSIGHT_CAP_PER_RUN: int = 10
DEFAULT_PRICE_NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "mrp",
        "offer",
        "fresh",
        "new",
        "pack",
        "combo",
        "special",
        "value",
        "saver",
        "promo",
        "promotion",
        "discount",
        "sale",
        "super",
        "mega",
        "best",
        "quality",
        "deal",
        "free",
        "rs",
        "inr",
        "price",
        "only",
        "net",
        "wt",
        "weight",
        "qty",
    }
)

# Feature 7: Monthly Summary & Alert Digest configuration
DIGEST_ALERT_TYPES: tuple[str, ...] = (
    "WARRANTY_EXPIRING",
    "REFUND_OVERDUE",
    "BUDGET_EXCEEDED",
    "POSSIBLE_DUPLICATE_PAYMENT",
    "PRICE_INCREASE",
    "SUBSCRIPTION_STILL_CHARGING",
    "SUBSCRIPTION_PRICE_CHANGE",
)
DEFAULT_ALERT_PRICE_INCREASE_MIN_INR: Decimal = Decimal("10.00")
MONTHLY_SEND_RATE_LIMIT_PER_DAY: int = 3
TEST_EMAIL_RATE_LIMIT_PER_DAY: int = 3
DEFAULT_FRONTEND_BASE_URL: str = "http://localhost:5173"

# Feature 8 & 9: Upload experience, preprocessing, reliability, & draft expenses configuration
PREPROCESS_MODES: tuple[str, ...] = ("off", "on", "auto")
DEFAULT_PREPROCESS_MODE: str = "off"
MAX_PREPROCESS_OCR_DIM: int = 3000
AUTO_PREPROCESS_MIN_LONGEST_SIDE: int = 900
AUTO_PREPROCESS_MIN_LUMINANCE_STDDEV: float = 28.0
DEFAULT_MAX_UPLOADS_PER_USER_PER_DAY: int = 200
DEFAULT_PRESIGN_RATE_PER_MINUTE: int = 30
MAX_STATUS_BATCH_IDS: int = 20
DEFAULT_DRAFT_TTL_HOURS: int = 24
MAX_OPEN_DRAFTS_PER_USER: int = 10
MAX_DRAFTS_PER_CHAT_MESSAGE: int = 3
ALLOWED_DRAFT_CURRENCIES: tuple[str, ...] = ("INR", "USD", "EUR", "GBP", "AED", "SGD")

# Registry of per-user DynamoDB tables (used for governance & future account deletion)
USER_DATA_TABLE_REGISTRY: tuple[dict[str, str], ...] = (
    {"envVar": "RECEIPTS_TABLE", "logicalName": "Receipts", "pk": "userId", "sk": "receiptId"},
    {"envVar": "RECEIPT_HASHES_TABLE", "logicalName": "ReceiptHashes", "pk": "userId", "sk": "sha256"},
    {"envVar": "EXPENSES_TABLE", "logicalName": "Expenses", "pk": "userId", "sk": "expenseId"},
    {"envVar": "EXPENSE_DRAFTS_TABLE", "logicalName": "ExpenseDrafts", "pk": "userId", "sk": "draftId"},
    {"envVar": "CATEGORIES_TABLE", "logicalName": "Categories", "pk": "userId", "sk": "categoryName"},
    {"envVar": "CORRECTIONS_TABLE", "logicalName": "Corrections", "pk": "userId", "sk": "vendorKey"},
    {"envVar": "BUDGETS_TABLE", "logicalName": "Budgets", "pk": "userId", "sk": "budgetKey"},
    {"envVar": "INSIGHTS_TABLE", "logicalName": "Insights", "pk": "userId", "sk": "insightId"},
    {"envVar": "CHAT_SESSIONS_TABLE", "logicalName": "ChatSessions", "pk": "userId", "sk": "sessionId"},
    {"envVar": "USAGE_COUNTERS_TABLE", "logicalName": "UsageCounters", "pk": "userId", "sk": "counterKey"},
    {"envVar": "WARRANTY_ITEMS_TABLE", "logicalName": "WarrantyItems", "pk": "userId", "sk": "warrantyId"},
    {"envVar": "USER_PREFS_TABLE", "logicalName": "UserPrefs", "pk": "userId", "sk": ""},
    {"envVar": "PRICE_ITEMS_TABLE", "logicalName": "PriceItems", "pk": "userId", "sk": "itemKey"},
    {"envVar": "PRICE_OBSERVATIONS_TABLE", "logicalName": "PriceObservations", "pk": "userId", "sk": "obsKey"},
    {"envVar": "MONTHLY_SUMMARIES_TABLE", "logicalName": "MonthlySummaries", "pk": "userId", "sk": "month"},
    {"envVar": "EXPORT_JOBS_TABLE", "logicalName": "ExportJobs", "pk": "userId", "sk": "jobId"},
    {"envVar": "SUBSCRIPTIONS_TABLE", "logicalName": "Subscriptions", "pk": "userId", "sk": "subscriptionId"},
)

# Feature 10: Async Jobs, Accountant Pack, Subscription Manager, Privacy & Hardening
JOB_TYPES: tuple[str, ...] = ("ACCOUNTANT_PACK", "DATA_EXPORT", "DATA_DELETE")
JOB_STATUSES: tuple[str, ...] = ("QUEUED", "RUNNING", "DONE", "FAILED")
DEFAULT_JOB_TTL_DAYS: int = 7
DEFAULT_JOB_TIMEOUT_SECONDS: int = 900
JOB_EXPORTS_SUBPREFIX: str = "jobs"
DEFAULT_EXPORT_MAX_RECEIPTS: int = 300
DEFAULT_EXPORT_MAX_ZIP_MB: int = 200
DEFAULT_PACKS_PER_USER_PER_DAY: int = 5
DEFAULT_DATA_EXPORTS_PER_USER_PER_DAY: int = 2
ACCOUNT_DELETION_VERIFICATION_WAIT_SECONDS: int = 90
DEFAULT_SUBSCRIPTION_CANCEL_GRACE_DAYS: int = 5
SUBSCRIPTION_CADENCES: tuple[str, ...] = ("WEEKLY", "MONTHLY", "QUARTERLY", "YEARLY")
SUBSCRIPTION_STATUSES: tuple[str, ...] = ("ACTIVE", "CANCELLED", "IGNORED")

# LLM Provider Abstraction (Step 5 addendum: temporary Bedrock hold workaround)
SUPPORTED_LLM_PROVIDERS: tuple[str, ...] = ("bedrock", "gemini")
LLM_FALLBACK_FAILED_CODE: str = "LLM_FALLBACK_FAILED"

DEFAULT_CATEGORIES: tuple[str, ...] = (
    "Groceries",
    "Food & Dining",
    "Transport",
    "Fuel",
    "Utilities",
    "Rent",
    "Office Supplies",
    "Software & Subscriptions",
    "Travel",
    "Healthcare",
    "Shopping",
    "Entertainment",
    "Business Services",
    "Taxes & Fees",
    "Other",
)

ALLOWED_CONTENT_TYPES: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "application/pdf": "pdf",
}

EXT_TO_CONTENT_TYPE: dict[str, str] = {
    ext: mime for mime, ext in ALLOWED_CONTENT_TYPES.items()
}


class ReceiptStatus(StrEnum):
    """Lifecycle statuses for a receipt across Steps 1-4."""

    UPLOADING = "UPLOADING"
    UPLOADED = "UPLOADED"
    PROCESSING = "PROCESSING"
    EXTRACTED = "EXTRACTED"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


class ExpenseStatus(StrEnum):
    """Lifecycle statuses for an extracted expense."""

    PENDING_VALIDATION = "PENDING_VALIDATION"
    VALIDATED = "VALIDATED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    CONFIRMED = "CONFIRMED"


class CategorySource(StrEnum):
    """Provenance of an expense's assigned category."""

    RULE = "RULE"
    AGENT = "AGENT"
    USER = "USER"


def get_receipts_bucket() -> str:
    bucket = os.environ.get("RECEIPTS_BUCKET", "").strip()
    if not bucket:
        raise RuntimeError("RECEIPTS_BUCKET environment variable is not set.")
    return bucket


def get_receipts_table_name() -> str:
    table_name = os.environ.get("RECEIPTS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("RECEIPTS_TABLE environment variable is not set.")
    return table_name


def get_expenses_table_name() -> str:
    table_name = os.environ.get("EXPENSES_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("EXPENSES_TABLE environment variable is not set.")
    return table_name


def get_categories_table_name() -> str:
    table_name = os.environ.get("CATEGORIES_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("CATEGORIES_TABLE environment variable is not set.")
    return table_name


def get_corrections_table_name() -> str:
    table_name = os.environ.get("CORRECTIONS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("CORRECTIONS_TABLE environment variable is not set.")
    return table_name


def get_usage_counters_table_name() -> str:
    table_name = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("USAGE_COUNTERS_TABLE environment variable is not set.")
    return table_name


def get_state_machine_arn() -> str:
    arn = os.environ.get("STATE_MACHINE_ARN", "").strip()
    if not arn:
        raise RuntimeError("STATE_MACHINE_ARN environment variable is not set.")
    return arn


def get_bedrock_model_id() -> str:
    return os.environ.get("BEDROCK_MODEL_ID", "").strip()


def get_categorizer_model_id() -> str:
    return os.environ.get("CATEGORIZER_MODEL_ID", "").strip()


def get_confidence_threshold() -> float:
    raw = os.environ.get("CONFIDENCE_THRESHOLD", "80").strip()
    try:
        return float(raw)
    except ValueError:
        return 80.0


def get_max_fallback_per_user_per_day() -> int:
    raw = os.environ.get("MAX_FALLBACK_PER_USER_PER_DAY", "20").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 20


def get_max_agent_categorisations_per_user_per_day() -> int:
    raw = os.environ.get("MAX_AGENT_CATEGORISATIONS_PER_USER_PER_DAY", "100").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 100


def get_max_receipt_age_days() -> int:
    raw = os.environ.get("MAX_RECEIPT_AGE_DAYS", "730").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 730


def get_vendor_fuzzy_cutoff() -> float:
    raw = os.environ.get("VENDOR_FUZZY_CUTOFF", "0.92").strip()
    try:
        val = float(raw)
        return max(0.0, min(1.0, val))
    except ValueError:
        return 0.92


def get_log_level() -> str:
    return os.environ.get("LOG_LEVEL", "INFO").upper()


def get_chat_model_id() -> str:
    return os.environ.get("CHAT_MODEL_ID", "").strip()


def get_chat_sessions_table_name() -> str:
    table_name = os.environ.get("CHAT_SESSIONS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("CHAT_SESSIONS_TABLE environment variable is not set.")
    return table_name


def get_insights_table_name() -> str:
    table_name = os.environ.get("INSIGHTS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("INSIGHTS_TABLE environment variable is not set.")
    return table_name


def get_budgets_table_name() -> str:
    table_name = os.environ.get("BUDGETS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("BUDGETS_TABLE environment variable is not set.")
    return table_name


def get_max_chat_messages_per_user_per_day() -> int:
    raw = os.environ.get("MAX_CHAT_MESSAGES_PER_USER_PER_DAY", "50").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 50


def get_spend_spike_min_amount() -> Decimal:
    raw = os.environ.get("SPEND_SPIKE_MIN_AMOUNT", str(DEFAULT_SPEND_SPIKE_MIN_AMOUNT)).strip()
    try:
        val = Decimal(raw)
        return val if val.is_finite() and val >= Decimal("0") else DEFAULT_SPEND_SPIKE_MIN_AMOUNT
    except InvalidOperation:
        return DEFAULT_SPEND_SPIKE_MIN_AMOUNT


def get_new_vendor_large_threshold() -> Decimal:
    raw = os.environ.get(
        "NEW_VENDOR_LARGE_THRESHOLD", str(DEFAULT_NEW_VENDOR_LARGE_THRESHOLD)
    ).strip()
    try:
        val = Decimal(raw)
        return (
            val
            if val.is_finite() and val >= Decimal("0")
            else DEFAULT_NEW_VENDOR_LARGE_THRESHOLD
        )
    except InvalidOperation:
        return DEFAULT_NEW_VENDOR_LARGE_THRESHOLD


def get_llm_provider() -> str:
    raw = os.environ.get("LLM_PROVIDER", "bedrock").strip().lower() or "bedrock"
    return raw


def get_gemini_model_id() -> str:
    return os.environ.get("GEMINI_MODEL_ID", "").strip()


def get_gemini_api_key_param() -> str:
    return os.environ.get("GEMINI_API_KEY_PARAM", "").strip()


def get_voice_edits_per_user_per_day() -> int:
    raw = os.environ.get("VOICE_EDITS_PER_USER_PER_DAY", str(DEFAULT_VOICE_EDITS_PER_USER_PER_DAY)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_VOICE_EDITS_PER_USER_PER_DAY


def get_voice_edit_model_id() -> str:
    return (
        os.environ.get("VOICE_EDIT_MODEL_ID", "").strip()
        or os.environ.get("CHAT_MODEL_ID", "").strip()
        or os.environ.get("CATEGORIZER_MODEL_ID", "").strip()
    )


def get_user_prefs_table_name() -> str:
    table_name = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("USER_PREFS_TABLE environment variable is not set.")
    return table_name


def get_warranty_items_table_name() -> str:
    table_name = os.environ.get("WARRANTY_ITEMS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("WARRANTY_ITEMS_TABLE environment variable is not set.")
    return table_name


def get_warranty_reminder_days() -> int:
    raw = os.environ.get("WARRANTY_REMINDER_DAYS", str(DEFAULT_WARRANTY_REMINDER_DAYS)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_WARRANTY_REMINDER_DAYS


def get_warranty_min_amount() -> Decimal:
    raw = os.environ.get("WARRANTY_MIN_AMOUNT", str(DEFAULT_WARRANTY_MIN_AMOUNT)).strip()
    try:
        val = Decimal(raw)
        return val if val.is_finite() and val >= Decimal("0") else DEFAULT_WARRANTY_MIN_AMOUNT
    except InvalidOperation:
        return DEFAULT_WARRANTY_MIN_AMOUNT


def get_warranty_llm_enabled() -> bool:
    raw = os.environ.get("WARRANTY_LLM_ENABLED", "true").strip().lower()
    return raw not in ("false", "0", "no", "off")


def get_warranty_llm_per_user_per_day() -> int:
    raw = os.environ.get(
        "WARRANTY_LLM_PER_USER_PER_DAY", str(DEFAULT_WARRANTY_LLM_PER_USER_PER_DAY)
    ).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_WARRANTY_LLM_PER_USER_PER_DAY


def get_warranty_model_id() -> str:
    return (
        os.environ.get("WARRANTY_MODEL_ID", "").strip()
        or os.environ.get("CATEGORIZER_MODEL_ID", "").strip()
        or os.environ.get("CHAT_MODEL_ID", "").strip()
    )


def get_refund_expected_days() -> int:
    raw = os.environ.get("REFUND_EXPECTED_DAYS", str(DEFAULT_REFUND_EXPECTED_DAYS)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_REFUND_EXPECTED_DAYS


def get_sender_email() -> str:
    return os.environ.get("SENDER_EMAIL", "").strip()


def get_ses_region() -> str:
    return os.environ.get("SES_REGION", os.environ.get("AWS_REGION", "us-east-1")).strip() or "us-east-1"


def get_price_items_table_name() -> str:
    table_name = os.environ.get("PRICE_ITEMS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("PRICE_ITEMS_TABLE environment variable is not set.")
    return table_name


def get_price_observations_table_name() -> str:
    table_name = os.environ.get("PRICE_OBSERVATIONS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("PRICE_OBSERVATIONS_TABLE environment variable is not set.")
    return table_name


def get_price_llm_enabled() -> bool:
    raw = os.environ.get("PRICE_LLM_ENABLED", "false").strip().lower()
    return raw in ("true", "1", "yes", "on")


def get_price_llm_per_user_per_day() -> int:
    raw = os.environ.get(
        "PRICE_LLM_PER_USER_PER_DAY", str(DEFAULT_PRICE_LLM_PER_USER_PER_DAY)
    ).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_PRICE_LLM_PER_USER_PER_DAY


def get_price_increase_threshold_percent() -> Decimal:
    raw = os.environ.get(
        "PRICE_INCREASE_PERCENT", str(DEFAULT_PRICE_INCREASE_PERCENT)
    ).strip()
    try:
        val = Decimal(raw)
        return val if val.is_finite() and val > Decimal("0") else DEFAULT_PRICE_INCREASE_PERCENT
    except InvalidOperation:
        return DEFAULT_PRICE_INCREASE_PERCENT


def get_price_increase_min_absolute() -> Decimal:
    raw = os.environ.get(
        "PRICE_INCREASE_MIN_INR", str(DEFAULT_PRICE_INCREASE_MIN_INR)
    ).strip()
    try:
        val = Decimal(raw)
        return val if val.is_finite() and val >= Decimal("0") else DEFAULT_PRICE_INCREASE_MIN_INR
    except InvalidOperation:
        return DEFAULT_PRICE_INCREASE_MIN_INR


def get_price_model_id() -> str:
    return (
        os.environ.get("PRICE_MODEL_ID", "").strip()
        or os.environ.get("CATEGORIZER_MODEL_ID", "").strip()
        or os.environ.get("CHAT_MODEL_ID", "").strip()
    )


def get_price_noise_tokens() -> frozenset[str]:
    raw = os.environ.get("PRICE_NOISE_TOKENS", "").strip()
    if not raw:
        return DEFAULT_PRICE_NOISE_TOKENS
    custom = {tok.strip().lower() for tok in raw.split(",") if tok.strip()}
    return frozenset(DEFAULT_PRICE_NOISE_TOKENS | custom)


def get_user_data_tables() -> list[dict[str, str]]:
    """Return configured per-user DynamoDB tables from the registry for governance/deletion."""
    configured: list[dict[str, str]] = []
    for entry in USER_DATA_TABLE_REGISTRY:
        name = os.environ.get(entry["envVar"], "").strip()
        if name:
            configured.append({**entry, "tableName": name})
    return configured


def get_monthly_summaries_table_name() -> str:
    table_name = os.environ.get("MONTHLY_SUMMARIES_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("MONTHLY_SUMMARIES_TABLE environment variable is not set.")
    return table_name


def get_frontend_base_url() -> str:
    return (os.environ.get("FRONTEND_BASE_URL") or DEFAULT_FRONTEND_BASE_URL).strip().rstrip("/") or DEFAULT_FRONTEND_BASE_URL


def get_alert_price_increase_min_inr() -> Decimal:
    raw = os.environ.get(
        "ALERT_PRICE_INCREASE_MIN_INR", str(DEFAULT_ALERT_PRICE_INCREASE_MIN_INR)
    ).strip()
    try:
        val = Decimal(raw)
        return val if val.is_finite() and val >= Decimal("0") else DEFAULT_ALERT_PRICE_INCREASE_MIN_INR
    except InvalidOperation:
        return DEFAULT_ALERT_PRICE_INCREASE_MIN_INR


def get_monthly_summary_model_id() -> str:
    return (
        os.environ.get("MONTHLY_SUMMARY_MODEL_ID", "").strip()
        or os.environ.get("CHAT_MODEL_ID", "").strip()
        or os.environ.get("CATEGORIZER_MODEL_ID", "").strip()
    )


def get_receipt_hashes_table_name() -> str:
    return os.environ.get("RECEIPT_HASHES_TABLE", "").strip()


def get_preprocess_mode() -> str:
    raw = os.environ.get("PREPROCESS_MODE", DEFAULT_PREPROCESS_MODE).strip().lower()
    return raw if raw in PREPROCESS_MODES else DEFAULT_PREPROCESS_MODE


def get_max_uploads_per_user_per_day() -> int:
    raw = os.environ.get(
        "MAX_UPLOADS_PER_USER_PER_DAY", str(DEFAULT_MAX_UPLOADS_PER_USER_PER_DAY)
    ).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_MAX_UPLOADS_PER_USER_PER_DAY


def get_presign_rate_per_minute() -> int:
    raw = os.environ.get(
        "PRESIGN_RATE_PER_MINUTE", str(DEFAULT_PRESIGN_RATE_PER_MINUTE)
    ).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_PRESIGN_RATE_PER_MINUTE


def get_expense_drafts_table_name() -> str:
    table_name = os.environ.get("EXPENSE_DRAFTS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("EXPENSE_DRAFTS_TABLE environment variable is not set.")
    return table_name


def get_draft_ttl_hours() -> int:
    raw = os.environ.get("DRAFT_TTL_HOURS", str(DEFAULT_DRAFT_TTL_HOURS)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_DRAFT_TTL_HOURS


def get_export_jobs_table_name() -> str:
    table_name = os.environ.get("EXPORT_JOBS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("EXPORT_JOBS_TABLE environment variable is not set.")
    return table_name


def get_jobs_worker_function_name() -> str:
    fn = os.environ.get("JOBS_WORKER_FUNCTION_NAME", "").strip()
    if not fn:
        raise RuntimeError("JOBS_WORKER_FUNCTION_NAME environment variable is not set.")
    return fn


def get_export_max_receipts() -> int:
    raw = os.environ.get("EXPORT_MAX_RECEIPTS", str(DEFAULT_EXPORT_MAX_RECEIPTS)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_EXPORT_MAX_RECEIPTS


def get_export_max_zip_mb() -> int:
    raw = os.environ.get("EXPORT_MAX_ZIP_MB", str(DEFAULT_EXPORT_MAX_ZIP_MB)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_EXPORT_MAX_ZIP_MB


def get_packs_per_user_per_day() -> int:
    raw = os.environ.get("PACKS_PER_USER_PER_DAY", str(DEFAULT_PACKS_PER_USER_PER_DAY)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_PACKS_PER_USER_PER_DAY


def get_data_exports_per_user_per_day() -> int:
    raw = os.environ.get(
        "DATA_EXPORTS_PER_USER_PER_DAY", str(DEFAULT_DATA_EXPORTS_PER_USER_PER_DAY)
    ).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_DATA_EXPORTS_PER_USER_PER_DAY


def get_subscriptions_table_name() -> str:
    table_name = os.environ.get("SUBSCRIPTIONS_TABLE", "").strip()
    if not table_name:
        raise RuntimeError("SUBSCRIPTIONS_TABLE environment variable is not set.")
    return table_name


def get_subscription_cancel_grace_days() -> int:
    raw = os.environ.get(
        "SUBSCRIPTION_CANCEL_GRACE_DAYS", str(DEFAULT_SUBSCRIPTION_CANCEL_GRACE_DAYS)
    ).strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_SUBSCRIPTION_CANCEL_GRACE_DAYS


def get_cognito_user_pool_id() -> str:
    return os.environ.get("COGNITO_USER_POOL_ID", "").strip()


from decimal import Decimal

AUTOPILOT_MAX_LIMIT_INR = Decimal("5000000.00")


def get_account_deletion_wait_seconds() -> int:
    raw = os.environ.get(
        "ACCOUNT_DELETION_WAIT_SECONDS",
        str(ACCOUNT_DELETION_VERIFICATION_WAIT_SECONDS),
    ).strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return ACCOUNT_DELETION_VERIFICATION_WAIT_SECONDS
