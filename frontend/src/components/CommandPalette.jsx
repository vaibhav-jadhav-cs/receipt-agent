import { useEffect, useMemo, useState } from "react";

export default function CommandPalette({
  open,
  onClose,
  items = [],
  onSelect,
}) {
  const [query, setQuery] = useState("");
  const [activeIdx, setActiveIdx] = useState(0);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActiveIdx(0);
    }
  }, [open]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items.slice(0, 10);
    return items
      .filter((it) => {
        const hay = `${it.label || ""} ${it.subtitle || ""} ${it.keywords || ""}`.toLowerCase();
        return hay.includes(q);
      })
      .slice(0, 12);
  }, [items, query]);

  useEffect(() => {
    if (!open) return undefined;
    function onKey(e) {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose?.();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIdx((i) => Math.min(Math.max(0, filtered.length - 1), i + 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIdx((i) => Math.max(0, i - 1));
      } else if (e.key === "Enter" && filtered[activeIdx]) {
        e.preventDefault();
        onSelect?.(filtered[activeIdx]);
        onClose?.();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, filtered, activeIdx, onSelect, onClose]);

  if (!open) return null;

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        zIndex: "var(--z-palette, 180)",
        background: "var(--backdrop, rgba(15, 23, 42, 0.45))",
        display: "flex",
        justifyContent: "center",
        alignItems: "flex-start",
        paddingTop: "min(12vh, 96px)",
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Quick command palette"
        className="card"
        style={{
          width: "min(560px, 92vw)",
          padding: "var(--sp-4, 16px)",
          boxShadow: "var(--shadow-modal)",
        }}
      >
        <input
          type="search"
          autoFocus
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setActiveIdx(0);
          }}
          placeholder="Search bills, suppliers, pages, or actions..."
          aria-label="Command palette search"
          style={{ width: "100%", marginBottom: "0.75rem" }}
        />
        {filtered.length === 0 ? (
          <p className="muted" style={{ margin: "0.5rem 0" }}>No matching commands or bills.</p>
        ) : (
          <ul role="listbox" style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: "4px", maxHeight: "320px", overflowY: "auto" }}>
            {filtered.map((item, idx) => (
              <li key={item.id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={idx === activeIdx}
                  className={`nav-btn ${idx === activeIdx ? "nav-btn-active" : ""}`}
                  style={{ width: "100%", justifyContent: "space-between", minHeight: "var(--touch-min, 44px)" }}
                  onClick={() => {
                    onSelect?.(item);
                    onClose?.();
                  }}
                >
                  <span>{item.label}</span>
                  {item.subtitle && <span className="muted" style={{ fontSize: "0.82rem" }}>{item.subtitle}</span>}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
