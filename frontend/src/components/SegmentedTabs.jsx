export default function SegmentedTabs({ tabs = [], activeId, onChange, ariaLabel = "Sections" }) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      style={{
        display: "flex",
        gap: "6px",
        flexWrap: "nowrap",
        overflowX: "auto",
        maxWidth: "100%",
        width: "100%",
        minWidth: 0,
        boxSizing: "border-box",
        paddingBottom: "4px",
        scrollbarWidth: "thin",
      }}
    >
      {tabs.map((tab) => {
        const active = tab.id === activeId;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={active}
            className={`tab-btn ${active ? "tab-btn-active" : ""}`}
            style={{
              whiteSpace: "nowrap",
              flexShrink: 0,
              minHeight: "var(--touch-min, 44px)",
            }}
            onClick={() => onChange?.(tab.id)}
          >
            {tab.label}
            {typeof tab.count === "number" ? ` (${tab.count})` : ""}
          </button>
        );
      })}
    </div>
  );
}
