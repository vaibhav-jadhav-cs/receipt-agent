export function Skeleton({ width = "100%", height = "16px", radius = "var(--radius-sm)", className = "" }) {
  return (
    <div
      className={`skeleton-box ${className}`.trim()}
      aria-hidden="true"
      style={{
        width,
        height,
        borderRadius: radius,
        background: "var(--surface-subtle)",
        border: "1px solid var(--border)",
      }}
    />
  );
}

export function SkeletonCard({ lines = 3 }) {
  return (
    <div className="card" aria-busy="true" aria-label="Loading">
      <Skeleton width="42%" height="20px" />
      <div style={{ display: "grid", gap: "10px", marginTop: "14px" }}>
        {Array.from({ length: lines }).map((_, idx) => (
          <Skeleton key={idx} width={`${90 - idx * 12}%`} height="14px" />
        ))}
      </div>
    </div>
  );
}

export function SkeletonTable({ rows = 5 }) {
  return (
    <div className="card" aria-busy="true" aria-label="Loading list">
      <div style={{ display: "grid", gap: "12px" }}>
        {Array.from({ length: rows }).map((_, idx) => (
          <div key={idx} style={{ display: "grid", gridTemplateColumns: "2fr 1fr 1fr 1fr", gap: "12px", alignItems: "center" }}>
            <Skeleton height="18px" />
            <Skeleton height="18px" />
            <Skeleton height="18px" />
            <Skeleton height="24px" radius="var(--radius-pill)" />
          </div>
        ))}
      </div>
    </div>
  );
}

export default Skeleton;
