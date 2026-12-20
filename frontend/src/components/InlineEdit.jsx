import { useState } from "react";

export default function InlineEdit({
  value,
  label,
  type = "text",
  onSave,
  onUndo,
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value ?? "");
  const [saving, setSaving] = useState(false);
  const [savedFlag, setSavedFlag] = useState(false);
  const [lastPrev, setLastPrev] = useState(null);

  async function handleSubmit(e) {
    e.preventDefault();
    setSaving(true);
    try {
      const prevVal = value;
      await onSave?.(draft);
      setLastPrev(prevVal);
      setEditing(false);
      setSavedFlag(true);
      setTimeout(() => setSavedFlag(false), 3500);
    } finally {
      setSaving(false);
    }
  }

  async function handleUndo() {
    if (lastPrev === null) return;
    setSaving(true);
    try {
      if (onUndo) {
        await onUndo(lastPrev);
      } else {
        await onSave?.(lastPrev);
      }
      setSavedFlag(false);
      setLastPrev(null);
    } finally {
      setSaving(false);
    }
  }

  if (editing) {
    return (
      <form onSubmit={handleSubmit} style={{ display: "inline-flex", gap: "6px", alignItems: "center", flexWrap: "wrap" }}>
        <label className="sr-only">{label}</label>
        <input
          type={type}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          disabled={saving}
          autoFocus
        />
        <button type="submit" className="btn btn-primary btn-sm" disabled={saving}>
          {saving ? "Saving..." : "Save"}
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          disabled={saving}
          onClick={() => {
            setDraft(value ?? "");
            setEditing(false);
          }}
        >
          Cancel
        </button>
      </form>
    );
  }

  return (
    <span style={{ display: "inline-flex", gap: "8px", alignItems: "center" }}>
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        onClick={() => {
          setDraft(value ?? "");
          setEditing(true);
        }}
        aria-label={`Edit ${label}`}
      >
        {value || "—"}
      </button>
      {savedFlag && (
        <span className="muted" role="status" style={{ fontSize: "0.82rem" }}>
          Saved{" "}
          {lastPrev !== null && (
            <button type="button" className="link-btn" onClick={handleUndo} disabled={saving}>
              Undo
            </button>
          )}
        </span>
      )}
    </span>
  );
}
