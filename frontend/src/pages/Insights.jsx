import { useCallback, useEffect, useState } from "react";
import { dismissInsight, getInsights, refreshInsights } from "../api/client";
import EmptyState from "../components/EmptyState";
import PageHeader from "../components/PageHeader";

function formatTypeLabel(type) {
  return String(type || "INSIGHT").replaceAll("_", " ");
}

function renderInsightFacts(data = {}) {
  const facts = [];
  if (data.cadence) facts.push(`Cadence: ${data.cadence}`);
  if (data.occurrenceCount) facts.push(`Occurrences: ${data.occurrenceCount}`);
  if (data.averageAmount) facts.push(`Avg bill: ${data.currency || "INR"} ${data.averageAmount}`);
  if (data.estimatedYearlyCost) {
    facts.push(`Est. yearly: ${data.currency || "INR"} ${data.estimatedYearlyCost}`);
  }
  if (data.nextExpectedDate) facts.push(`Next expected: ${data.nextExpectedDate}`);
  if (data.trailingThreeMonthAvg) {
    facts.push(`3-mo avg: ${data.currency || "INR"} ${data.trailingThreeMonthAvg}`);
  }
  if (data.multiplier) facts.push(`Spike: ${data.multiplier}x`);
  if (data.daysApart !== undefined) facts.push(`Gap: ${data.daysApart} day(s)`);
  if (data.median) facts.push(`Vendor median: ${data.currency || "INR"} ${data.median}`);
  if (data.mad) facts.push(`MAD: ${data.currency || "INR"} ${data.mad}`);
  if (data.amount && !data.averageAmount) facts.push(`Amount: ${data.currency || "INR"} ${data.amount}`);
  if (data.limit && data.spent !== undefined) {
    facts.push(`Budget: ${data.currency || "INR"} ${data.spent} / ${data.limit} (${data.percent}%)`);
  }
  if (data.unreviewedCount > 0) {
    facts.push(`${data.unreviewedCount} unreviewed excluded`);
  }
  if (data.expiresOn) facts.push(`Expires: ${data.expiresOn}`);
  if (data.daysLeft !== undefined) facts.push(`Days left: ${data.daysLeft}`);
  if (data.expectedBy) facts.push(`Expected by: ${data.expectedBy}`);
  return facts;
}

export default function Insights({ onOpenExpense, onActiveCountChange }) {
  const [insights, setInsights] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [dismissingId, setDismissingId] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  const loadInsights = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await getInsights();
      const list = res.insights || [];
      setInsights(list);
      if (typeof onActiveCountChange === "function") {
        onActiveCountChange(res.activeCount ?? list.length);
      }
    } catch (err) {
      setError(err.message || "Failed to load insights.");
    } finally {
      setLoading(false);
    }
  }, [onActiveCountChange]);

  useEffect(() => {
    loadInsights();
  }, [loadInsights]);

  async function handleRefresh() {
    setRefreshing(true);
    setError("");
    setInfo("");
    try {
      const res = await refreshInsights();
      const list = res.insights || [];
      setInsights(list);
      setInfo(`Evaluated expenses cleanly (${list.length} active insight(s)).`);
      if (typeof onActiveCountChange === "function") {
        onActiveCountChange(res.activeCount ?? list.length);
      }
    } catch (err) {
      setError(err.message || "Failed to refresh insights.");
    } finally {
      setRefreshing(false);
    }
  }

  async function handleDismiss(insightId) {
    setDismissingId(insightId);
    setError("");
    try {
      await dismissInsight(insightId);
      setInsights((prev) => {
        const next = prev.filter((item) => item.insightId !== insightId);
        if (typeof onActiveCountChange === "function") {
          onActiveCountChange(next.length);
        }
        return next;
      });
    } catch (err) {
      setError(err.message || "Failed to dismiss insight.");
    } finally {
      setDismissingId("");
    }
  }

  return (
    <section className="card">
      <PageHeader
        title="Spending Insights"
        subtitle="Deterministic pattern detection: subscriptions, spikes, duplicates, outliers, and large new vendors."
        actions={
          <button
            type="button"
            className="btn btn-primary"
            disabled={refreshing || loading}
            onClick={handleRefresh}
          >
            {refreshing ? "Refreshing..." : "Refresh Insights"}
          </button>
        }
      />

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

      {loading && insights.length === 0 ? (
        <div className="form-stack" aria-label="Loading insights">
          <div className="skeleton-block" style={{ width: "45%" }} />
          <div className="skeleton-block" style={{ width: "100%", height: "64px" }} />
        </div>
      ) : insights.length === 0 ? (
        <EmptyState
          message="No active insights right now. Refresh insights after adding expenses."
          actionLabel="Refresh Insights"
          onAction={handleRefresh}
        />
      ) : (
        <div className="insights-list">
          {insights.map((ins) => {
            const sev = (ins.severity || "INFO").toUpperCase();
            const sevClass =
              sev === "HIGH" ? "sev-error" : sev === "WARNING" ? "sev-warning" : "sev-info";
            const data = ins.data || {};
            const facts = renderInsightFacts(data);
            const expenseIds = Array.isArray(data.expenseIds) ? data.expenseIds : [];
            return (
              <article key={ins.insightId} className="insight-card">
                <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                  <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
                    <span className={`sev-badge ${sevClass}`}>{sev}</span>
                    <span className="source-tag">{formatTypeLabel(ins.type)}</span>
                    <h3 style={{ margin: 0, fontSize: "1rem" }}>
                      {data.title || formatTypeLabel(ins.type)}
                    </h3>
                  </div>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={dismissingId === ins.insightId}
                    onClick={() => handleDismiss(ins.insightId)}
                  >
                    {dismissingId === ins.insightId ? "Dismissing..." : "Dismiss"}
                  </button>
                </div>

                <p style={{ margin: "0.25rem 0 0.65rem" }}>{data.message}</p>

                {facts.length > 0 && (
                  <div className="filter-chip-row" style={{ marginBottom: "0.5rem" }}>
                    {facts.map((fact) => (
                      <span key={fact} className="filter-chip">
                        {fact}
                      </span>
                    ))}
                  </div>
                )}

                {expenseIds.length > 0 && (
                  <div className="citations-row">
                    <span className="muted" style={{ margin: 0, fontSize: "0.8rem" }}>
                      Related expenses:
                    </span>
                    {expenseIds.slice(0, 6).map((eid) => (
                      <button
                        key={eid}
                        type="button"
                        className="alt-chip"
                        onClick={() => onOpenExpense(eid, expenseIds)}
                      >
                        Review {eid.slice(0, 12)}
                      </button>
                    ))}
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
