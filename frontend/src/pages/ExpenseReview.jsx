import { useCallback, useEffect, useMemo, useState } from "react";
import {
  confirmExpense,
  createWarrantyItem,
  getAutopilotSettings,
  getCategories,
  getExpenseDetail,
  linkCreditNote,
  listWarrantyItems,
  markRefundPending,
  recategorizeExpenses,
  unlinkCreditNote,
  updateExpense,
  verifyExpenseGstin,
  reCheckExpense,
} from "../api/client";
import CategoryBadge from "../components/CategoryBadge";
import RecategorizeDialog from "../components/RecategorizeDialog";
import ShopAvatar from "../components/ShopAvatar";
import SpeakToFix from "../components/SpeakToFix";
import StatusBadge from "../components/StatusBadge";
import { validateExpenseForm } from "../utils/validation";

function toFormState(expense) {
  return {
    vendorName: expense?.vendorName ?? "",
    invoiceDate: expense?.invoiceDate ?? "",
    invoiceNumber: expense?.invoiceNumber ?? "",
    currency: expense?.currency ?? "INR",
    subtotal: expense?.subtotal ?? "",
    tax: expense?.tax ?? "",
    total: expense?.total ?? "",
    taxableValue: expense?.taxableValue ?? "",
    cgst: expense?.cgst ?? "",
    sgst: expense?.sgst ?? "",
    igst: expense?.igst ?? "",
    cess: expense?.cess ?? "",
    gstin: expense?.gstin ?? "",
    category: expense?.category ?? "",
    documentType: expense?.documentType ?? "INVOICE",
    paymentMethod: expense?.paymentMethod ?? "UNKNOWN",
    lineItems: (expense?.lineItems || []).map((item) => ({
      description: item.description ?? "",
      quantity: item.quantity ?? "",
      unitPrice: item.unitPrice ?? "",
      price: item.price ?? "",
    })),
  };
}

function groupIssuesBySeverity(issues = []) {
  const groups = { ERROR: [], WARNING: [], INFO: [] };
  for (const issue of issues) {
    const sev = issue?.severity || "INFO";
    if (!groups[sev]) groups[sev] = [];
    groups[sev].push(issue);
  }
  return groups;
}

export default function ExpenseReview({
  expenseId,
  queueIds = [],
  onSelectExpense,
  onBack,
  onRefreshCounts,
}) {
  const [detail, setDetail] = useState(null);
  const [categories, setCategories] = useState([]);
  const [form, setForm] = useState(() => toFormState(null));
  const [focusedField, setFocusedField] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [forceConfirm, setForceConfirm] = useState(false);
  const [imageZoomed, setImageZoomed] = useState(false);
  const [recatPrompt, setRecatPrompt] = useState(null);
  const [recatBusy, setRecatBusy] = useState(false);
  const [warrantyItems, setWarrantyItems] = useState([]);
  const [newWarrantyDesc, setNewWarrantyDesc] = useState("");
  const [newWarrantyMonths, setNewWarrantyMonths] = useState("");
  const [addingWarranty, setAddingWarranty] = useState(false);
  const [refundExpectedByInput, setRefundExpectedByInput] = useState("");
  const [refundBusy, setRefundBusy] = useState(false);
  const [manualLinkId, setManualLinkId] = useState("");
  const [error, setError] = useState("");
  const [autopilotLimits, setAutopilotLimits] = useState(null);
  const [conflictMsg, setConflictMsg] = useState("");
  const [successMsg, setSuccessMsg] = useState("");
  const [clientErrors, setClientErrors] = useState({});

  const loadExpense = useCallback(async () => {
    setLoading(true);
    setError("");
    setClientErrors({});
    try {
      const [data, catRes, wRes, apRes] = await Promise.all([
        getExpenseDetail(expenseId),
        getCategories(),
        listWarrantyItems({ expenseId }).catch(() => ({ items: [] })),
        getAutopilotSettings().catch(() => null),
      ]);
      setDetail(data);
      setCategories(catRes.categories || []);
      setForm(toFormState(data.expense));
      setWarrantyItems(wRes.items || []);
      if (apRes?.settings) setAutopilotLimits(apRes.settings);
    } catch (err) {
      setError(err.message || "Failed to load expense.");
    } finally {
      setLoading(false);
    }
  }, [expenseId]);

  useEffect(() => {
    setConflictMsg("");
    setSuccessMsg("");
    setForceConfirm(false);
    setRecatPrompt(null);
    setFocusedField("");
    loadExpense();
  }, [loadExpense]);

  const expense = detail?.expense;
  const receipt = detail?.receipt;
  const originalUrl = detail?.originalUrl;
  const groupedIssues = useMemo(
    () => groupIssuesBySeverity(expense?.issues || []),
    [expense?.issues]
  );
  const hasErrors = groupedIssues.ERROR.length > 0;
  const activeBox = focusedField ? expense?.fieldGeometry?.[focusedField] : null;

  const currentIdx = queueIds.indexOf(expenseId);
  const nextExpenseId =
    currentIdx >= 0 && currentIdx + 1 < queueIds.length
      ? queueIds[currentIdx + 1]
      : null;

  function setField(name, value) {
    setForm((prev) => ({ ...prev, [name]: value }));
    setClientErrors((prev) => {
      if (!prev[name]) return prev;
      const copy = { ...prev };
      delete copy[name];
      return copy;
    });
  }

  function updateLineItem(index, key, value) {
    setForm((prev) => {
      const next = prev.lineItems.map((row, idx) =>
        idx === index ? { ...row, [key]: value } : row
      );
      return { ...prev, lineItems: next };
    });
  }

  function addLineItem() {
    setForm((prev) => ({
      ...prev,
      lineItems: [
        ...prev.lineItems,
        { description: "", quantity: "1", unitPrice: "", price: "" },
      ],
    }));
  }

  function removeLineItem(index) {
    setForm((prev) => ({
      ...prev,
      lineItems: prev.lineItems.filter((_, idx) => idx !== index),
    }));
  }

  function applyAlternative(field, value) {
    if (value === null || value === undefined) return;
    setField(field, String(value));
    setSuccessMsg(`Applied alternative value for ${field}. Click Save to validate.`);
  }

  async function handleSave(event) {
    event.preventDefault();
    setError("");
    setConflictMsg("");
    setSuccessMsg("");

    const validationErrs = validateExpenseForm(form);
    if (Object.keys(validationErrs).length > 0) {
      setClientErrors(validationErrs);
      return;
    }

    const previousCategory = expense?.category || "";
    const chosenCategory = form.category || "";

    setSaving(true);
    try {
      const payload = {
        version: expense.version || 1,
        vendorName: form.vendorName.trim() || null,
        invoiceDate: form.invoiceDate.trim() || null,
        invoiceNumber: form.invoiceNumber.trim() || null,
        currency: form.currency.trim() || null,
        subtotal: form.subtotal === "" ? null : String(form.subtotal).trim(),
        tax: form.tax === "" ? null : String(form.tax).trim(),
        total: form.total === "" ? null : String(form.total).trim(),
        taxableValue: form.taxableValue === "" ? null : String(form.taxableValue).trim(),
        cgst: form.cgst === "" ? null : String(form.cgst).trim(),
        sgst: form.sgst === "" ? null : String(form.sgst).trim(),
        igst: form.igst === "" ? null : String(form.igst).trim(),
        cess: form.cess === "" ? null : String(form.cess).trim(),
        gstin: form.gstin.trim() ? form.gstin.trim().toUpperCase() : null,
        documentType: form.documentType || "INVOICE",
        paymentMethod: form.paymentMethod || "UNKNOWN",
        lineItems: form.lineItems.map((item) => ({
          description: item.description.trim() || null,
          quantity: item.quantity === "" ? null : String(item.quantity).trim(),
          unitPrice: item.unitPrice === "" ? null : String(item.unitPrice).trim(),
          price: item.price === "" ? null : String(item.price).trim(),
        })),
      };
      if (chosenCategory) {
        payload.category = chosenCategory;
      }

      const res = await updateExpense(expenseId, payload);
      setDetail((prev) => ({ ...prev, expense: res.expense }));
      setForm(toFormState(res.expense));
      setSuccessMsg(`Saved! Status is now ${res.expense.status}.`);
      if (typeof onRefreshCounts === "function") {
        onRefreshCounts();
      }

      if (chosenCategory && chosenCategory !== previousCategory && res.expense.vendorKey) {
        try {
          const dry = await recategorizeExpenses({
            vendorKey: res.expense.vendorKey,
            category: chosenCategory,
            dryRun: true,
          });
          if (dry.count > 0) {
            setRecatPrompt({
              vendorKey: res.expense.vendorKey,
              vendorLabel: res.expense.vendorName || res.expense.vendorKey,
              category: chosenCategory,
              count: dry.count,
              examples: dry.examples || [],
            });
          }
        } catch {
          // Optional dry-run preview failure does not block save.
        }
      }
    } catch (err) {
      if (err.status === 409) {
        setConflictMsg(
          "Conflict (409): Another update was saved since you loaded this expense. Reloaded the latest version."
        );
        await loadExpense();
      } else {
        setError(err.message || "Failed to save changes.");
      }
    } finally {
      setSaving(false);
    }
  }

  async function handleApplyRecategorize() {
    if (!recatPrompt) return;
    setRecatBusy(true);
    setError("");
    try {
      const res = await recategorizeExpenses({
        vendorKey: recatPrompt.vendorKey,
        category: recatPrompt.category,
        dryRun: false,
      });
      setSuccessMsg(
        `Applied '${recatPrompt.category}' to ${res.updatedCount} earlier expense(s).`
      );
      setRecatPrompt(null);
    } catch (err) {
      setError(err.message || "Failed to apply category to earlier expenses.");
    } finally {
      setRecatBusy(false);
    }
  }

  async function handleConfirm(advanceNext = false) {
    setError("");
    setConflictMsg("");
    setSuccessMsg("");
    setConfirming(true);
    try {
      const res = await confirmExpense(expenseId, {
        force: forceConfirm,
        version: expense.version || 1,
      });
      setDetail((prev) => ({ ...prev, expense: res.expense }));
      setForm(toFormState(res.expense));
      setSuccessMsg("Expense confirmed.");
      if (typeof onRefreshCounts === "function") {
        onRefreshCounts();
      }
      if (advanceNext && nextExpenseId && typeof onSelectExpense === "function") {
        onSelectExpense(nextExpenseId);
      }
    } catch (err) {
      if (err.status === 409) {
        setConflictMsg(
          "Conflict (409): Another update occurred before confirmation. Reloaded the latest version."
        );
        await loadExpense();
      } else {
        setError(err.message || "Unable to confirm expense.");
      }
    } finally {
      setConfirming(false);
    }
  }

  function renderAlternatives(field) {
    const alt = expense?.alternatives?.[field];
    if (!alt) return null;
    return (
      <div className="alt-row">
        {alt.textract !== null && alt.textract !== undefined && (
          <button
            type="button"
            className="alt-chip"
            onClick={() => applyAlternative(field, alt.textract)}
          >
            Textract read: <strong>{String(alt.textract)}</strong>
          </button>
        )}
        {alt.bedrock !== null && alt.bedrock !== undefined && (
          <button
            type="button"
            className="alt-chip"
            onClick={() => applyAlternative(field, alt.bedrock)}
          >
            AI read: <strong>{String(alt.bedrock)}</strong>
          </button>
        )}
      </div>
    );
  }

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            &larr; Back
          </button>
          <h2 style={{ marginTop: "0.75rem" }}>Review Expense</h2>
          <p className="muted">
            <code>{expenseId}</code>
            {expense?.version ? ` · v${expense.version}` : ""}
          </p>
        </div>
        <div className="button-row" style={{ alignItems: "center" }}>
          {expense?.status && (
            <span className={`badge badge-${expense.status.toLowerCase()}`}>
              {expense.status}
            </span>
          )}
          {nextExpenseId && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => onSelectExpense(nextExpenseId)}
            >
              Next item &rarr;
            </button>
          )}
        </div>
      </div>

      {conflictMsg && <div className="alert alert-error" role="alert">{conflictMsg}</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {successMsg && <div className="alert alert-success" role="status">{successMsg}</div>}

      <RecategorizeDialog
        promptState={recatPrompt}
        busy={recatBusy}
        onApply={handleApplyRecategorize}
        onDismiss={() => setRecatPrompt(null)}
      />

      {loading && !expense ? (
        <p className="muted">Loading expense...</p>
      ) : !expense ? (
        <p className="muted">Expense not found.</p>
      ) : (
        <>
        <div className="review-vendor-header">
          <div className="review-vendor-left">
            <ShopAvatar name={expense.vendorName || "Unknown"} size="lg" />
            <div>
              <h3 style={{ margin: 0 }}>{expense.vendorName || "Unknown vendor"}</h3>
              <div className="muted" style={{ margin: "2px 0 0", fontSize: "0.85rem" }}>
                {expense.invoiceDate || "No date"} &middot; {expense.invoiceNumber || "No invoice #"}
              </div>
            </div>
          </div>
          <div className="review-vendor-right">
            <span className="review-vendor-total money">
              {expense.currency || "INR"} {expense.total ?? "0.00"}
            </span>
            <StatusBadge status={expense.status} />
          </div>
        </div>

        <div className="detail-grid">
          <div className="preview-pane preview-pane-sticky">
            <div className="section-header" style={{ marginBottom: "0.5rem" }}>
              <h3 style={{ margin: 0 }}>Receipt Preview</h3>
              {originalUrl && receipt?.contentType !== "application/pdf" && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  aria-pressed={imageZoomed}
                  onClick={() => setImageZoomed((z) => !z)}
                >
                  {imageZoomed ? "Reset zoom" : "Zoom 1.5x"}
                </button>
              )}
            </div>
            {focusedField && activeBox && (
              <p className="helper-text">
                Highlighting <strong>{focusedField}</strong> bounding box from Textract.
              </p>
            )}
            {!originalUrl ? (
              <p className="muted">Original file preview unavailable.</p>
            ) : receipt?.contentType === "application/pdf" ? (
              <div>
                <iframe title="Receipt PDF" src={originalUrl} className="pdf-preview" />
                <p style={{ marginTop: "0.5rem" }}>
                  <a href={originalUrl} target="_blank" rel="noreferrer">
                    Open PDF in new tab
                  </a>
                </p>
              </div>
            ) : (
              <div className={`image-bbox-wrap ${imageZoomed ? "image-zoomed" : ""}`}>
                <img
                  src={originalUrl}
                  alt={receipt?.fileName || "Receipt image"}
                  className="image-preview"
                />
                {activeBox && (
                  <svg
                    className="bbox-overlay"
                    viewBox="0 0 1 1"
                    preserveAspectRatio="none"
                    aria-hidden="true"
                  >
                    <rect
                      x={activeBox.left}
                      y={activeBox.top}
                      width={activeBox.width}
                      height={activeBox.height}
                      fill="rgba(37, 99, 235, 0.18)"
                      stroke="#1d4ed8"
                      strokeWidth="0.006"
                    />
                  </svg>
                )}
              </div>
            )}

            <div style={{ marginTop: "1.25rem" }}>
              {expense?.gstinWarning && !expense?.gstinVerified && (
                <div className="alert alert-warning" style={{ marginBottom: "0.75rem", display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
                  <span>
                    <strong>GSTIN warning:</strong> {expense.gstinWarning} ({expense.gstin})
                  </span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={async () => {
                      await verifyExpenseGstin(expense.expenseId);
                      await loadExpense();
                    }}
                  >
                    Mark as verified
                  </button>
                </div>
              )}
              {expense?.taxBreakupWarning && !expense?.taxVerified && (
                <div className="alert alert-warning" style={{ marginBottom: "0.75rem", display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
                  <span>
                    <strong>Tax breakup notice:</strong> {expense.taxBreakupWarning}
                  </span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={async () => {
                      await verifyExpenseGstin(expense.expenseId);
                      await loadExpense();
                    }}
                  >
                    Mark as verified
                  </button>
                </div>
              )}
              {expense?.status === "NEEDS_REVIEW" && (expense?.autopilotReason || expense?.autopilotReasons?.length > 0 || expense?.needsReview) && (
                <div className="alert alert-warning" style={{ marginBottom: "0.75rem" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "0.75rem", flexWrap: "wrap" }}>
                    <div>
                      <strong>Held back because:</strong>
                      {Array.isArray(expense?.autopilotReasons) && expense.autopilotReasons.length > 0 ? (
                        <ul style={{ margin: "0.35rem 0 0.25rem 1.25rem", padding: 0 }}>
                          {expense.autopilotReasons.map((r, idx) => (
                            <li key={`${r.code || "reason"}-${idx}`}>
                              {r.humanSentence || r.code}{" "}
                              {r.code ? <code style={{ fontSize: "0.78rem" }}>({r.code})</code> : null}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <> {expense.autopilotReason || "Flagged for manual review."}</>
                      )}
                      <div style={{ fontSize: "0.85rem", marginTop: "0.2rem" }}>
                        Confirm once and Autopilot will remember this supplier.
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={async () => {
                        await reCheckExpense(expense.expenseId);
                        await loadExpense();
                      }}
                    >
                      Re-check this bill
                    </button>
                  </div>
                  {Array.isArray(expense?.autopilotDecision?.failingCodes) && expense.autopilotDecision.failingCodes.length > 0 && (
                    <div style={{ fontSize: "0.82rem", marginTop: "0.2rem" }}>
                      Failing checks: <code>{expense.autopilotDecision.failingCodes.join(", ")}</code>
                    </div>
                  )}
                  {autopilotLimits && (
                    <div style={{ fontSize: "0.85rem", marginTop: "0.25rem" }}>
                      Active limits ({autopilotLimits.accountType || "PERSONAL"}): safety ₹{Number(autopilotLimits.safetyLimitInr || 10000).toLocaleString("en-IN")}, new supplier ₹{Number(autopilotLimits.firstTimeVendorLimitInr || 3000).toLocaleString("en-IN")}.
                    </div>
                  )}
                </div>
              )}
              <h3>Validation Issues</h3>
              {(expense.issues || []).length === 0 ? (
                <div className="alert alert-success">No validation issues remaining.</div>
              ) : (
                <div className="issues-stack">
                  {["ERROR", "WARNING", "INFO"].map((sev) =>
                    groupedIssues[sev].length > 0 ? (
                      <div key={sev} className="issue-group">
                        <h4 className="issue-group-title">
                          <span className={`sev-badge sev-${sev.toLowerCase()}`}>{sev}</span>{" "}
                          ({groupedIssues[sev].length})
                        </h4>
                        <ul className="issue-list">
                          {groupedIssues[sev].map((issue, idx) => (
                            <li key={`${issue.code}-${issue.field || "doc"}-${idx}`}>
                              <strong>{issue.code}</strong>
                              {issue.field ? ` [${issue.field}]` : ""}: {issue.message}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null
                  )}
                </div>
              )}
            </div>
          </div>

          <div className="extracted-pane">
            <h3>Edit &amp; Confirm</h3>
            <SpeakToFix
              expense={expense}
              onApplied={(updated) => {
                setDetail((prev) => (prev ? { ...prev, expense: updated } : prev));
                setForm(toFormState(updated));
                setConflictMsg("");
                setError("");
                setSuccessMsg(`Voice edit applied! Status is now ${updated.status}.`);
                if (typeof onRefreshCounts === "function") {
                  onRefreshCounts();
                }
              }}
              onReloadExpense={loadExpense}
            />
            <form onSubmit={handleSave} className="form-stack" noValidate>
              <div className="field">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}>
                  <label htmlFor="review-category">Category</label>
                  <CategoryBadge
                    category={expense.category}
                    categorySource={expense.categorySource}
                    categoryConfidence={expense.categoryConfidence}
                    categoryRationale={expense.categoryRationale}
                  />
                </div>
                <select
                  id="review-category"
                  className="select-input"
                  value={form.category}
                  onChange={(e) => setField("category", e.target.value)}
                >
                  <option value="">-- Uncategorised --</option>
                  {categories.map((cat) => (
                    <option key={cat.categoryName} value={cat.categoryName}>
                      {cat.categoryName}
                    </option>
                  ))}
                </select>
              </div>

              <div className="field">
                <label htmlFor="review-vendorName">
                  Vendor Name{" "}
                  {expense.fieldSource?.vendorName && (
                    <span className="source-tag">{expense.fieldSource.vendorName}</span>
                  )}
                </label>
                <input
                  id="review-vendorName"
                  type="text"
                  value={form.vendorName}
                  onFocus={() => setFocusedField("vendorName")}
                  onChange={(e) => setField("vendorName", e.target.value)}
                  aria-invalid={Boolean(clientErrors.vendorName)}
                />
                {clientErrors.vendorName && (
                  <span className="field-error">{clientErrors.vendorName}</span>
                )}
                {renderAlternatives("vendorName")}
              </div>

              <div className="form-two-col">
                <div className="field">
                  <label htmlFor="review-invoiceDate">
                    Invoice Date (yyyy-mm-dd){" "}
                    {expense.fieldSource?.invoiceDate && (
                      <span className="source-tag">{expense.fieldSource.invoiceDate}</span>
                    )}
                  </label>
                  <input
                    id="review-invoiceDate"
                    type="text"
                    placeholder="2026-12-18"
                    value={form.invoiceDate}
                    onFocus={() => setFocusedField("invoiceDate")}
                    onChange={(e) => setField("invoiceDate", e.target.value)}
                    aria-invalid={Boolean(clientErrors.invoiceDate)}
                  />
                  {clientErrors.invoiceDate && (
                    <span className="field-error">{clientErrors.invoiceDate}</span>
                  )}
                  {renderAlternatives("invoiceDate")}
                </div>

                <div className="field">
                  <label htmlFor="review-invoiceNumber">Invoice Number</label>
                  <input
                    id="review-invoiceNumber"
                    type="text"
                    value={form.invoiceNumber}
                    onFocus={() => setFocusedField("invoiceNumber")}
                    onChange={(e) => setField("invoiceNumber", e.target.value)}
                  />
                  {renderAlternatives("invoiceNumber")}
                </div>
              </div>

              <div className="form-two-col">
                <div className="field">
                  <label htmlFor="review-gstin">GSTIN</label>
                  <input
                    id="review-gstin"
                    type="text"
                    maxLength={15}
                    value={form.gstin}
                    onFocus={() => setFocusedField("gstin")}
                    onChange={(e) => setField("gstin", e.target.value.toUpperCase())}
                    aria-invalid={Boolean(clientErrors.gstin)}
                  />
                  {clientErrors.gstin && (
                    <span className="field-error">{clientErrors.gstin}</span>
                  )}
                  {renderAlternatives("gstin")}
                </div>

                <div className="field">
                  <label htmlFor="review-currency">Currency</label>
                  <input
                    id="review-currency"
                    type="text"
                    maxLength={10}
                    value={form.currency}
                    onFocus={() => setFocusedField("currency")}
                    onChange={(e) => setField("currency", e.target.value.toUpperCase())}
                  />
                </div>
              </div>

              <div className="form-two-col">
                <div className="field">
                  <label htmlFor="review-documentType">Document Type</label>
                  <select
                    id="review-documentType"
                    className="select-input"
                    value={form.documentType}
                    onChange={(e) => setField("documentType", e.target.value)}
                  >
                    <option value="INVOICE">INVOICE</option>
                    <option value="CREDIT_NOTE">CREDIT_NOTE</option>
                    <option value="RETURN">RETURN</option>
                    <option value="OTHER">OTHER</option>
                  </select>
                </div>

                <div className="field">
                  <label htmlFor="review-paymentMethod">
                    Payment Method{" "}
                    {expense.paymentMethodSource && (
                      <span className="source-tag">{expense.paymentMethodSource}</span>
                    )}
                  </label>
                  <select
                    id="review-paymentMethod"
                    className="select-input"
                    value={form.paymentMethod}
                    onChange={(e) => setField("paymentMethod", e.target.value)}
                  >
                    <option value="UNKNOWN">UNKNOWN</option>
                    <option value="UPI">UPI</option>
                    <option value="CARD">CARD</option>
                    <option value="NETBANKING">NETBANKING</option>
                    <option value="WALLET">WALLET</option>
                    <option value="CASH">CASH</option>
                  </select>
                </div>
              </div>

              <div className="form-three-col">
                <div className="field">
                  <label htmlFor="review-subtotal">Subtotal</label>
                  <input
                    id="review-subtotal"
                    type="text"
                    inputMode="decimal"
                    value={form.subtotal}
                    onFocus={() => setFocusedField("subtotal")}
                    onChange={(e) => setField("subtotal", e.target.value)}
                    aria-invalid={Boolean(clientErrors.subtotal)}
                  />
                  {clientErrors.subtotal && (
                    <span className="field-error">{clientErrors.subtotal}</span>
                  )}
                  {renderAlternatives("subtotal")}
                </div>

                <div className="field">
                  <label htmlFor="review-tax">Tax</label>
                  <input
                    id="review-tax"
                    type="text"
                    inputMode="decimal"
                    value={form.tax}
                    onFocus={() => setFocusedField("tax")}
                    onChange={(e) => setField("tax", e.target.value)}
                    aria-invalid={Boolean(clientErrors.tax)}
                  />
                  {clientErrors.tax && (
                    <span className="field-error">{clientErrors.tax}</span>
                  )}
                  {renderAlternatives("tax")}
                </div>

                <div className="field">
                  <label htmlFor="review-total">
                    Total{" "}
                    {expense.fieldSource?.total && (
                      <span className="source-tag">{expense.fieldSource.total}</span>
                    )}
                  </label>
                  <input
                    id="review-total"
                    type="text"
                    inputMode="decimal"
                    value={form.total}
                    onFocus={() => setFocusedField("total")}
                    onChange={(e) => setField("total", e.target.value)}
                    aria-invalid={Boolean(clientErrors.total)}
                  />
                  {clientErrors.total && (
                    <span className="field-error">{clientErrors.total}</span>
                  )}
                  {renderAlternatives("total")}
                </div>
              </div>

              <div className="gst-breakup-panel">
                <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                  <h4 style={{ margin: 0 }}>GST breakup</h4>
                  <span className="source-tag">
                    {expense.taxBreakupSource || "NONE"}
                  </span>
                </div>
                <p className="helper-text" style={{ marginTop: 0 }}>
                  Leave unknown values blank (never enter zero unless printed as 0.00).
                </p>

                <div className="form-three-col">
                  <div className="field">
                    <label htmlFor="review-taxableValue">
                      Taxable Value{" "}
                      {expense.taxableValueDerived && (
                        <span className="source-tag">derived</span>
                      )}
                    </label>
                    <input
                      id="review-taxableValue"
                      type="text"
                      inputMode="decimal"
                      placeholder="Empty if unknown"
                      value={form.taxableValue}
                      onFocus={() => setFocusedField("taxableValue")}
                      onChange={(e) => setField("taxableValue", e.target.value)}
                      aria-invalid={Boolean(clientErrors.taxableValue)}
                    />
                    {clientErrors.taxableValue && (
                      <span className="field-error">{clientErrors.taxableValue}</span>
                    )}
                  </div>

                  <div className="field">
                    <label htmlFor="review-cgst">
                      CGST{" "}
                      {expense.rates?.cgst !== null && expense.rates?.cgst !== undefined && (
                        <span className="source-tag">@ {expense.rates.cgst}%</span>
                      )}
                    </label>
                    <input
                      id="review-cgst"
                      type="text"
                      inputMode="decimal"
                      placeholder="Empty if unknown"
                      value={form.cgst}
                      onFocus={() => setFocusedField("cgst")}
                      onChange={(e) => setField("cgst", e.target.value)}
                      aria-invalid={Boolean(clientErrors.cgst)}
                    />
                    {clientErrors.cgst && (
                      <span className="field-error">{clientErrors.cgst}</span>
                    )}
                  </div>

                  <div className="field">
                    <label htmlFor="review-sgst">
                      SGST / UTGST{" "}
                      {expense.rates?.sgst !== null && expense.rates?.sgst !== undefined && (
                        <span className="source-tag">@ {expense.rates.sgst}%</span>
                      )}
                    </label>
                    <input
                      id="review-sgst"
                      type="text"
                      inputMode="decimal"
                      placeholder="Empty if unknown"
                      value={form.sgst}
                      onFocus={() => setFocusedField("sgst")}
                      onChange={(e) => setField("sgst", e.target.value)}
                      aria-invalid={Boolean(clientErrors.sgst)}
                    />
                    {clientErrors.sgst && (
                      <span className="field-error">{clientErrors.sgst}</span>
                    )}
                  </div>
                </div>

                <div className="form-two-col" style={{ marginTop: "0.75rem" }}>
                  <div className="field">
                    <label htmlFor="review-igst">
                      IGST{" "}
                      {expense.rates?.igst !== null && expense.rates?.igst !== undefined && (
                        <span className="source-tag">@ {expense.rates.igst}%</span>
                      )}
                    </label>
                    <input
                      id="review-igst"
                      type="text"
                      inputMode="decimal"
                      placeholder="Empty if unknown"
                      value={form.igst}
                      onFocus={() => setFocusedField("igst")}
                      onChange={(e) => setField("igst", e.target.value)}
                      aria-invalid={Boolean(clientErrors.igst)}
                    />
                    {clientErrors.igst && (
                      <span className="field-error">{clientErrors.igst}</span>
                    )}
                  </div>

                  <div className="field">
                    <label htmlFor="review-cess">
                      Cess{" "}
                      {expense.rates?.cess !== null && expense.rates?.cess !== undefined && (
                        <span className="source-tag">@ {expense.rates.cess}%</span>
                      )}
                    </label>
                    <input
                      id="review-cess"
                      type="text"
                      inputMode="decimal"
                      placeholder="Empty if unknown"
                      value={form.cess}
                      onFocus={() => setFocusedField("cess")}
                      onChange={(e) => setField("cess", e.target.value)}
                      aria-invalid={Boolean(clientErrors.cess)}
                    />
                    {clientErrors.cess && (
                      <span className="field-error">{clientErrors.cess}</span>
                    )}
                  </div>
                </div>
              </div>

              <div>
                <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                  <h4 style={{ margin: 0 }}>Line Items</h4>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={addLineItem}>
                    + Add Item
                  </button>
                </div>

                {form.lineItems.length === 0 ? (
                  <p className="muted">No line items.</p>
                ) : (
                  <div className="table-wrap">
                    <table className="receipts-table">
                      <thead>
                        <tr>
                          <th>Description</th>
                          <th>Qty</th>
                          <th>Unit Price</th>
                          <th>Price</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {form.lineItems.map((item, idx) => (
                          <tr key={idx}>
                            <td>
                              <input
                                type="text"
                                aria-label={`Line item ${idx + 1} description`}
                                className="table-input"
                                value={item.description}
                                onChange={(e) => updateLineItem(idx, "description", e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                aria-label={`Line item ${idx + 1} quantity`}
                                className="table-input table-input-sm"
                                value={item.quantity}
                                onChange={(e) => updateLineItem(idx, "quantity", e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                aria-label={`Line item ${idx + 1} unit price`}
                                className="table-input table-input-sm"
                                value={item.unitPrice}
                                onChange={(e) => updateLineItem(idx, "unitPrice", e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                aria-label={`Line item ${idx + 1} price`}
                                className="table-input table-input-sm"
                                value={item.price}
                                onChange={(e) => updateLineItem(idx, "price", e.target.value)}
                              />
                            </td>
                            <td>
                              <button
                                type="button"
                                className="btn btn-secondary btn-sm"
                                onClick={() => removeLineItem(idx)}
                                aria-label={`Remove line item ${idx + 1}`}
                              >
                                &times;
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {hasErrors && (
                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={forceConfirm}
                    onChange={(e) => setForceConfirm(e.target.checked)}
                  />
                  <span>Force confirm despite remaining ERROR issues</span>
                </label>
              )}

              <div className="button-row review-sticky-actions" style={{ flexWrap: "wrap" }}>
                <button type="submit" className="btn btn-secondary" disabled={saving || confirming}>
                  {saving ? "Saving..." : "Save"}
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={saving || confirming || (hasErrors && !forceConfirm)}
                  onClick={() => handleConfirm(false)}
                >
                  {confirming ? "Confirming..." : "Confirm"}
                </button>
                {nextExpenseId && (
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={saving || confirming || (hasErrors && !forceConfirm)}
                    onClick={() => handleConfirm(true)}
                  >
                    Confirm and next &rarr;
                  </button>
                )}
                {nextExpenseId && (
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => onSelectExpense(nextExpenseId)}
                  >
                    Next item &rarr;
                  </button>
                )}
              </div>
            </form>

            <div style={{ marginTop: "1.5rem" }}>
              <h4>Refund &amp; Credit Note Tracking</h4>
              <div className="filter-chip-row" style={{ marginBottom: "0.65rem" }}>
                <span className="source-tag">
                  Refund status: <strong>{expense.refundStatus || "NONE"}</strong>
                </span>
                {expense.refundExpectedBy && (
                  <span className="source-tag">Expected by: {expense.refundExpectedBy}</span>
                )}
                {Number(expense.refundedAmount || 0) > 0 && (
                  <span className="source-tag">
                    Refunded: {expense.currency || "INR"} {expense.refundedAmount}
                  </span>
                )}
                {expense.linkedExpenseId && (
                  <span className="badge badge-confirmed">
                    Linked invoice: {expense.linkedExpenseId}
                  </span>
                )}
              </div>

              {(expense.documentType === "CREDIT_NOTE" || expense.documentType === "RETURN") ? (
                <div className="insight-card" style={{ marginBottom: "0.75rem" }}>
                  <strong>Possible Matches &amp; Linking</strong>
                  {expense.linkedExpenseId ? (
                    <div className="button-row" style={{ marginTop: "0.5rem", alignItems: "center" }}>
                      <span>Linked to original invoice <code>{expense.linkedExpenseId}</code>.</span>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={refundBusy}
                        onClick={async () => {
                          setRefundBusy(true);
                          setError("");
                          try {
                            const res = await unlinkCreditNote(expense.expenseId);
                            setDetail((prev) => (prev ? { ...prev, expense: res.expense } : prev));
                            setSuccessMsg("Unlinked credit note from original invoice.");
                          } catch (err) {
                            setError(err.message || "Failed to unlink credit note.");
                          } finally {
                            setRefundBusy(false);
                          }
                        }}
                      >
                        Unlink
                      </button>
                    </div>
                  ) : (
                    <>
                      {(expense.suggestedMatches || []).length === 0 ? (
                        <p className="muted" style={{ marginTop: "0.35rem" }}>
                          No automatic invoice matches found yet.
                        </p>
                      ) : (
                        <ul className="issue-list" style={{ marginTop: "0.35rem" }}>
                          {expense.suggestedMatches.map((m) => (
                            <li key={m.expenseId} style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
                              <span>
                                <strong>{m.vendorName || m.expenseId}</strong> ({m.invoiceDate}, {expense.currency || "INR"} {m.total}, {m.score}% match) — {m.reason}
                              </span>
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                disabled={refundBusy}
                                onClick={async () => {
                                  setRefundBusy(true);
                                  setError("");
                                  try {
                                    const res = await linkCreditNote(expense.expenseId, m.expenseId);
                                    setDetail((prev) => (prev ? { ...prev, expense: res.expense } : prev));
                                    setSuccessMsg(`Linked credit note to invoice ${m.expenseId}.`);
                                  } catch (err) {
                                    setError(err.message || "Failed to link credit note.");
                                  } finally {
                                    setRefundBusy(false);
                                  }
                                }}
                              >
                                Link
                              </button>
                            </li>
                          ))}
                        </ul>
                      )}
                      <div className="button-row" style={{ marginTop: "0.5rem", alignItems: "center" }}>
                        <input
                          type="text"
                          aria-label="Manual original invoice ID"
                          placeholder="Or enter original expenseId..."
                          value={manualLinkId}
                          onChange={(e) => setManualLinkId(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={refundBusy || !manualLinkId.trim()}
                          onClick={async () => {
                            setRefundBusy(true);
                            setError("");
                            try {
                              const res = await linkCreditNote(expense.expenseId, manualLinkId.trim());
                              setManualLinkId("");
                              setDetail((prev) => (prev ? { ...prev, expense: res.expense } : prev));
                              setSuccessMsg("Linked credit note.");
                            } catch (err) {
                              setError(err.message || "Failed to link credit note.");
                            } finally {
                              setRefundBusy(false);
                            }
                          }}
                        >
                          Link ID
                        </button>
                      </div>
                    </>
                  )}
                </div>
              ) : (
                <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center", marginBottom: "0.75rem" }}>
                  <label htmlFor="refund-expected-by" className="muted" style={{ margin: 0 }}>
                    Expected by:
                  </label>
                  <input
                    id="refund-expected-by"
                    type="date"
                    className="select-input"
                    value={refundExpectedByInput || expense.refundExpectedBy || ""}
                    onChange={(e) => setRefundExpectedByInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={refundBusy}
                    onClick={async () => {
                      setRefundBusy(true);
                      setError("");
                      try {
                        const res = await markRefundPending(expense.expenseId, {
                          status: "PENDING",
                          expectedBy: refundExpectedByInput || undefined,
                          version: expense.version || 1,
                        });
                        setDetail((prev) => (prev ? { ...prev, expense: res.expense } : prev));
                        setSuccessMsg(`Marked refund PENDING (expected ${res.expense.refundExpectedBy}).`);
                      } catch (err) {
                        if (err.status === 409) {
                          setConflictMsg("Conflict (409): Reloaded latest expense.");
                          await loadExpense();
                        } else {
                          setError(err.message || "Failed to mark pending refund.");
                        }
                      } finally {
                        setRefundBusy(false);
                      }
                    }}
                  >
                    Pending refund
                  </button>
                  {expense.refundStatus === "PENDING" && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={refundBusy}
                      onClick={async () => {
                        setRefundBusy(true);
                        setError("");
                        try {
                          const res = await updateExpense(expense.expenseId, {
                            version: expense.version || 1,
                            refundStatus: "REJECTED",
                          });
                          setDetail((prev) => (prev ? { ...prev, expense: res.expense } : prev));
                          setSuccessMsg("Marked refund status as REJECTED.");
                        } catch (err) {
                          setError(err.message || "Failed to update refund status.");
                        } finally {
                          setRefundBusy(false);
                        }
                      }}
                    >
                      Mark Rejected
                    </button>
                  )}
                </div>
              )}

              {(expense.editHistory || []).some((e) =>
                ["refundStatus", "refundExpectedBy", "refundedAmount", "linkedExpenseId"].includes(e.field)
              ) && (
                <div style={{ marginTop: "0.5rem" }}>
                  <strong style={{ fontSize: "0.85rem" }}>Refund Timeline</strong>
                  <ul className="history-list" style={{ marginTop: "0.25rem" }}>
                    {expense.editHistory
                      .filter((e) =>
                        ["refundStatus", "refundExpectedBy", "refundedAmount", "linkedExpenseId"].includes(e.field)
                      )
                      .map((entry, idx) => (
                        <li key={idx}>
                          <code>{entry.field}</code>: <em>{String(entry.old ?? "—")}</em> &rarr;{" "}
                          <strong>{String(entry.new ?? "—")}</strong>{" "}
                          <span className="muted">({entry.timestamp})</span>
                        </li>
                      ))}
                  </ul>
                </div>
              )}
            </div>

            <div style={{ marginTop: "1.5rem" }}>
              <h4>Warranty Items ({warrantyItems.length})</h4>
              {warrantyItems.length === 0 ? (
                <p className="muted" style={{ marginTop: 0 }}>
                  No warranty items recorded for this expense yet.
                </p>
              ) : (
                <ul className="issue-list" style={{ marginBottom: "0.75rem" }}>
                  {warrantyItems.map((w) => (
                    <li key={w.warrantyId}>
                      <strong>{w.itemDescription}</strong> —{" "}
                      {w.warrantyMonths ? `${w.warrantyMonths} months` : "Period not set"}
                      {w.expiresOn ? ` (expires ${w.expiresOn})` : ""} [
                      {w.warrantySource === "PRINTED"
                        ? "Printed on bill"
                        : w.warrantySource === "SUGGESTED"
                          ? "Suggested, verify"
                          : w.warrantySource === "USER"
                            ? "You set this"
                            : "Needs period"}
                      ] — <span className="badge badge-uploaded">{w.status}</span>
                    </li>
                  ))}
                </ul>
              )}
              <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
                <input
                  type="text"
                  aria-label="Warranty item description"
                  placeholder={expense.vendorName ? `${expense.vendorName} item...` : "Item description..."}
                  value={newWarrantyDesc}
                  onChange={(e) => setNewWarrantyDesc(e.target.value)}
                  maxLength={200}
                />
                <input
                  type="number"
                  aria-label="Warranty period in months"
                  min={1}
                  max={120}
                  style={{ width: "120px" }}
                  placeholder="Months (opt.)"
                  value={newWarrantyMonths}
                  onChange={(e) => setNewWarrantyMonths(e.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={addingWarranty || !newWarrantyDesc.trim()}
                  onClick={async () => {
                    setAddingWarranty(true);
                    setError("");
                    try {
                      await createWarrantyItem({
                        expenseId: expense.expenseId,
                        itemDescription: newWarrantyDesc.trim(),
                        warrantyMonths: newWarrantyMonths.trim(),
                      });
                      setNewWarrantyDesc("");
                      setNewWarrantyMonths("");
                      const wRes = await listWarrantyItems({ expenseId: expense.expenseId });
                      setWarrantyItems(wRes.items || []);
                      setSuccessMsg("Added item to Warranty Vault.");
                    } catch (err) {
                      setError(err.message || "Failed to add warranty item.");
                    } finally {
                      setAddingWarranty(false);
                    }
                  }}
                >
                  {addingWarranty ? "Adding..." : "Add to warranty vault"}
                </button>
              </div>
            </div>

            {(expense.editHistory || []).length > 0 && (
              <div style={{ marginTop: "1.5rem" }}>
                <h4>Edit History</h4>
                <ul className="history-list">
                  {expense.editHistory.map((entry, idx) => (
                    <li key={`${entry.field}-${entry.timestamp}-${idx}`}>
                      <strong>{entry.field}</strong>: <code>{String(entry.old ?? "null")}</code>{" "}
                      &rarr; <code>{String(entry.new ?? "null")}</code>{" "}
                      <span className="muted">({new Date(entry.timestamp).toLocaleString()})</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>
        </>
      )}
    </section>
  );
}
