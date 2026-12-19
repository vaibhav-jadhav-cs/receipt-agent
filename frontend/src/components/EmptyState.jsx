export default function EmptyState({ message, actionLabel, onAction }) {
  return (
    <div className="empty-state">
      <svg
        className="empty-state-icon"
        viewBox="0 0 48 48"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <rect
          x="10"
          y="6"
          width="28"
          height="36"
          rx="4"
          stroke="currentColor"
          strokeWidth="2.2"
        />
        <path
          d="M16 16h16M16 23h16M16 30h10"
          stroke="currentColor"
          strokeWidth="2.2"
          strokeLinecap="round"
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
