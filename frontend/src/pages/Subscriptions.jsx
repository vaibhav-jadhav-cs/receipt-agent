import { useCallback, useEffect, useState } from "react";
import {
  createSubscription,
  deleteSubscription,
  getSubscriptions,
  getSubscriptionsSummary,
  patchSubscription,
  refreshSubscriptions,
} from "../api/client";

const CADENCES = ["MONTHLY", "YEARLY", "QUARTERLY", "WEEKLY"];
const CURRENCIES = ["INR", "USD", "EUR", "GBP", "AED", "SGD"];

function istTodayStr() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

export default function Subscriptions({ onOpenExpense }) {
  const [subscriptions, setSubscriptions] = useState([]);
  const [summary, setSummary] = useState(null);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [busyId, setBusyId] = useState("");
  const [cancelTarget, setCancelTarget] = useState(null);
  const [cancelDate, setCancelDate] = useState(istTodayStr);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  // Manual add form state
  const [vendorName, setVendorName] = useState("");
  const [typicalAmount, setTypicalAmount] = useState("");
  const [currency, setCurrency] = useState("INR");
  const [cadence, setCadence] = useState("MONTHLY");
  const [nextDate, setNextDate] = useState(istTodayStr);
  const [creating, setCreating] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [listRes, sumRes] = await Promise.all([
        getSubscriptions({ status: statusFilter }),
        getSubscriptionsSummary(),
      ]);
      setSubscriptions(listRes?.subscriptions || []);
      setSummary(sumRes || null);
    } catch (err) {
      setError(err.message || "Failed to load subscriptions.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  async function handleRefreshDetection() {
    setRefreshing(true);
    setError("");
    setInfo("");
    try {
      const res = await refreshSubscriptions();
      setInfo(
        `Scanned expenses and updated ${res?.subscriptions?.length || 0} subscription(s) (${res?.insightsUpserted || 0} alert(s)).`
      );
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to refresh subscription detection.");
    } finally {
      setRefreshing(false);
    }
  }

  async function handleCreateManual(e) {
    e.preventDefault();
    if (!vendorName.trim() || !typicalAmount.trim()) return;
    setCreating(true);
    setError("");
    setInfo("");
    try {
      await createSubscription({
        displayName: vendorName.trim(),
        typicalAmount: typicalAmount.trim(),
        currency,
        cadence,
        nextExpectedDate: nextDate,
      });
      setVendorName("");
      setTypicalAmount("");
      setInfo("Added recurring subscription.");
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to create subscription.");
    } finally {
      setCreating(false);
    }
  }

  async function handleStatusChange(sub, nextStatus, explicitCancelDate = null) {
    setBusyId(sub.subscriptionId);
    setError("");
    setInfo("");
    try {
      const payload = {
        status: nextStatus,
        version: sub.version || 1,
      };
      if (nextStatus === "CANCELLED") {
        payload.cancelledOn = explicitCancelDate || istTodayStr();
      }
      await patchSubscription(sub.subscriptionId, payload);
      setCancelTarget(null);
      setInfo(`Updated ${sub.displayName} to ${nextStatus}.`);
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to update subscription.");
    } finally {
      setBusyId("");
    }
  }

  async function handleDelete(sub) {
    setBusyId(sub.subscriptionId);
    setError("");
    setInfo("");
    try {
      await deleteSubscription(sub.subscriptionId);
      setInfo(`Removed ${sub.displayName}.`);
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to delete subscription.");
    } finally {
      setBusyId("");
    }
  }

  const currencies = summary?.currencies || [];
  const upcoming = summary?.upcomingRenewals || [];

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Subscriptions &amp; Recurring Spend</h2>
          <p className="muted">
            Tracks recurring vendor charges, price hikes, upcoming renewals, and post-cancellation charges.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-primary"
          onClick={handleRefreshDetection}
          disabled={refreshing}
        >
          {refreshing ? "Detecting..." : "Detect & Refresh"}
        </button>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}
      {info && (
        <div className="alert alert-success" role="status">
          {info}
        </div>
      )}

      {summary && (
        <div className="kpi-grid" style={{ marginBottom: "1.25rem" }}>
          <div className="kpi-card">
            <div className="kpi-label">Active Subscriptions</div>
            <div className="kpi-value">{summary.activeCount ?? 0}</div>
            <div className="kpi-sub">
              Cancelled: {summary.cancelledCount ?? 0} · Ignored: {summary.ignoredCount ?? 0}
            </div>
          </div>

          {currencies.map((c) => (
            <div key={c.currency} className="kpi-card">
              <div className="kpi-label">Committed Recurring ({c.currency})</div>
              <div className="kpi-value">
                {c.currency} {c.monthlyCommittedTotal}/mo
              </div>
              <div className="kpi-sub">
                Yearly total: {c.currency} {c.yearlyTotal}/yr ({c.activeCount} active)
              </div>
            </div>
          ))}

          <div className="kpi-card">
            <div className="kpi-label">Upcoming Renewals (30d)</div>
            <div className="kpi-value">{summary.upcomingCount ?? 0}</div>
            <div className="kpi-sub">
              {summary.upcoming7DaysCount ?? 0} renewing within 7 days
            </div>
          </div>
        </div>
      )}

      {upcoming.length > 0 && (
        <div className="card" style={{ background: "#eff6ff", marginBottom: "1.25rem" }}>
          <h3 style={{ marginTop: 0, fontSize: "1rem" }}>Upcoming Renewals (Next 30 Days)</h3>
          <ul className="issue-list">
            {upcoming.map((item) => (
              <li key={item.subscriptionId}>
                <strong>{item.displayName}</strong> — {item.currency} {item.typicalAmount} ({item.cadence}) on{" "}
                <strong>{item.nextExpectedDate}</strong>{" "}
                <span className={`badge ${item.within7Days ? "status-needs_review" : "status-validated"}`}>
                  {item.daysUntil === 0
                    ? "Due today"
                    : item.within7Days
                      ? `Renews in ${item.daysUntil}d (<= 7d)`
                      : `In ${item.daysUntil}d`}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="card" style={{ background: "#f9fafb", marginBottom: "1.25rem" }}>
        <h3 style={{ marginTop: 0, fontSize: "1rem" }}>Add Manual Subscription</h3>
        <form onSubmit={handleCreateManual} className="form-stack">
          <div className="form-three-col">
            <div className="field">
              <label htmlFor="sub-vendor">Vendor / Service</label>
              <input
                id="sub-vendor"
                value={vendorName}
                placeholder="e.g. Namecheap Domain"
                onChange={(e) => setVendorName(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="sub-amount">Typical Amount</label>
              <input
                id="sub-amount"
                value={typicalAmount}
                placeholder="1200.00"
                onChange={(e) => setTypicalAmount(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="sub-currency">Currency</label>
              <select
                id="sub-currency"
                className="select-input"
                value={currency}
                onChange={(e) => setCurrency(e.target.value)}
              >
                {CURRENCIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="form-two-col">
            <div className="field">
              <label htmlFor="sub-cadence">Cadence</label>
              <select
                id="sub-cadence"
                className="select-input"
                value={cadence}
                onChange={(e) => setCadence(e.target.value)}
              >
                {CADENCES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="sub-next-date">Next Expected Date</label>
              <input
                id="sub-next-date"
                type="date"
                value={nextDate}
                onChange={(e) => setNextDate(e.target.value)}
                required
              />
            </div>
          </div>

          <div>
            <button type="submit" className="btn btn-secondary" disabled={creating}>
              {creating ? "Adding..." : "Add Subscription"}
            </button>
          </div>
        </form>
      </div>

      {cancelTarget && (
        <div className="card" style={{ borderColor: "#d97706", background: "#fffbeb", marginBottom: "1rem" }}>
          <h3 style={{ marginTop: 0, fontSize: "1rem" }}>
            Mark &quot;{cancelTarget.displayName}&quot; Cancelled
          </h3>
          <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
            <label htmlFor="sub-cancel-date">Cancelled On:</label>
            <input
              id="sub-cancel-date"
              type="date"
              value={cancelDate}
              onChange={(e) => setCancelDate(e.target.value)}
            />
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={busyId === cancelTarget.subscriptionId}
              onClick={() => handleStatusChange(cancelTarget, "CANCELLED", cancelDate)}
            >
              Confirm Cancel
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setCancelTarget(null)}
            >
              Close
            </button>
          </div>
        </div>
      )}

      <div className="button-row" style={{ marginBottom: "0.75rem", alignItems: "center" }}>
        <label htmlFor="sub-status-filter" className="muted" style={{ margin: 0 }}>
          Filter status:
        </label>
        <select
          id="sub-status-filter"
          className="select-input"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="ALL">ALL</option>
          <option value="ACTIVE">ACTIVE</option>
          <option value="CANCELLED">CANCELLED</option>
          <option value="IGNORED">IGNORED</option>
        </select>
      </div>

      {loading ? (
        <p className="muted">Loading subscriptions...</p>
      ) : subscriptions.length === 0 ? (
        <div className="alert alert-info">
          No subscriptions tracked yet. Click <strong>Detect &amp; Refresh</strong> or add one manually above.
        </div>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>Vendor / Source</th>
                <th>Cadence</th>
                <th>Typical Amount</th>
                <th>Yearly Cost</th>
                <th>Next Expected</th>
                <th>Status</th>
                <th>Charge History</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {subscriptions.map((sub) => {
                const busy = busyId === sub.subscriptionId;
                const st = sub.status || "ACTIVE";
                const pct = sub.priceChangePct !== null && sub.priceChangePct !== undefined
                  ? Number(sub.priceChangePct)
                  : null;
                return (
                  <tr key={sub.subscriptionId}>
                    <td>
                      <strong>{sub.displayName}</strong>
                      <div className="muted" style={{ fontSize: "0.75rem", margin: 0 }}>
                        {sub.source === "USER" ? "Manual" : "Auto-detected"} · {sub.occurrences || 0} charge(s)
                      </div>
                    </td>
                    <td>{sub.cadence}</td>
                    <td>
                      {sub.currency} {sub.typicalAmount}
                      {pct !== null && Math.abs(pct) >= 5 && (
                        <div>
                          <span className="badge status-needs_review">
                            Price {pct > 0 ? `+${pct}%` : `${pct}%`}
                          </span>
                        </div>
                      )}
                    </td>
                    <td>
                      {sub.currency} {sub.yearlyCost}
                    </td>
                    <td>
                      {sub.nextExpectedDate || "-"}
                      {sub.lastChargeDate && (
                        <div className="muted" style={{ fontSize: "0.75rem", margin: 0 }}>
                          Last: {sub.lastChargeDate}
                        </div>
                      )}
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          st === "ACTIVE"
                            ? "status-confirmed"
                            : st === "CANCELLED"
                              ? "status-needs_review"
                              : "status-validated"
                        }`}
                      >
                        {st}
                      </span>
                      {st === "CANCELLED" && sub.cancelledOn && (
                        <div className="muted" style={{ fontSize: "0.75rem", margin: 0 }}>
                          Since {sub.cancelledOn}
                        </div>
                      )}
                    </td>
                    <td>
                      {(sub.lastExpenseIds || []).length === 0 ? (
                        <span className="muted">None linked</span>
                      ) : (
                        <div className="button-row" style={{ flexWrap: "wrap", gap: "0.25rem" }}>
                          {sub.lastExpenseIds.map((eid, i) => (
                            <button
                              key={eid}
                              type="button"
                              className="alt-chip"
                              onClick={() => typeof onOpenExpense === "function" && onOpenExpense(eid)}
                            >
                              #{i + 1}
                            </button>
                          ))}
                        </div>
                      )}
                    </td>
                    <td>
                      <div className="button-row" style={{ flexWrap: "wrap" }}>
                        {st !== "CANCELLED" && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            disabled={busy}
                            onClick={() => {
                              setCancelTarget(sub);
                              setCancelDate(istTodayStr());
                            }}
                          >
                            Cancel
                          </button>
                        )}
                        {st !== "IGNORED" && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            disabled={busy}
                            onClick={() => handleStatusChange(sub, "IGNORED")}
                          >
                            Ignore
                          </button>
                        )}
                        {st !== "ACTIVE" && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={busy}
                            onClick={() => handleStatusChange(sub, "ACTIVE")}
                          >
                            Reactivate
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={busy}
                          onClick={() => handleDelete(sub)}
                        >
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
