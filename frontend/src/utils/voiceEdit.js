/**
 * Pure helper utilities for Speak-to-fix diff selection, PATCH payload assembly,
 * Undo payload assembly, and browser SpeechRecognition capability checks.
 */

export const VOICE_EXAMPLE_CHIPS = [
  "total is 691",
  "category Groceries",
  "mark as business",
  "add tag office",
];

export const VOICE_LOCALE_OPTIONS = [
  { value: "en-IN", label: "English (India)" },
  { value: "hi-IN", label: "Hindi (India)" },
];

export const FIELD_LABELS = {
  total: "Total",
  invoiceDate: "Invoice Date",
  vendorName: "Vendor Name",
  category: "Category",
  expenseType: "Expense Type",
  clientProject: "Client / Project",
  reimbursable: "Reimbursable",
  tags: "Tags",
  taxableValue: "Taxable Value",
  cgst: "CGST",
  sgst: "SGST",
  igst: "IGST",
  cess: "Cess",
};

export function getSpeechRecognitionCtor(win = typeof window !== "undefined" ? window : null) {
  if (!win) return null;
  return win.SpeechRecognition || win.webkitSpeechRecognition || null;
}

export function formatPatchValue(val) {
  if (val === null || val === undefined || val === "") {
    return "—";
  }
  if (Array.isArray(val)) {
    return val.length > 0 ? val.join(", ") : "(none)";
  }
  if (typeof val === "boolean") {
    return val ? "Yes" : "No";
  }
  return String(val);
}

/**
 * Initialise diff row checkbox state: checked by default unless flagged "check".
 */
export function buildInitialDiffSelection(patch) {
  const selection = {};
  for (const [field, entry] of Object.entries(patch || {})) {
    selection[field] = entry?.flag !== "check";
  }
  return selection;
}

/**
 * Build an optimistic-locked PATCH body from checked diff fields, plus the
 * matching previous values map for the 30-second Undo action.
 */
export function buildApplyPatchPayload({ patch, selectedFields, baseVersion }) {
  if (!patch || typeof patch !== "object") return null;
  const payload = { version: baseVersion };
  const previousValues = {};
  const appliedFields = [];

  for (const [field, entry] of Object.entries(patch)) {
    if (!selectedFields?.[field]) continue;
    payload[field] = entry.new;
    previousValues[field] = entry.old;
    appliedFields.push(field);
  }

  if (appliedFields.length === 0) {
    return null;
  }

  return { payload, previousValues, appliedFields };
}

export function buildUndoPatchPayload({ previousValues, currentVersion }) {
  if (!previousValues || Object.keys(previousValues).length === 0) {
    return null;
  }
  return {
    version: currentVersion,
    ...previousValues,
  };
}
