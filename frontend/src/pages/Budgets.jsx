import { useCallback, useEffect, useState } from "react";
import {
  deleteBudget,
  getBudgetStatus,
  getCategories,
  upsertBudget,
} from "../api/client";

function currentIstYearMonth() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return `${map.year}-${map.month}`;
}

export default function Budgets({ onOpenReviewQueue }) {
  const [month, setMonth] = useState(() => currentIstYearMonth());
  const [categories, setCategories] = useState([]);
  const [statusData, setStatusData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [busyKey, setBusyKey] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  // Add / upsert form
  const [newKey, setNewKey] = useState("__TOTAL__");
  const [newLimit, setNewLimit] = useState("");
  const [newCurrency, setNewCurrency] = useState("INR");
  const [newAlertPct, setNewAlertPct] = useState("80");

  // Inline edit limit map: budgetKey -> draft limit string
  const [draftLimits, setDraftLimits] = useState({});
  const [draftAlerts, setDraftAlerts] = useState({});

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [statusRes, catRes] = await Promise.all([
        getBudgetStatus({ month }),
        getCategories(),
      ]);
      setStatusData(statusRes);
      setCategories(catRes.categories || []);
      const lims = {};
      const alerts = {};
      for (const b of statusRes.budgets || []) {
        lims[b.budgetKey] = String(b.limit || "");
        alerts[b.budgetKey] = String(b.alertAtPercent ?? 80);
      }
      setDraftLimits(lims);
      setDraftAlerts(alerts);
    } catch (err) {
      setError(err.message || "Failed to load budgets.");
    } finally {
      setLoading(false);
    }
  }, [month]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  async function handleAddBudget(event) {
    event.preventDefault();
    setError("");
    setInfo("");

    const trimmedLimit = newLimit.trim();
    if (!/^\d+(?:\.\d{1,2})?$/.test(trimmedLimit) || Number(trimmedLimit) <= 0) {
      setError("Monthly limit must be a positive amount with up to 2 decimal places.");
      return;
    }
    const alertNum = Number(newAlertPct);
    if (!Number.isInteger(alertNum) || alertNum < 50 || alertNum > 99) {
      setError("Alert percentage must be a whole number between 50 and 99.");
      return;
    }

    setSaving(true);
    try {
      await upsertBudget(newKey, {
        monthlyLimit: trimmedLimit,
        currency: (newCurrency.trim() || "INR").toUpperCase(),
        alertAtPercent: alertNum,
      });
      setNewLimit("");
      setInfo(
        `Saved budget for ${newKey === "__TOTAL__" ? "All Categories (Total)" : newKey}.`
      );
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to save budget.");
    } finally {
      setSaving(false);
    }
  }

  async function handleUpdateRow(bkey, currency) {
    setError("");
    setInfo("");
    const lim = String(draftLimits[bkey] || "").trim();
    const alertNum = Number(draftAlerts[bkey] || 80);
    if (!/^\d+(?:\.\d{1,2})?$/.test(lim) || Number(lim) <= 0) {
      setError("Monthly limit must be greater than 0 (max 2 decimal places).");
      return;
    }
    if (!Number.isInteger(alertNum) || alertNum < 50 || alertNum > 99) {
      setError("Alert percentage must be a whole number between 50 and 99.");
      return;
    }

    setBusyKey(bkey);
    try {
      await upsertBudget(bkey, {
        monthlyLimit: lim,
        currency,
        alertAtPercent: alertNum,
      });
      setInfo(`Updated budget for ${bkey === "__TOTAL__" ? "All Categories" : bkey}.`);
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to update budget.");
    } finally {
      setBusyKey("");
    }
  }

  async function handleDelete(bkey) {
    setError("");
    setInfo("");
    setBusyKey(bkey);
    try {
      await deleteBudget(bkey);
      setInfo(`Deleted budget for ${bkey === "__TOTAL__" ? "All Categories" : bkey}.`);
      await loadData();
    } catch (err) {
      setError(err.message || "Failed to delete budget.");
    } finally {
      setBusyKey("");
    }
  }

  const budgets = statusData?.budgets || [];

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Monthly Budgets</h2>
          <p className="muted">
            {statusData?.spentDefinition ||
              "Spent includes VALIDATED and CONFIRMED expenses only; NEEDS_REVIEW items are excluded."}
          </p>
        </div>

        <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
          <label htmlFor="budget-month" className="muted" style={{ margin: 0 }}>
            Month (IST):
          </label>
          <input
            id="budget-month"
            type="month"
            className="select-input"
            value={month}
            onChange={(e) => setMonth(e.target.value)}
          />
          <button
            type="button"
            className="btn btn-secondary"
            onClick={loadData}
            disabled={loading}
          >
            {loading ? "Loading..." : "Refresh"}
          </button>
        </div>
      </div>

      {statusData?.excludedNeedsReviewCount > 0 && (
        <div className="alert alert-warning banner-row" role="status">
          <span>
            <strong>Unreviewed expenses excluded:</strong> {statusData.unreviewedNotice}.
          </span>
          {typeof onOpenReviewQueue === "function" && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onOpenReviewQueue}
            >
              Open Review Queue
            </button>
          )}
        </div>
      )}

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

      <form
        onSubmit={handleAddBudget}
        className="card"
        style={{ background: "#f9fafb", marginBottom: "1.25rem" }}
      >
        <h3 style={{ marginTop: 0, fontSize: "1rem" }}>Set Monthly Budget (max 30)</h3>
        <div className="form-three-col">
          <div className="field">
            <label htmlFor="new-budget-key">Category / Scope</label>
            <select
              id="new-budget-key"
              className="select-input"
              value={newKey}
              onChange={(e) => setNewKey(e.target.value)}
            >
              <option value="__TOTAL__">All Categories (Overall Total)</option>
              {categories.map((cat) => (
                <option key={cat.categoryName} value={cat.categoryName}>
                  {cat.categoryName}
                </option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="new-budget-limit">Monthly Limit</label>
            <input
              id="new-budget-limit"
              type="text"
              inputMode="decimal"
              placeholder="e.g. 5000.00"
              value={newLimit}
              onChange={(e) => setNewLimit(e.target.value)}
              required
            />
          </div>

          <div className="form-two-col">
            <div className="field">
              <label htmlFor="new-budget-currency">Currency</label>
              <input
                id="new-budget-currency"
                type="text"
                maxLength={3}
                value={newCurrency}
                onChange={(e) => setNewCurrency(e.target.value.toUpperCase())}
              />
            </div>

            <div className="field">
              <label htmlFor="new-budget-alert">Alert at % (50–99)</label>
              <input
                id="new-budget-alert"
                type="number"
                min={50}
                max={99}
                value={newAlertPct}
                onChange={(e) => setNewAlertPct(e.target.value)}
              />
            </div>
          </div>
        </div>

        <div style={{ marginTop: "0.85rem" }}>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Saving..." : "Save Budget"}
          </button>
        </div>
      </form>

      {loading && !statusData ? (
        <p className="muted">Loading monthly budget progress...</p>
      ) : budgets.length === 0 ? (
        <div className="alert alert-info">
          No budgets set yet. Add an overall or per-category monthly budget above.
        </div>
      ) : (
        <div className="insights-list">
          {budgets.map((b) => {
            const pctCapped = Math.min(100, Math.max(0, Number(b.percent || 0)));
            const fillClass =
              b.status === "EXCEEDED"
                ? "budget-fill-exceeded"
                : b.status === "NEAR"
                  ? "budget-fill-near"
                  : "budget-fill-ok";
            const badgeClass =
              b.status === "EXCEEDED"
                ? "sev-error"
                : b.status === "NEAR"
                  ? "sev-warning"
                  : "sev-info";
            const remainingNum = Number(b.remaining || 0);
            const isBusy = busyKey === b.budgetKey;

            return (
              <article key={b.budgetKey} className="insight-card">
                <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                  <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
                    <span className={`sev-badge ${badgeClass}`}>{b.status}</span>
                    <h3 style={{ margin: 0, fontSize: "1.05rem" }}>{b.label}</h3>
                    <span className="source-tag">Alert at {b.alertAtPercent}%</span>
                  </div>

                  <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
                    <label htmlFor={`lim-${b.budgetKey}`} className="sr-only">
                      Limit for {b.label}
                    </label>
                    <input
                      id={`lim-${b.budgetKey}`}
                      type="text"
                      inputMode="decimal"
                      className="table-input table-input-sm"
                      style={{ maxWidth: "110px" }}
                      value={draftLimits[b.budgetKey] ?? b.limit}
                      onChange={(e) =>
                        setDraftLimits((prev) => ({
                          ...prev,
                          [b.budgetKey]: e.target.value,
                        }))
                      }
                    />
                    <label htmlFor={`al-${b.budgetKey}`} className="sr-only">
                      Alert percent for {b.label}
                    </label>
                    <input
                      id={`al-${b.budgetKey}`}
                      type="number"
                      min={50}
                      max={99}
                      className="table-input table-input-sm"
                      style={{ maxWidth: "70px" }}
                      value={draftAlerts[b.budgetKey] ?? b.alertAtPercent}
                      onChange={(e) =>
                        setDraftAlerts((prev) => ({
                          ...prev,
                          [b.budgetKey]: e.target.value,
                        }))
                      }
                    />
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={isBusy}
                      onClick={() => handleUpdateRow(b.budgetKey, b.currency)}
                    >
                      Save
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={isBusy}
                      onClick={() => handleDelete(b.budgetKey)}
                    >
                      Delete
                    </button>
                  </div>
                </div>

                <div
                  className="budget-progress-track"
                  role="progressbar"
                  aria-label={`${b.label} budget progress`}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.min(100, Math.round(Number(b.percent || 0)))}
                >
                  <div
                    className={`budget-progress-fill ${fillClass}`}
                    style={{ width: `${pctCapped}%` }}
                  />
                </div>

                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    flexWrap: "wrap",
                    gap: "0.5rem",
                    marginTop: "0.5rem",
                    fontSize: "0.88rem",
                  }}
                >
                  <span>
                    <strong>{b.percent}% used</strong>, {b.currency} {b.spent} of {b.limit}
                  </span>
                  <span>
                    {remainingNum >= 0
                      ? `Remaining: ${b.currency} ${b.remaining}`
                      : `Over budget by: ${b.currency} ${b.remaining.replace("-", "")}`}
                  </span>
                </div>

                {(b.projectedMonthEnd !== null || b.unreviewedCount > 0) && (
                  <div className="muted" style={{ marginTop: "0.35rem", marginBottom: 0 }}>
                    {b.projectedMonthEnd !== null && (
                      <span>
                        Projected month-end (run-rate estimate):{" "}
                        <strong>
                          {b.currency} {b.projectedMonthEnd}
                        </strong>{" "}
                        · {b.projectionLabel}
                      </span>
                    )}
                    {b.projectedMonthEnd !== null && b.unreviewedCount > 0 && " | "}
                    {b.unreviewedCount > 0 && (
                      <span>
                        {b.unreviewedCount} unreviewed expense(s) excluded from spent
                      </span>
                    )}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
