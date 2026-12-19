export default function RecategorizeDialog({
  promptState,
  busy,
  onApply,
  onDismiss,
}) {
  if (!promptState) return null;

  const { vendorLabel, category, count, examples = [] } = promptState;

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="recat-title">
      <div className="modal-card card">
        <h3 id="recat-title" style={{ marginTop: 0 }}>
          Apply to {count} earlier {count === 1 ? "expense" : "expenses"} from {vendorLabel}?
        </h3>
        <p className="muted">
          Set category to <strong>{category}</strong> on {count} earlier{" "}
          {count === 1 ? "expense" : "expenses"} from this vendor (expenses you manually
          categorised before will not be overwritten).
        </p>

        {examples.length > 0 && (
          <ul className="history-list" style={{ marginBottom: "1rem" }}>
            {examples.slice(0, 3).map((ex) => (
              <li key={ex.expenseId}>
                {ex.invoiceDate || "No date"} &middot; {ex.vendorName} &middot;{" "}
                {ex.total || "—"} (currently: {ex.currentCategory || "Uncategorised"})
              </li>
            ))}
          </ul>
        )}

        <div className="button-row">
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={onApply}
          >
            {busy ? "Applying..." : "Apply"}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={busy}
            onClick={onDismiss}
          >
            No thanks
          </button>
        </div>
      </div>
    </div>
  );
}
