export default function CategoryBadge({
  category,
  categorySource,
  categoryConfidence,
  categoryRationale,
}) {
  if (!category) {
    return (
      <span className="cat-chip cat-chip-none" title="No category assigned yet">
        Uncategorised
      </span>
    );
  }

  let icon = "•";
  let sourceLabel = categorySource || "SET";
  let tooltip = categoryRationale || category;
  let variant = "default";

  if (categorySource === "RULE") {
    icon = "⚡";
    sourceLabel = "RULE";
    tooltip = "Learned from your correction";
    variant = "rule";
  } else if (categorySource === "AGENT") {
    icon = "✨";
    sourceLabel = "AI";
    const pct =
      typeof categoryConfidence === "number"
        ? Math.round(categoryConfidence * 100)
        : 0;
    tooltip = `AI suggested (${pct}%): ${categoryRationale || "Matched merchant context"}`;
    variant = "agent";
  } else if (categorySource === "USER") {
    icon = "✓";
    sourceLabel = "USER";
    tooltip = "You set this";
    variant = "user";
  }

  return (
    <span
      className={`cat-chip cat-chip-${variant}`}
      title={tooltip}
      aria-label={`${category} (${tooltip})`}
    >
      <span aria-hidden="true">{icon}</span>
      <span>{category}</span>
      <span className="cat-source-pill">{sourceLabel}</span>
    </span>
  );
}
