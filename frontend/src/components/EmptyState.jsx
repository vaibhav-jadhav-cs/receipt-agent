export default function EmptyState({ message, actionLabel, onAction }) {
  return (
    <div className="empty-state">
      <svg
        className="empty-state-illustration"
        width="88"
        height="72"
        viewBox="0 0 88 72"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <rect x="14" y="10" width="48" height="54" rx="10" fill="var(--primary-soft)" />
        <path
          d="M26 16h24a3 3 0 0 1 3 3v35l-4-2.5-4 2.5-4-2.5-4 2.5-4-2.5-4 2.5-4-2.5V19a3 3 0 0 1 3-3z"
          fill="var(--surface)"
          stroke="var(--primary)"
          strokeWidth="1.8"
        />
        <rect x="30" y="25" width="16" height="3" rx="1.5" fill="var(--primary)" opacity="0.7" />
        <rect x="30" y="32" width="12" height="3" rx="1.5" fill="var(--border-strong)" />
        <rect x="30" y="39" width="14" height="3" rx="1.5" fill="var(--border-strong)" />
        <circle cx="64" cy="48" r="12" fill="var(--teal-soft)" stroke="var(--surface)" strokeWidth="2" />
        <path
          d="M59.5 48l3 3 6-6"
          stroke="var(--teal-text)"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
      <p className="empty-state-text">{message}</p>
      {actionLabel && typeof onAction === "function" && (
        <button type="button" className="btn btn-primary" onClick={onAction}>
          {actionLabel}
        </button>
      )}
    </div>
  );
}
