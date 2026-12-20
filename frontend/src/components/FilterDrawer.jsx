import { useEffect } from "react";

export default function FilterDrawer({
  open,
  title = "Filters",
  onClose,
  onClearAll,
  children,
}) {
  useEffect(() => {
    if (!open) return undefined;
    function onKey(e) {
      if (e.key === "Escape") onClose?.();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        zIndex: "var(--z-drawer, 120)",
        display: "flex",
        justifyContent: "flex-end",
        background: "var(--backdrop, rgba(15, 23, 42, 0.45))",
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={{
          width: "min(400px, 100vw)",
          height: "100%",
          background: "var(--surface)",
          borderLeft: "1px solid var(--border)",
          boxShadow: "var(--shadow-modal)",
          display: "flex",
          flexDirection: "column",
          padding: "var(--sp-5, 20px)",
          overflowY: "auto",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "1rem" }}>
          <h3 style={{ margin: 0 }}>{title}</h3>
          <div style={{ display: "flex", gap: "8px" }}>
            {onClearAll && (
              <button type="button" className="btn btn-ghost btn-sm" onClick={onClearAll}>
                Clear all
              </button>
            )}
            <button type="button" className="btn btn-secondary btn-sm" onClick={onClose} aria-label="Close filters">
              Done
            </button>
          </div>
        </div>
        <div style={{ display: "grid", gap: "1rem" }}>{children}</div>
      </aside>
    </div>
  );
}
