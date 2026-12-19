// 10 accessible hue pairs (WCAG AA contrast >= 4.5:1)
const AVATAR_PALETTE = [
  { bg: "#EEF2FF", fg: "#3730A3" }, // Indigo
  { bg: "#F0FDFA", fg: "#0F766E" }, // Teal
  { bg: "#FEF3C7", fg: "#92400E" }, // Amber
  { bg: "#FCE7F3", fg: "#9D174D" }, // Pink
  { bg: "#DCFCE7", fg: "#166534" }, // Emerald
  { bg: "#E0F2FE", fg: "#075985" }, // Sky
  { bg: "#F3E8FF", fg: "#6B21A8" }, // Violet
  { bg: "#FFEDD5", fg: "#9A3412" }, // Orange
  { bg: "#E0E7FF", fg: "#1E40AF" }, // Cobalt
  { bg: "#FEE2E2", fg: "#991B1B" }, // Rose
];

function splitGraphemes(text) {
  if (typeof Intl !== "undefined" && Intl.Segmenter) {
    const seg = new Intl.Segmenter(undefined, { granularity: "grapheme" });
    return Array.from(seg.segment(text), (s) => s.segment);
  }
  return Array.from(text);
}

function getInitials(name) {
  const cleaned = String(name || "").trim();
  if (!cleaned) return "?";
  const words = cleaned.split(/[\s\-_/.,]+/).filter(Boolean);
  if (words.length >= 2) {
    const first = splitGraphemes(words[0])[0] || "";
    const second = splitGraphemes(words[1])[0] || "";
    return `${first}${second}`.toUpperCase();
  }
  const graphemes = splitGraphemes(words[0] || cleaned);
  return graphemes.slice(0, 2).join("").toUpperCase();
}

function hashString(value) {
  const str = String(value || "").trim().toLowerCase();
  let hash = 2166136261;
  for (let i = 0; i < str.length; i += 1) {
    hash ^= str.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

/**
 * Deterministic vendor avatar showing up to 2 initials (Unicode/Hindi safe)
 * in a rounded square with a stable accessible hue.
 */
export default function ShopAvatar({ name, size = "md", className = "" }) {
  const initials = getInitials(name);
  const idx = name ? hashString(name) % AVATAR_PALETTE.length : 0;
  const { bg, fg } = AVATAR_PALETTE[idx];

  return (
    <span
      className={`shop-avatar shop-avatar-${size} ${className}`}
      style={{ backgroundColor: bg, color: fg }}
      aria-hidden="true"
    >
      {initials}
    </span>
  );
}
