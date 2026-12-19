import { useId } from "react";

/**
 * Brand logo for Receipt Agent.
 * - variant="full": gradient mark + wordmark (+ optional tagline)
 * - variant="mark": mark only
 * - variant="sidebar": high-contrast mark + white wordmark for dark navy surfaces
 */
export default function Logo({
  variant = "full",
  size = 32,
  showTagline = false,
  className = "",
}) {
  const gradId = useId();
  const isSidebar = variant === "sidebar";

  const mark = (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className="ra-logo-mark"
      aria-hidden="true"
    >
      {!isSidebar && (
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="#6366F1" />
            <stop offset="1" stopColor="#8B5CF6" />
          </linearGradient>
        </defs>
      )}
      <path
        d="M9 3h14a2 2 0 0 1 2 2v22l-3-2-3 2-3-2-3 2-3-2-3 2V5a2 2 0 0 1 2-2z"
        fill={isSidebar ? "#FFFFFF" : `url(#${gradId})`}
        fillOpacity={isSidebar ? 0.96 : 1}
      />
      <rect
        x="11"
        y="9"
        width="10"
        height="2"
        rx="1"
        fill={isSidebar ? "#0F1228" : "#FFFFFF"}
        opacity={0.95}
      />
      <rect
        x="11"
        y="13"
        width="7"
        height="2"
        rx="1"
        fill={isSidebar ? "#0F1228" : "#FFFFFF"}
        opacity={0.8}
      />
      <path
        d="M21 16.5l1 2.5 2.5 1-2.5 1-1 2.5-1-2.5-2.5-1 2.5-1z"
        fill={isSidebar ? "#4F46E5" : "#FFFFFF"}
      />
    </svg>
  );

  if (variant === "mark") {
    return <span className={`ra-logo ra-logo-mark-only ${className}`}>{mark}</span>;
  }

  return (
    <span className={`ra-logo ${isSidebar ? "ra-logo-sidebar" : ""} ${className}`}>
      {mark}
      <span className="ra-logo-text">
        <span className="ra-logo-name">Receipt Agent</span>
        {showTagline && <span className="ra-logo-tagline">Snap. Sort. Save.</span>}
      </span>
    </span>
  );
}
