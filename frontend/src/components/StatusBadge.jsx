const STATUS_META = {
  VALIDATED: { variant: "success", symbol: "✓" },
  CONFIRMED: { variant: "success", symbol: "✓" },
  EXTRACTED: { variant: "success", symbol: "✓" },
  PROCESSED: { variant: "success", symbol: "✓" },
  ACTIVE: { variant: "success", symbol: "●" },
  OK: { variant: "success", symbol: "●" },
  DONE: { variant: "success", symbol: "✓" },
  REFUNDED: { variant: "success", symbol: "✓" },

  NEEDS_REVIEW: { variant: "warning", symbol: "▲" },
  PENDING_VALIDATION: { variant: "warning", symbol: "▲" },
  UPLOADING: { variant: "warning", symbol: "◆" },
  NEAR: { variant: "warning", symbol: "▲" },
  PENDING: { variant: "warning", symbol: "◆" },
  DUPLICATE: { variant: "warning", symbol: "▲" },

  UPLOADED: { variant: "info", symbol: "●" },
  PROCESSING: { variant: "info", symbol: "◆" },
  QUEUED: { variant: "info", symbol: "◆" },
  RUNNING: { variant: "info", symbol: "◆" },
  COMPRESSING: { variant: "info", symbol: "◆" },
  HASHING: { variant: "info", symbol: "◆" },
  REQUESTING_URL: { variant: "info", symbol: "◆" },

  FAILED: { variant: "danger", symbol: "✕" },
  EXPIRED: { variant: "danger", symbol: "✕" },
  EXCEEDED: { variant: "danger", symbol: "✕" },
  CANCELLED: { variant: "danger", symbol: "✕" },
  OVERDUE: { variant: "danger", symbol: "▲" },

  PAUSED: { variant: "neutral", symbol: "■" },
  IGNORED: { variant: "neutral", symbol: "■" },
  CLAIMED: { variant: "neutral", symbol: "■" },
  NONE: { variant: "neutral", symbol: "—" },
};

export default function StatusBadge({ status, label, className = "" }) {
  const raw = String(status || "UNKNOWN").trim();
  const key = raw.toUpperCase();
  const meta = STATUS_META[key] || { variant: "neutral", symbol: "●" };
  return (
    <span
      className={`badge status-badge status-badge-${meta.variant} badge-${key.toLowerCase()} ${className}`.trim()}
    >
      <span className="badge-symbol" aria-hidden="true">
        {meta.symbol}
      </span>
      <span>{label || raw}</span>
    </span>
  );
}
