/**
 * Pure helper functions for Feature 9 chat error banners and ExpenseDraft cards.
 * Kept framework-agnostic so Node unit tests verify state transitions cleanly.
 */

export const CHAT_SUGGESTIONS = [
  "How much did I spend on travel last month?",
  "Top 5 vendors this financial year",
  "How are my budgets looking this month?",
  "Any warranties expiring in the next 30 days?",
  "Any pending refunds or price changes?",
  "Add Rs 250 Uber ride today under Transport",
];

export const PAYMENT_METHOD_OPTIONS = [
  "UNKNOWN",
  "UPI",
  "CARD",
  "NETBANKING",
  "WALLET",
  "CASH",
];

export const CURRENCY_OPTIONS = ["INR", "USD", "EUR", "GBP", "AED", "SGD"];

const ERROR_MESSAGES = {
  PROVIDER_AUTH: {
    title: "AI provider authorisation failed",
    actionHint: "Check your Gemini API key SSM parameter or IAM permissions in the backend.",
    defaultRetryable: false,
  },
  QUOTA_EXCEEDED: {
    title: "AI rate limit or quota exceeded",
    actionHint: "Wait a short moment and retry your request.",
    defaultRetryable: true,
  },
  MODEL_NOT_FOUND: {
    title: "Configured chat model was not found",
    actionHint: "Check GeminiModelId or ChatModelId deployment parameters.",
    defaultRetryable: false,
  },
  CONFIG_ERROR: {
    title: "Chat assistant is not configured",
    actionHint: "Run Check Connection or verify LLM_PROVIDER and model parameters.",
    defaultRetryable: false,
  },
  TIMEOUT: {
    title: "Assistant timed out",
    actionHint: "Try asking about a narrower date range or a single category, then retry.",
    defaultRetryable: true,
  },
  DAILY_LIMIT: {
    title: "Daily limit reached",
    actionHint: "Daily message quota reached; try again tomorrow.",
    defaultRetryable: false,
  },
  INVALID_INPUT: {
    title: "Invalid message",
    actionHint: "Ensure your question is 1-1000 characters long.",
    defaultRetryable: false,
  },
  PROVIDER_UNAVAILABLE: {
    title: "AI provider temporarily unavailable",
    actionHint: "You can retry your last message or run Check Connection.",
    defaultRetryable: true,
  },
};

export function formatChatErrorBanner(err) {
  if (!err) return null;
  const code = String(err.code || (err.status === 504 ? "TIMEOUT" : "PROVIDER_UNAVAILABLE"));
  const meta = ERROR_MESSAGES[code] || ERROR_MESSAGES.PROVIDER_UNAVAILABLE;
  const retryable =
    typeof err.retryable === "boolean" ? err.retryable : meta.defaultRetryable;
  return {
    code,
    title: meta.title,
    message: err.message || meta.title,
    actionHint: meta.actionHint,
    retryable,
  };
}

export function formatDraftExpiryCountdown(expiresAt, nowMs = Date.now()) {
  if (!expiresAt) return "Expires within 24h";
  const targetMs = Date.parse(expiresAt);
  if (!Number.isFinite(targetMs)) return "Expires within 24h";
  const diffMs = targetMs - nowMs;
  if (diffMs <= 0) return "Expired";
  const totalMins = Math.floor(diffMs / 60000);
  const hours = Math.floor(totalMins / 60);
  const mins = totalMins % 60;
  if (hours >= 1) {
    return `Expires in ${hours}h ${mins}m`;
  }
  return `Expires in ${Math.max(1, mins)}m`;
}

export function normalizeDraftEditForm(draft) {
  const f = draft?.fields || draft || {};
  return {
    vendorName: String(f.vendorName || ""),
    total: f.total !== null && f.total !== undefined ? String(f.total) : "",
    currency: String(f.currency || "INR"),
    invoiceDate: String(f.invoiceDate || ""),
    category: String(f.category || ""),
    paymentMethod: String(f.paymentMethod || "UNKNOWN"),
    expenseType: String(f.expenseType || ""),
    tagsText: Array.isArray(f.tags) ? f.tags.join(", ") : "",
    notes: String(f.notes || ""),
  };
}

export function buildDraftPatchPayload(formState) {
  const tags = String(formState.tagsText || "")
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
  return {
    vendorName: formState.vendorName.trim(),
    total: formState.total.trim(),
    currency: formState.currency || "INR",
    invoiceDate: formState.invoiceDate.trim(),
    category: formState.category.trim() || null,
    paymentMethod: formState.paymentMethod || "UNKNOWN",
    expenseType: formState.expenseType || null,
    tags,
    notes: formState.notes.trim() || null,
  };
}

export function updateDraftCardInMessages(messages, draftId, { updatedDraft = null, confirmedExpense = null, discarded = false } = {}) {
  return (messages || []).map((msg) => {
    if (!Array.isArray(msg.artifacts) || msg.artifacts.length === 0) {
      return msg;
    }
    const nextArtifacts = msg.artifacts.map((art) => {
      if (art?.type !== "draftCard" || art?.draft?.draftId !== draftId) {
        return art;
      }
      if (discarded) {
        return { ...art, draftState: "DISCARDED" };
      }
      if (confirmedExpense) {
        return {
          ...art,
          draftState: "CONFIRMED",
          confirmedExpense,
        };
      }
      if (updatedDraft) {
        return {
          ...art,
          draft: updatedDraft,
          draftState: "OPEN",
        };
      }
      return art;
    });
    return { ...msg, artifacts: nextArtifacts };
  });
}
