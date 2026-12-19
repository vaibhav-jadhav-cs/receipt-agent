import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  getMonthlyReport,
  getMonthlyReports,
  sendMonthlyReportNow,
} from "../api/client";

function previousMonthStr() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  const y = Number(map.year);
  const m = Number(map.month);
  if (m === 1) return `${y - 1}-12`;
  return `${y}-${String(m - 1).padStart(2, "0")}`;
}

export default function Reports({ onOpenExport }) {
  const [selectedMonth, setSelectedMonth] = useState(() => previousMonthStr());
  const [availableMonths, setAvailableMonths] = useState([]);
  const [emailConfigured, setEmailConfigured] = useState(false);
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [viewCatAsTable, setViewCatAsTable] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  const loadMonthData = useCallback(async (monthStr) => {
    setLoading(true);
    setError("");
    setInfo("");
    try {
      const listRes = await getMonthlyReports();
      setAvailableMonths(listRes.months || []);
      setEmailConfigured(Boolean(listRes.emailConfigured));
      try {
        const repRes = await getMonthlyReport(monthStr);
        setReport(repRes.report || null);
      } catch (innerErr) {
        if (String(innerErr.message || "").toLowerCase().includes("no monthly summary")) {
          setReport(null);
        } else {
          setReport(null);
        }
      }
    } catch (err) {
      setError(err.message || "Failed to load monthly reports.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadMonthData(selectedMonth);
  }, [loadMonthData, selectedMonth]);

  async function handleSendNow() {
    setSending(true);
    setError("");
    setInfo("");
    try {
      const res = await sendMonthlyReportNow(selectedMonth);
      if (res.report) {
        setReport(res.report);
      }
      setEmailConfigured(Boolean(res.emailConfigured));
      const status = res.emailStatus;
      if (status === "SENT") {
        setInfo(`Monthly summary email sent for ${selectedMonth} to your verified email.`);
      } else if (status === "EMAIL_DISABLED") {
        setInfo(
          res.message ||
            "Report generated, but SES SenderEmail is not configured on this deployment."
        );
      } else if (status === "SES_REJECTED") {
        setError(
          "SES rejected the email (sandbox mode: verify your email address in Amazon SES console or enable production access)."
        );
      } else if (status === "SES_THROTTLED") {
        setError("Amazon SES throttled the request. Please try again shortly.");
      } else {
        setInfo(`Report updated (email status: ${status || "UNKNOWN"}).`);
      }
      const listRes = await getMonthlyReports().catch(() => null);
      if (listRes?.months) setAvailableMonths(listRes.months);
    } catch (err) {
      setError(err.message || "Failed to generate or email monthly summary.");
    } finally {
      setSending(false);
    }
  }

  const primaryCategoriesChart = useMemo(() => {
    return (report?.topCategories || []).map((row) => ({
      name: row.category || "Uncategorised",
      total: Number(row.total || 0),
      currency: row.currency || "INR",
      count: row.count || 0,
    }));
  }, [report]);

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Monthly Reports</h2>
          <p className="muted" style={{ marginTop: "0.25rem" }}>
            Deterministic monthly summaries computed from validated &amp; confirmed expenses.
          </p>
        </div>
        <div className="button-row">
          <label htmlFor="report-month-picker" className="sr-only">
            Select month
          </label>
          <input
            id="report-month-picker"
            type="month"
            value={selectedMonth}
            onChange={(e) => setSelectedMonth(e.target.value)}
          />
          <button
            type="button"
            className="btn btn-primary"
            disabled={sending || !selectedMonth}
            onClick={handleSendNow}
          >
            {sending
              ? "Working..."
              : emailConfigured
                ? "Send me this email now"
                : "Generate report"}
          </button>
          {typeof onOpenExport === "function" && (
            <button type="button" className="btn btn-secondary" onClick={onOpenExport}>
              Open Exports &rarr;
            </button>
          )}
        </div>
      </div>

      {availableMonths.length > 0 && (
        <div className="button-row" style={{ marginBottom: "1rem", flexWrap: "wrap" }}>
          <span className="muted" style={{ fontSize: "0.85rem" }}>
            Saved months:
          </span>
          {availableMonths.map((m) => (
            <button
              key={m.month}
              type="button"
              className={`btn btn-sm ${
                selectedMonth === m.month ? "btn-primary" : "btn-secondary"
              }`}
              onClick={() => setSelectedMonth(m.month)}
            >
              {m.month}
            </button>
          ))}
        </div>
      )}

      {error && <div className="alert alert-error">{error}</div>}
      {info && <div className="alert alert-success">{info}</div>}

      {loading ? (
        <p className="muted">Loading report for {selectedMonth}...</p>
      ) : !report ? (
        <div className="alert alert-info">
          No saved monthly report yet for <strong>{selectedMonth}</strong>. Click{" "}
          <strong>{emailConfigured ? "Send me this email now" : "Generate report"}</strong> to build
          it now (automated runs fire on the 1st of every month at 09:00 IST).
        </div>
      ) : (
        <>
          <div className="insight-card" style={{ marginBottom: "1rem", background: "#eff6ff" }}>
            <div className="section-header" style={{ marginBottom: "0.35rem" }}>
              <strong>Executive Summary ({report.month})</strong>
              <span className="badge badge-blue">
                {report.narrativeSource === "AI" ? "AI summary (verified numbers)" : "Template summary"}
              </span>
            </div>
            <p style={{ margin: 0 }}>{report.narrative}</p>
          </div>

          {(report.currencies || []).map((c) => (
            <div key={c.currency} className="kpi-grid" style={{ marginBottom: "1rem" }}>
              <div className="kpi-card">
                <div className="kpi-label">Net Spend ({c.currency})</div>
                <div className="kpi-value">{c.netSpendFormatted || `${c.currency} ${c.netSpend}`}</div>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  Gross {c.grossSpendFormatted} &middot; Credits {c.creditNotesTotalFormatted}
                </div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">GST / Extracted Tax</div>
                <div className="kpi-value">{c.totalTaxFormatted || `${c.currency} ${c.totalTax}`}</div>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {report.missingTaxBreakupCount || 0} missing GST breakup
                </div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Verified Bills</div>
                <div className="kpi-value">{c.expenseCount}</div>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {c.changePercent !== null && c.changePercent !== undefined
                    ? `${c.changePercent}% vs prior month`
                    : "No prior month data"}
                </div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Needs Attention</div>
                <div className="kpi-value">{report.reviewBacklogCount || 0} review</div>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {report.uncategorisedCount || 0} uncategorised &middot;{" "}
                  {report.refundsSummary?.pendingCount || 0} pending refunds
                </div>
              </div>
            </div>
          ))}

          {primaryCategoriesChart.length > 0 && (
            <div className="card" style={{ background: "#f9fafb", marginBottom: "1rem" }}>
              <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                <h3 style={{ margin: 0, fontSize: "1rem" }}>Top Categories</h3>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  aria-pressed={viewCatAsTable}
                  onClick={() => setViewCatAsTable((v) => !v)}
                >
                  {viewCatAsTable ? "View as chart" : "View as table"}
                </button>
              </div>
              {viewCatAsTable ? (
                <div className="table-wrap">
                  <table className="receipts-table">
                    <thead>
                      <tr>
                        <th>Category</th>
                        <th>Currency</th>
                        <th>Bills</th>
                        <th>Total</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(report.topCategories || []).map((row, idx) => (
                        <tr key={`${row.category}-${idx}`}>
                          <td>{row.category}</td>
                          <td>{row.currency}</td>
                          <td>{row.count}</td>
                          <td>{row.total}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div style={{ width: "100%", height: 220 }}>
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={primaryCategoriesChart}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="name" />
                      <YAxis />
                      <Tooltip />
                      <Bar dataKey="total" fill="#2563eb" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
            </div>
          )}

          {(report.topVendors || []).length > 0 && (
            <div className="card" style={{ background: "#f9fafb", marginBottom: "1rem" }}>
              <h3 style={{ marginTop: 0, fontSize: "1rem" }}>Top Vendors</h3>
              <div className="table-wrap">
                <table className="receipts-table">
                  <thead>
                    <tr>
                      <th>Vendor</th>
                      <th>Currency</th>
                      <th>Bills</th>
                      <th>Net Total</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.topVendors.map((v, idx) => (
                      <tr key={`${v.vendorName}-${idx}`}>
                        <td>{v.vendorName}</td>
                        <td>{v.currency}</td>
                        <td>{v.count}</td>
                        <td>{v.total}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <div className="kpi-grid">
            <div className="insight-card">
              <h4 style={{ marginTop: 0 }}>Budgets Near / Exceeded</h4>
              {(report.budgetsNearOrExceeded || []).length === 0 ? (
                <p className="muted" style={{ margin: 0 }}>No budgets near or over limit.</p>
              ) : (
                <ul className="issue-list">
                  {report.budgetsNearOrExceeded.map((b) => (
                    <li key={b.budgetKey}>
                      <strong>{b.label}</strong>: {b.percent}% ({b.status})
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="insight-card">
              <h4 style={{ marginTop: 0 }}>Warranties Expiring (Next 30d)</h4>
              {(report.warrantiesExpiringNext30Days || []).length === 0 ? (
                <p className="muted" style={{ margin: 0 }}>None expiring in the next 30 days.</p>
              ) : (
                <ul className="issue-list">
                  {report.warrantiesExpiringNext30Days.map((w) => (
                    <li key={w.warrantyId}>
                      <strong>{w.itemDescription}</strong> &middot; expires {w.expiresOn}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="insight-card">
              <h4 style={{ marginTop: 0 }}>Top Price Changes</h4>
              {(report.topPriceChanges || []).length === 0 ? (
                <p className="muted" style={{ margin: 0 }}>No major unit price increases recorded.</p>
              ) : (
                <ul className="issue-list">
                  {report.topPriceChanges.map((p) => (
                    <li key={p.itemKey}>
                      <strong>{p.displayName}</strong>: {p.currency} {p.latestUnitPrice} (+{p.changePercent}%,{" "}
                      {p.baseUnitLabel})
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
