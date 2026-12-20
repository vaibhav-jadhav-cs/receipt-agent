# Receipt Agent — UI Guidelines

## 1. Page Header Pattern
Every page uses `PageHeader`:
- **Title:** 2–3 plain words (`Bills`, `Reports`, `My setup`).
- **One-line help:** Optional concise subtitle explaining the page in plain language.
- **One primary action:** At most one `.btn-primary` in the header (e.g., `+ Add bill`). Secondary actions use `.btn-secondary` or `.btn-ghost`.

## 2. Button Hierarchy
- **Primary (`.btn-primary`):** One main action per screen/dialog (e.g., `Confirm`, `Save`, `Prepare`).
- **Secondary (`.btn-secondary`):** Supporting actions (`Filters`, `Export`, `Back`, `Cancel`).
- **Quiet (`.btn-ghost` / `.link-btn`):** Inline/low-emphasis actions (`Clear all`, `Undo`, `Skip for now`).
- **Touch targets:** Minimum `44px` height/width on interactive controls (`--touch-min`).

## 3. Form Patterns
- Labels sit **above** inputs (never inline orphan labels).
- Inline validation messages appear directly under the field with `role="alert"` on submit errors.
- Autosave controls show an inline `"Saved"` confirmation and, for setup/Autopilot changes, a one-tap `Undo`.

## 4. Chips & Status Styles (`StatusChip`)
- Never communicate status by colour alone: always pair a symbol (`✓`, `▲`, `✕`, `●`) with a short plain-language label (`Approved`, `Needs look`, `Failed`, `Processing`).
- Active filters appear as removable chips with a single `Clear all` button.

## 5. Tables, Lists & Drawers
- Tables sit inside `.table-wrap` (`overflow-x: auto`) with right-aligned `tabular-nums` money columns.
- Row actions appear on hover/focus without cluttering default reading.
- Secondary filters live in `FilterDrawer` (slide-over with Escape + backdrop close).
- Navigation tabs use `SegmentedTabs` (single row, never wrapping, horizontal scroll on narrow screens).

## 6. Empty, Loading & Error States
- **Empty:** `EmptyState` with a short friendly message and one clear next action.
- **Loading:** `Skeleton` / `SkeletonTable` / `SkeletonCard` sized to match final content (zero layout shift).
- **Error:** `.alert-error` banner with plain-language cause and a `Retry` button when recoverable.

## 7. Plain-Language Wording Guide
- **No technical jargon:** Replace `Cat. Source` -> `Category set by`, `Doc Type` -> `Bill type`, `TEXTRACT_FIELD` -> `Auto-read`, `AND` filter hints -> plain labels, `max 6 tool calls` / `Check Connection` -> hidden or plain status dot.
- **Hindi-friendly short labels:** Keep copy crisp and clear for English and Hinglish users.
- **Indian number grouping:** Format INR amounts with Indian commas (`₹1,25,000.00`).

## 8. Accessibility
- WCAG 2.1 AA contrast in light and dark themes.
- Visible `:focus-visible` outline (`2px solid var(--primary)`).
- Logical tab order, `aria-label` on all icon-only buttons, works at `200%` zoom, and respects `prefers-reduced-motion: reduce`.
