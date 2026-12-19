"""Authoritative registry of ALL per-user DynamoDB tables and S3 prefixes for Privacy Export & Account Deletion."""

from __future__ import annotations

import os
from typing import Any

# Every DynamoDB table in template.yaml whose partition key is `userId` MUST be registered
# either here OR in EXCLUDED_USER_TABLES with an explicit justification.
# Enforced by backend/tests/test_privacy_and_deletion.py::test_registry_covers_every_userid_table_in_template.
USER_DATA_TABLES: tuple[dict[str, Any], ...] = (
    {
        "resourceName": "ReceiptsTable",
        "envVar": "RECEIPTS_TABLE",
        "logicalName": "Receipts",
        "pk": "userId",
        "sk": "receiptId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "ExpensesTable",
        "envVar": "EXPENSES_TABLE",
        "logicalName": "Expenses",
        "pk": "userId",
        "sk": "expenseId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "CategoriesTable",
        "envVar": "CATEGORIES_TABLE",
        "logicalName": "Categories",
        "pk": "userId",
        "sk": "categoryName",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "CorrectionsTable",
        "envVar": "CORRECTIONS_TABLE",
        "logicalName": "Corrections",
        "pk": "userId",
        "sk": "vendorKey",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "UsageCountersTable",
        "envVar": "USAGE_COUNTERS_TABLE",
        "logicalName": "UsageCounters",
        "pk": "userId",
        "sk": "counterKey",
        "includeInExport": False,  # Internal rate-limit counters excluded from user data export
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "ChatSessionsTable",
        "envVar": "CHAT_SESSIONS_TABLE",
        "logicalName": "ChatSessions",
        "pk": "userId",
        "sk": "sessionId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "InsightsTable",
        "envVar": "INSIGHTS_TABLE",
        "logicalName": "Insights",
        "pk": "userId",
        "sk": "insightId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "BudgetsTable",
        "envVar": "BUDGETS_TABLE",
        "logicalName": "Budgets",
        "pk": "userId",
        "sk": "budgetKey",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "UserPrefsTable",
        "envVar": "USER_PREFS_TABLE",
        "logicalName": "UserPrefs",
        "pk": "userId",
        "sk": "",
        "includeInExport": True,
        "deleteInDataDelete": True,
        # Kept with deletionInProgress=True until second verification pass finishes
        "deferToFinalPass": True,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "WarrantyItemsTable",
        "envVar": "WARRANTY_ITEMS_TABLE",
        "logicalName": "WarrantyItems",
        "pk": "userId",
        "sk": "warrantyId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "PriceItemsTable",
        "envVar": "PRICE_ITEMS_TABLE",
        "logicalName": "PriceItems",
        "pk": "userId",
        "sk": "itemKey",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "PriceObservationsTable",
        "envVar": "PRICE_OBSERVATIONS_TABLE",
        "logicalName": "PriceObservations",
        "pk": "userId",
        "sk": "obsKey",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "MonthlySummariesTable",
        "envVar": "MONTHLY_SUMMARIES_TABLE",
        "logicalName": "MonthlySummaries",
        "pk": "userId",
        "sk": "month",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "ReceiptHashesTable",
        "envVar": "RECEIPT_HASHES_TABLE",
        "logicalName": "ReceiptHashes",
        "pk": "userId",
        "sk": "sha256",
        "includeInExport": False,  # Internal deduplication hashes excluded from user data export
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "ExpenseDraftsTable",
        "envVar": "EXPENSE_DRAFTS_TABLE",
        "logicalName": "ExpenseDrafts",
        "pk": "userId",
        "sk": "draftId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
    {
        "resourceName": "ExportJobsTable",
        "envVar": "EXPORT_JOBS_TABLE",
        "logicalName": "ExportJobs",
        "pk": "userId",
        "sk": "jobId",
        "includeInExport": False,  # Async job metadata excluded from data export
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        # Keep the running DATA_DELETE job itself so GET /jobs/{jobId} reports final DONE & counts until 7d TTL
        "excludeActiveJob": True,
    },
    {
        "resourceName": "SubscriptionsTable",
        "envVar": "SUBSCRIPTIONS_TABLE",
        "logicalName": "Subscriptions",
        "pk": "userId",
        "sk": "subscriptionId",
        "includeInExport": True,
        "deleteInDataDelete": True,
        "deferToFinalPass": False,
        "excludeActiveJob": False,
    },
)

# Tables with a userId partition key intentionally excluded (must document exact reason if ever added).
EXCLUDED_USER_TABLES: dict[str, str] = {}

USER_S3_PREFIXES: tuple[str, ...] = ("uploads", "processed", "vault", "exports")


def get_registered_user_tables(*, for_export: bool = False) -> list[dict[str, Any]]:
    """Return configured registered tables from environment variables in deterministic order."""
    out: list[dict[str, Any]] = []
    for entry in sorted(USER_DATA_TABLES, key=lambda e: str(e["logicalName"])):
        if for_export and not bool(entry.get("includeInExport")):
            continue
        table_name = os.environ.get(str(entry["envVar"]), "").strip()
        if table_name:
            out.append({**entry, "tableName": table_name})
    return out
