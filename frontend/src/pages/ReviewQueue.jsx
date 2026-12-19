import { useCallback, useEffect, useState } from "react";
import { listExpenses } from "../api/client";
import EmptyState from "../components/EmptyState";
import PageHeader from "../components/PageHeader";

function countBySeverity(issues = []) {
  const counts = { ERROR: 0, WARNING: 0, INFO: 0 };
  for (const issue of issues) {
    const sev = issue?.severity || "INFO";
    counts[sev] = (counts[sev] || 0) + 1;
  }
  return counts;
}

export default function ReviewQueue({ onOpenReview, onCountsChange }) {
  const [items, setItems] = useState([]);
  const [nextToken, setNextToken] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");

  const loadQueue = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await listExpenses({ status: "NEEDS_REVIEW", limit: 25 });
      setItems(data.expenses || []);
      setNextToken(data.nextToken || null);
      setTotal(data.total ?? (data.expenses || []).length);
      if (typeof onCountsChange === "function" && data.counts) {
        onCountsChange(data.counts);
      }
    } catch (err) {
      setError(err.message || "Failed to load review queue.");
    } finally {
      setLoading(false);
    }
  }, [onCountsChange]);

  useEffect(() => {
    loadQueue();
  }, [loadQueue]);

  async function handleLoadMore() {
    if (!nextToken) return;
    setLoadingMore(true);
    setError("");
    try {
      const data = await listExpenses({ status: "NEEDS_REVIEW", limit: 25, nextToken });
      setItems((prev) => [...prev, ...(data.expenses || [])]);
      setNextToken(data.nextToken || null);
    } catch (err) {
      setError(err.message || "Failed to load next page.");
    } finally {
      setLoadingMore(false);
    }
  }

  const queueIds = items.map((item) => item.expenseId);

  return (
    <section className="card">
      <PageHeader
        icon="review"
        title="Review Queue"
        subtitle={`Expenses flagged for human review (${total} pending).`}
        actions={
          <button
            type="button"
            className="btn btn-secondary"
            onClick={loadQueue}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        }
      />

      {error && <div className="alert alert-error" role="alert">{error}</div>}

      {loading && items.length === 0 ? (
        <div className="form-stack" aria-label="Loading review queue">
          <div className="skeleton-block" style={{ width: "55%" }} />
          <div className="skeleton-block" style={{ width: "100%", height: "36px" }} />
          <div className="skeleton-block" style={{ width: "100%", height: "36px" }} />
        </div>
      ) : items.length === 0 ? (
        <EmptyState message="All caught up! No expenses currently need review." />
      ) : (
        <>
          <div className="table-wrap">
            <table className="receipts-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Vendor</th>
                  <th className="num">Total</th>
                  <th className="num">Issues</th>
                  <th>Severities</th>
                  <th>Source</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {items.map((exp) => {
                  const sev = countBySeverity(exp.issues);
                  return (
                    <tr key={exp.expenseId}>
                      <td>{exp.invoiceDate || "Missing"}</td>
                      <td>{exp.vendorName || "Missing"}</td>
                      <td className="num">
                        <strong>
                          {exp.total !== null && exp.total !== undefined
                            ? `${exp.currency ? `${exp.currency} ` : ""}${exp.total}`
                            : "Missing"}
                        </strong>
                      </td>
                      <td className="num">{(exp.issues || []).length}</td>
                      <td>
                        <div className="severity-group">
                          {sev.ERROR > 0 && (
                            <span className="sev-badge sev-error">
                              {sev.ERROR} ERROR
                            </span>
                          )}
                          {sev.WARNING > 0 && (
                            <span className="sev-badge sev-warning">
                              {sev.WARNING} WARN
                            </span>
                          )}
                          {sev.INFO > 0 && (
                            <span className="sev-badge sev-info">
                              {sev.INFO} INFO
                            </span>
                          )}
                        </div>
                      </td>
                      <td>
                        <code>{exp.source || "textract"}</code>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => onOpenReview(exp.expenseId, queueIds)}
                        >
                          Review
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {nextToken && (
            <div style={{ marginTop: "1rem", textAlign: "center" }}>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={handleLoadMore}
                disabled={loadingMore}
              >
                {loadingMore ? "Loading..." : "Load More"}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
