import { useCallback, useEffect, useState } from "react";
import { getAnalyticsGst, verifyExpenseGstin } from "../api/client";

function currentIstYearMonth() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return {
    year: Number(map.year),
    monthNum: Number(map.month),
    ym: `${map.year}-${map.month}`,
  };
}

export default function GstReport({ onOpenReview, onSelectReceipt }) {
  const nowIst = currentIstYearMonth();
  const currentFy = nowIst.monthNum >= 4 ? nowIst.year : nowIst.year - 1;

  const [mode, setMode] = useState("fy");
  const [fyYear, setFyYear] = useState(String(currentFy));
  const [monthStr, setMonthStr] = useState(nowIst.ym);
  const [includeUnreviewed, setIncludeUnreviewed] = useState(false);
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadGst = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await getAnalyticsGst(
        mode === "month"
          ? { month: monthStr, includeUnreviewed }
          : { fy: fyYear, includeUnreviewed }
      );
      setReport(data);
    } catch (err) {
      setError(err.message || "Failed to load GST report.");
    } finally {
      setLoading(false);
    }
  }, [mode, fyYear, monthStr, includeUnreviewed]);

  useEffect(() => {
    loadGst();
  }, [loadGst]);

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>GST Summary</h2>
          <p className="muted">
            Extracted vendor tax totals and bills missing GSTIN (Indian FY April–March).
          </p>
        </div>

        <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
          <label htmlFor="gst-mode" className="sr-only">
            Period type
          </label>
          <select
            id="gst-mode"
            className="select-input"
            value={mode}
            onChange={(e) => setMode(e.target.value)}
          >
            <option value="fy">Financial Year (Apr–Mar)</option>
            <option value="month">Single Month</option>
          </select>

          {mode === "fy" ? (
            <>
              <label htmlFor="gst-fy" className="sr-only">
                Financial year start
              </label>
              <select
                id="gst-fy"
                className="select-input"
                value={fyYear}
                onChange={(e) => setFyYear(e.target.value)}
              >
                {[currentFy, currentFy - 1, currentFy - 2].map((yr) => (
                  <option key={yr} value={String(yr)}>
                    FY {yr}-{String(yr + 1).slice(-2)}
                  </option>
                ))}
              </select>
            </>
          ) : (
            <>
              <label htmlFor="gst-month" className="sr-only">
                Month
              </label>
              <input
                id="gst-month"
                type="month"
                className="select-input"
                value={monthStr}
                onChange={(e) => setMonthStr(e.target.value)}
              />
            </>
          )}

          <label className="checkbox-inline">
            <input
              type="checkbox"
              checked={includeUnreviewed}
              onChange={(e) => setIncludeUnreviewed(e.target.checked)}
            />
            <span>Include NEEDS_REVIEW</span>
          </label>

          <button type="button" className="btn btn-secondary" onClick={loadGst} disabled={loading}>
            {loading ? "Loading..." : "Refresh"}
          </button>
        </div>
      </div>

      <div className="alert alert-info" role="note">
        <strong>Notice:</strong>{" "}
        {report?.disclaimer || "Based on extracted tax amounts. Verify with your accountant."}
      </div>

      {report?.excludedNeedsReviewCount > 0 && (
        <div className="alert alert-warning" role="status">
          {report.reviewNotice}.
        </div>
      )}

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      {loading && !report ? (
        <p className="muted">Loading GST report...</p>
      ) : !report ? null : (
        <>
          <div className="kpi-grid" style={{ marginBottom: "1.25rem" }}>
            {(report.currencies || []).map((cur) => (
              <div key={cur.currency} className="kpi-card">
                <div className="kpi-label">
                  Extracted Tax ({cur.currency} · {report.periodLabel})
                </div>
                <div className="kpi-value">
                  {cur.currency} {cur.totalTax}
                </div>
                <div className="kpi-sub">
                  Across {cur.expenseCount} bill(s) · Spend {cur.currency} {cur.totalSpend}
                </div>
              </div>
            ))}
            <div className="kpi-card">
              <div className="kpi-label">Filing Readiness Warnings</div>
              <div className="kpi-value">
                {(report.filingReadiness?.missingGstinCount ?? report.missingGstinExpenses?.length ?? 0) +
                  (report.filingReadiness?.missingInvoiceNumberCount ?? 0)}
              </div>
              <div className="kpi-sub">
                Missing GSTIN: {report.filingReadiness?.missingGstinCount ?? report.missingGstinExpenses?.length ?? 0} · Missing Inv No: {report.filingReadiness?.missingInvoiceNumberCount ?? 0} · Credit bills: {report.filingReadiness?.creditBillsCount ?? 0}
                {(report.filingReadiness?.unpaidOver150DaysCount ?? 0) > 0
                  ? ` · 150+ days unpaid: ${report.filingReadiness.unpaidOver150DaysCount}`
                  : ""}
              </div>
            </div>
          </div>

          {(report.bySlab || []).length > 0 && (
            <>
              <h3>Tax by GST Slab</h3>
              <div className="table-wrap" style={{ marginBottom: "1.5rem" }}>
                <table className="receipts-table">
                  <thead>
                    <tr>
                      <th>Rate</th>
                      <th>Bills/Slabs</th>
                      <th>Taxable</th>
                      <th>CGST</th>
                      <th>SGST</th>
                      <th>IGST</th>
                      <th>Cess</th>
                      <th>Total Tax</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.bySlab.map((row, idx) => (
                      <tr key={`${row.currency}-${row.rate}-${idx}`}>
                        <td><strong>{row.rate}</strong></td>
                        <td>{row.expenseCount}</td>
                        <td>{row.currency} {row.taxableValue}</td>
                        <td>{row.currency} {row.cgst}</td>
                        <td>{row.currency} {row.sgst}</td>
                        <td>{row.currency} {row.igst}</td>
                        <td>{row.currency} {row.cess}</td>
                        <td><strong>{row.currency} {row.totalTax}</strong></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          <h3>Tax by Vendor</h3>
          {(report.byVendor || []).length === 0 ? (
            <p className="muted">No matching bills found in this period.</p>
          ) : (
            <div className="table-wrap" style={{ marginBottom: "1.5rem" }}>
              <table className="receipts-table">
                <thead>
                  <tr>
                    <th>Vendor</th>
                    <th>GSTIN</th>
                    <th>Bills</th>
                    <th>Total Spend</th>
                    <th>Extracted Tax</th>
                  </tr>
                </thead>
                <tbody>
                  {report.byVendor.map((row, idx) => (
                    <tr key={`${row.currency}-${row.vendorKey}-${row.gstin || idx}`}>
                      <td>{row.vendorName}</td>
                      <td>
                        {row.gstin ? (
                          <code>{row.gstin}</code>
                        ) : (
                          <span className="sev-badge sev-warning">Missing GSTIN</span>
                        )}
                      </td>
                      <td>{row.expenseCount}</td>
                      <td>
                        {row.currency} {row.totalSpend}
                      </td>
                      <td>
                        <strong>
                          {row.currency} {row.totalTax}
                        </strong>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <h3>Expenses Missing GSTIN</h3>
          {(report.missingGstinExpenses || []).length === 0 ? (
            <p className="muted">All included bills in this period have a GSTIN.</p>
          ) : (
            <div className="table-wrap">
              <table className="receipts-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Vendor</th>
                    <th>Total</th>
                    <th>Extracted Tax</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {report.missingGstinExpenses.map((exp) => (
                    <tr key={exp.expenseId}>
                      <td>{exp.invoiceDate || "—"}</td>
                      <td>{exp.vendorName}</td>
                      <td>
                        {exp.currency} {exp.total}
                      </td>
                      <td>
                        {exp.currency} {exp.tax}
                      </td>
                      <td>
                        <div className="button-row">
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => onOpenReview(exp.expenseId, [exp.expenseId])}
                          >
                            Add GSTIN
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => onSelectReceipt(exp.receiptId || exp.expenseId)}
                          >
                            Receipt
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div style={{ marginTop: "1.5rem" }}>
            <h3>Needs checking ({report.needsCheckingGstinExpenses?.length || 0})</h3>
            {(report.needsCheckingGstinExpenses || []).length === 0 ? (
              <p className="muted">No GSTIN checksum warnings in this period.</p>
            ) : (
              <div className="table-wrap">
                <table className="receipts-table">
                  <thead>
                    <tr>
                      <th>Date</th>
                      <th>Vendor</th>
                      <th>GSTIN</th>
                      <th>Warning</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.needsCheckingGstinExpenses.map((exp) => (
                      <tr key={exp.expenseId}>
                        <td>{exp.invoiceDate || "—"}</td>
                        <td>{exp.vendorName}</td>
                        <td><code>{exp.gstin}</code></td>
                        <td>{exp.warning}</td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={async () => {
                              await verifyExpenseGstin(exp.expenseId);
                              await loadGst();
                            }}
                          >
                            Mark as verified
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
