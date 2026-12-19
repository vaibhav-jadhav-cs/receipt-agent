import { useCallback, useEffect, useMemo, useState } from "react";
import {
  getCategories,
  listExpenses,
  recategorizeExpenses,
  updateExpense,
} from "../api/client";
import CategoryBadge from "../components/CategoryBadge";
import RecategorizeDialog from "../components/RecategorizeDialog";

const STATUS_OPTIONS = ["ALL", "NEEDS_REVIEW", "VALIDATED", "CONFIRMED"];
const SOURCE_OPTIONS = ["ALL", "RULE", "AGENT", "USER"];

function sumTotalsByCurrency(expenses) {
  const buckets = new Map();
  for (const exp of expenses) {
    if (exp.total === null || exp.total === undefined || exp.total === "") {
      continue;
    }
    const raw = String(exp.total).trim();
    const match = raw.match(/^(-?)(\d+)(?:\.(\d+))?$/);
    if (!match) continue;
    const sign = match[1] === "-" ? -1n : 1n;
    const whole = BigInt(match[2]);
    const fracPadded = (match[3] || "").slice(0, 2).padEnd(2, "0");
    const minor = sign * (whole * 100n + BigInt(fracPadded));
    const currency = exp.currency || "INR";
    buckets.set(currency, (buckets.get(currency) || 0n) + minor);
  }

  return Array.from(buckets.entries()).map(([currency, totalMinor]) => {
    const absMinor = totalMinor < 0n ? -totalMinor : totalMinor;
    const whole = absMinor / 100n;
    const frac = String(absMinor % 100n).padStart(2, "0");
    const prefix = totalMinor < 0n ? "-" : "";
    return `${currency} ${prefix}${whole}.${frac}`;
  });
}

export default function Expenses({
  onSelectReceipt,
  onOpenReview,
  onCountsChange,
  initialFilter,
}) {
  const [expenses, setExpenses] = useState([]);
  const [categories, setCategories] = useState([]);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [categoryFilter, setCategoryFilter] = useState(initialFilter?.category || "ALL");
  const [sourceFilter, setSourceFilter] = useState("ALL");
  const [vendorFilter, setVendorFilter] = useState(initialFilter?.vendor || "");
  const [missingTaxBreakup, setMissingTaxBreakup] = useState(
    Boolean(initialFilter?.missingTaxBreakup)
  );
  const [loading, setLoading] = useState(true);
  const [savingId, setSavingId] = useState("");
  const [recatPrompt, setRecatPrompt] = useState(null);
  const [recatBusy, setRecatBusy] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  useEffect(() => {
    if (!initialFilter) return;
    setCategoryFilter(initialFilter.category || "ALL");
    setVendorFilter(initialFilter.vendor || "");
    setStatusFilter(initialFilter.status || "ALL");
    setSourceFilter("ALL");
    setMissingTaxBreakup(Boolean(initialFilter.missingTaxBreakup));
  }, [initialFilter]);

  const fetchExpenses = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [data, catRes] = await Promise.all([
        listExpenses({
          status: statusFilter,
          category: categoryFilter,
          categorySource: sourceFilter,
          vendor: vendorFilter,
          missingTaxBreakup,
        }),
        getCategories(),
      ]);
      setExpenses(data.expenses || []);
      setCategories(catRes.categories || []);
      if (typeof onCountsChange === "function" && data.counts) {
        onCountsChange(data.counts);
      }
    } catch (err) {
      setError(err.message || "Failed to load expenses.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, categoryFilter, sourceFilter, vendorFilter, missingTaxBreakup, onCountsChange]);

  useEffect(() => {
    fetchExpenses();
  }, [fetchExpenses]);

  const totalSummaries = useMemo(() => sumTotalsByCurrency(expenses), [expenses]);

  async function handleInlineCategoryChange(expense, newCategory) {
    if (!newCategory || newCategory === expense.category) return;
    setSavingId(expense.expenseId);
    setError("");
    setInfo("");
    try {
      const res = await updateExpense(expense.expenseId, {
        version: expense.version || 1,
        category: newCategory,
      });
      const updated = res.expense;
      setExpenses((prev) =>
        prev.map((item) => (item.expenseId === expense.expenseId ? updated : item))
      );
      if (typeof onCountsChange === "function") {
        // Refresh counts cleanly after edit
        const refreshed = await listExpenses({ status: "NEEDS_REVIEW", limit: 1 });
        if (refreshed.counts) onCountsChange(refreshed.counts);
      }
      if (updated.vendorKey) {
        const dry = await recategorizeExpenses({
          vendorKey: updated.vendorKey,
          category: newCategory,
          dryRun: true,
        });
        if (dry.count > 0) {
          setRecatPrompt({
            vendorKey: updated.vendorKey,
            vendorLabel: updated.vendorName || updated.vendorKey,
            category: newCategory,
            count: dry.count,
            examples: dry.examples || [],
          });
        }
      }
    } catch (err) {
      setError(
        err.status === 409
          ? "Conflict (409): Expense changed elsewhere. Refreshing list."
          : err.message || "Failed to update category."
      );
      if (err.status === 409) {
        await fetchExpenses();
      }
    } finally {
      setSavingId("");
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
      setInfo(
        `Applied '${recatPrompt.category}' to ${res.updatedCount} earlier expense(s) from ${recatPrompt.vendorLabel}.`
      );
      setRecatPrompt(null);
      await fetchExpenses();
    } catch (err) {
      setError(err.message || "Failed to recategorize earlier expenses.");
    } finally {
      setRecatBusy(false);
    }
  }

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Expenses</h2>
          <p className="muted">Extracted &amp; categorised expenses, newest first.</p>
        </div>
        <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
          <label htmlFor="expense-status-filter" className="muted" style={{ margin: 0 }}>
            Status:
          </label>
          <select
            id="expense-status-filter"
            className="select-input"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>

          <label htmlFor="expense-category-filter" className="muted" style={{ margin: 0 }}>
            Category:
          </label>
          <select
            id="expense-category-filter"
            className="select-input"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
          >
            <option value="ALL">ALL</option>
            <option value="__UNCATEGORISED__">Uncategorised</option>
            {categories.map((cat) => (
              <option key={cat.categoryName} value={cat.categoryName}>
                {cat.categoryName}
              </option>
            ))}
          </select>

          <label htmlFor="expense-source-filter" className="muted" style={{ margin: 0 }}>
            Source:
          </label>
          <select
            id="expense-source-filter"
            className="select-input"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value)}
          >
            {SOURCE_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>

          <label htmlFor="expense-vendor-filter" className="muted" style={{ margin: 0 }}>
            Vendor:
          </label>
          <input
            id="expense-vendor-filter"
            type="text"
            className="select-input"
            placeholder="Filter vendor..."
            value={vendorFilter}
            onChange={(e) => setVendorFilter(e.target.value)}
          />

          <label className="checkbox-inline" htmlFor="expense-missing-breakup-filter">
            <input
              id="expense-missing-breakup-filter"
              type="checkbox"
              checked={missingTaxBreakup}
              onChange={(e) => setMissingTaxBreakup(e.target.checked)}
            />
            <span>GST breakup missing</span>
          </label>

          <button
            type="button"
            className="btn btn-secondary"
            onClick={fetchExpenses}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>
      </div>

      <RecategorizeDialog
        promptState={recatPrompt}
        busy={recatBusy}
        onApply={handleApplyRecategorize}
        onDismiss={() => setRecatPrompt(null)}
      />

      <div className="summary-banner">
        <div>
          <div className="muted" style={{ margin: 0 }}>Total Spent</div>
          <div className="summary-amount">
            {totalSummaries.length > 0 ? totalSummaries.join(" · ") : "INR 0.00"}
          </div>
        </div>
        <div className="muted" style={{ margin: 0 }}>
          {expenses.length} {expenses.length === 1 ? "expense" : "expenses"}
        </div>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {info && <div className="alert alert-success" role="status">{info}</div>}

      {loading && expenses.length === 0 ? (
        <p className="muted">Loading expenses...</p>
      ) : expenses.length === 0 ? (
        <p className="muted">No expenses matching the selected filters.</p>
      ) : (
        <div className="table-wrap">
          <table className="receipts-table">
            <thead>
              <tr>
                <th>Invoice Date</th>
                <th>Vendor</th>
                <th>Category</th>
                <th>Change Category</th>
                <th>Total</th>
                <th>Status</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {expenses.map((expense) => (
                <tr key={expense.expenseId}>
                  <td>{expense.invoiceDate || "—"}</td>
                  <td>{expense.vendorName || "—"}</td>
                  <td>
                    <CategoryBadge
                      category={expense.category}
                      categorySource={expense.categorySource}
                      categoryConfidence={expense.categoryConfidence}
                      categoryRationale={expense.categoryRationale}
                    />
                  </td>
                  <td>
                    <select
                      aria-label={`Category for ${expense.vendorName || expense.expenseId}`}
                      className="select-input"
                      value={expense.category || ""}
                      disabled={savingId === expense.expenseId}
                      onChange={(e) => handleInlineCategoryChange(expense, e.target.value)}
                    >
                      <option value="">-- Select --</option>
                      {categories.map((cat) => (
                        <option key={cat.categoryName} value={cat.categoryName}>
                          {cat.categoryName}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <strong>
                      {expense.total !== null && expense.total !== undefined
                        ? `${expense.currency ? `${expense.currency} ` : ""}${expense.total}`
                        : "—"}
                    </strong>
                  </td>
                  <td>
                    <span
                      className={`badge badge-${(
                        expense.status || "pending_validation"
                      ).toLowerCase()}`}
                    >
                      {expense.status}
                    </span>
                  </td>
                  <td>
                    <div className="button-row">
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() =>
                          onOpenReview(
                            expense.expenseId,
                            expenses.map((e) => e.expenseId)
                          )
                        }
                      >
                        Review
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => onSelectReceipt(expense.receiptId)}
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
    </section>
  );
}
