import { useCallback, useEffect, useState } from "react";
import { getReceiptDetail } from "../api/client";

const FINAL_STATUSES = new Set(["EXTRACTED", "PROCESSED", "FAILED"]);
const POLL_INTERVAL_MS = 3000;

function ConfidenceBadge({ score }) {
  if (typeof score !== "number") {
    return <span className="conf-badge conf-none">N/A</span>;
  }
  const normalized = score > 0 && score <= 1 ? score * 100 : score;
  const rounded = Math.round(normalized);
  const tier = rounded >= 90 ? "high" : rounded >= 70 ? "medium" : "low";
  return <span className={`conf-badge conf-${tier}`}>{rounded}%</span>;
}

function formatMoney(value, currency) {
  if (value === null || value === undefined || value === "") return "—";
  return currency ? `${currency} ${value}` : String(value);
}

export default function ReceiptDetail({ receiptId, onBack }) {
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const fetchDetail = useCallback(
    async ({ silent = false } = {}) => {
      if (!silent) {
        setLoading(true);
      }
      setError("");
      try {
        const data = await getReceiptDetail(receiptId);
        setDetail(data);
      } catch (err) {
        setError(err.message || "Failed to load receipt details.");
      } finally {
        if (!silent) {
          setLoading(false);
        }
      }
    },
    [receiptId]
  );

  useEffect(() => {
    fetchDetail();
  }, [fetchDetail]);

  const status = detail?.receipt?.status;
  const shouldPoll = Boolean(status && !FINAL_STATUSES.has(status));

  useEffect(() => {
    if (!shouldPoll) {
      return undefined;
    }
    const timer = setInterval(() => {
      fetchDetail({ silent: true });
    }, POLL_INTERVAL_MS);

    return () => clearInterval(timer);
  }, [shouldPoll, fetchDetail]);

  const receipt = detail?.receipt;
  const expense = detail?.expense;
  const originalUrl = detail?.originalUrl;
  const fieldConf = expense?.fieldConfidence || {};

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            &larr; Back to Receipts
          </button>
          <h2 style={{ marginTop: "0.75rem" }}>Receipt Detail</h2>
          <p className="muted">
            <code>{receiptId}</code>
          </p>
        </div>
        <div className="button-row" style={{ alignItems: "center" }}>
          {status && (
            <span className={`badge badge-${status.toLowerCase()}`}>{status}</span>
          )}
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => fetchDetail()}
            disabled={loading}
          >
            Refresh
          </button>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      {loading && !detail ? (
        <p className="muted">Loading receipt...</p>
      ) : (
        <div className="detail-grid">
          <div className="preview-pane">
            <h3>Original File</h3>
            {!originalUrl ? (
              <p className="muted">Original file preview unavailable.</p>
            ) : receipt?.contentType === "application/pdf" ? (
              <div>
                <iframe
                  title="Receipt PDF"
                  src={originalUrl}
                  className="pdf-preview"
                />
                <p style={{ marginTop: "0.5rem" }}>
                  <a href={originalUrl} target="_blank" rel="noreferrer">
                    Open PDF in new tab
                  </a>
                </p>
              </div>
            ) : (
              <img
                src={originalUrl}
                alt={receipt?.fileName || "Uploaded receipt"}
                className="image-preview"
              />
            )}
          </div>

          <div className="extracted-pane">
            <h3>Extracted Data</h3>

            {status === "FAILED" && (
              <div className="alert alert-error">
                <div>
                  <strong>Extraction Failed ({receipt?.errorCode || "ERROR"}):</strong>{" "}
                  {receipt?.errorMessage || "Unknown extraction error."}
                </div>
              </div>
            )}

            {shouldPoll && (
              <div className="alert alert-info">
                Extraction is currently <strong>{status}</strong>. Auto-refreshing every 3s...
              </div>
            )}

            {!expense && status !== "FAILED" && !shouldPoll && (
              <p className="muted">No extracted expense data available yet.</p>
            )}

            {expense && (
              <>
                <div className="field-list">
                  <div className="field-row">
                    <span className="field-label">Overall Confidence</span>
                    <span className="field-value">
                      <ConfidenceBadge score={expense.overallConfidence} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Vendor Name</span>
                    <span className="field-value">
                      <span>{expense.vendorName || "—"}</span>
                      <ConfidenceBadge score={fieldConf.vendorName} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Vendor Address</span>
                    <span className="field-value">
                      <span>{expense.vendorAddress || "—"}</span>
                      <ConfidenceBadge score={fieldConf.vendorAddress} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Invoice Number</span>
                    <span className="field-value">
                      <span>{expense.invoiceNumber || "—"}</span>
                      <ConfidenceBadge score={fieldConf.invoiceNumber} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Invoice Date</span>
                    <span className="field-value">
                      <span>{expense.invoiceDate || "—"}</span>
                      <ConfidenceBadge score={fieldConf.invoiceDate} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">GSTIN</span>
                    <span className="field-value">
                      <code>{expense.gstin || "—"}</code>
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Subtotal</span>
                    <span className="field-value">
                      <span>{formatMoney(expense.subtotal, expense.currency)}</span>
                      <ConfidenceBadge score={fieldConf.subtotal} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Tax</span>
                    <span className="field-value">
                      <span>{formatMoney(expense.tax, expense.currency)}</span>
                      <ConfidenceBadge score={fieldConf.tax} />
                    </span>
                  </div>
                  <div className="field-row">
                    <span className="field-label">Total</span>
                    <span className="field-value">
                      <strong>{formatMoney(expense.total, expense.currency)}</strong>
                      <ConfidenceBadge score={fieldConf.total} />
                    </span>
                  </div>
                </div>

                <div className="gst-breakup-panel" style={{ marginTop: "1rem" }}>
                  <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                    <h4 style={{ margin: 0 }}>GST breakup</h4>
                    <span className="source-tag">
                      {expense.taxBreakupSource || "NONE"}
                    </span>
                  </div>
                  <div className="field-list">
                    <div className="field-row">
                      <span className="field-label">
                        Taxable Value{" "}
                        {expense.taxableValueDerived && (
                          <span className="source-tag">derived</span>
                        )}
                      </span>
                      <span className="field-value">
                        <span>
                          {expense.taxableValue !== null &&
                          expense.taxableValue !== undefined &&
                          expense.taxableValue !== ""
                            ? formatMoney(expense.taxableValue, expense.currency)
                            : ""}
                        </span>
                        <ConfidenceBadge score={fieldConf.taxableValue} />
                      </span>
                    </div>
                    {[
                      { key: "cgst", label: "CGST" },
                      { key: "sgst", label: "SGST / UTGST" },
                      { key: "igst", label: "IGST" },
                      { key: "cess", label: "Cess" },
                    ].map(({ key, label }) => {
                      const val = expense[key];
                      const rate = expense.rates?.[key];
                      return (
                        <div className="field-row" key={key}>
                          <span className="field-label">
                            {label}{" "}
                            {rate !== null && rate !== undefined && rate !== "" && (
                              <span className="source-tag">@ {rate}%</span>
                            )}
                          </span>
                          <span className="field-value">
                            <span>
                              {val !== null && val !== undefined && val !== ""
                                ? formatMoney(val, expense.currency)
                                : ""}
                            </span>
                            <ConfidenceBadge score={fieldConf[key]} />
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>

                <h4 style={{ marginTop: "1.25rem", marginBottom: "0.5rem" }}>Line Items</h4>
                {!expense.lineItems || expense.lineItems.length === 0 ? (
                  <p className="muted">No line items detected.</p>
                ) : (
                  <div className="table-wrap">
                    <table className="receipts-table">
                      <thead>
                        <tr>
                          <th>Description</th>
                          <th>Qty</th>
                          <th>Unit Price</th>
                          <th>Price</th>
                        </tr>
                      </thead>
                      <tbody>
                        {expense.lineItems.map((item, idx) => (
                          <tr key={`${item.description || "item"}-${idx}`}>
                            <td>{item.description || "—"}</td>
                            <td>{item.quantity ?? "—"}</td>
                            <td>{item.unitPrice ?? "—"}</td>
                            <td>{item.price ?? "—"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
