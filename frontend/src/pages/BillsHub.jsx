import { Suspense, lazy, useState } from "react";
import PageHeader from "../components/PageHeader";
import SegmentedTabs from "../components/SegmentedTabs";
import { SkeletonTable } from "../components/Skeleton";
import { confirmExpense, listExpenses } from "../api/client";

const Expenses = lazy(() => import("./Expenses"));
const ReviewQueue = lazy(() => import("./ReviewQueue"));
const Receipts = lazy(() => import("./Receipts"));

export default function BillsHub({
  activeTab = "all",
  onTabChange,
  needsReviewCount = 0,
  showPayablesTab = false,
  onOpenAdd,
  onSelectReceipt,
  onOpenReview,
  onCountsChange,
  initialFilter,
}) {
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkMsg, setBulkMsg] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const tabs = [
    { id: "all", label: "All" },
    { id: "attention", label: "Needs attention", count: needsReviewCount },
    ...(showPayablesTab ? [{ id: "unpaid", label: "Waiting for payment" }] : []),
    { id: "files", label: "Uploaded files" },
  ];

  async function handleConfirmAllClean() {
    setBulkBusy(true);
    setBulkMsg("");
    try {
      const res = await listExpenses({ status: "NEEDS_REVIEW", limit: 50 });
      const items = res?.expenses || res?.items || [];
      const clean = items.filter((e) => {
        const issues = Array.isArray(e.issues) ? e.issues : [];
        return !issues.some((i) => i.severity === "ERROR" || i.severity === "WARNING");
      });
      let confirmed = 0;
      for (const item of clean) {
        await confirmExpense(item.expenseId, { force: false }).catch(() => null);
        confirmed += 1;
      }
      setBulkMsg(
        confirmed > 0
          ? `Confirmed ${confirmed} clean bill(s).`
          : "No clean bills without warnings to confirm."
      );
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setBulkMsg(err.message || "Could not confirm clean bills.");
    } finally {
      setBulkBusy(false);
    }
  }

  return (
    <div style={{ display: "grid", gap: "1rem", minWidth: 0, maxWidth: "100%" }}>
      <PageHeader
        title="Bills"
        subtitle="Browse all bills, fix flagged items, and track supplier payments."
        icon="expenses"
        actions={
          <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
            {activeTab === "attention" && needsReviewCount > 0 && (
              <button
                type="button"
                className="btn btn-secondary"
                disabled={bulkBusy}
                onClick={handleConfirmAllClean}
              >
                {bulkBusy ? "Confirming..." : "Confirm all clean bills"}
              </button>
            )}
            <button type="button" className="btn btn-primary" onClick={onOpenAdd}>
              + Add bill
            </button>
          </div>
        }
      />

      <SegmentedTabs
        tabs={tabs}
        activeId={activeTab}
        onChange={onTabChange}
        ariaLabel="Bills views"
      />

      {bulkMsg && (
        <div className="alert alert-info" role="status">
          {bulkMsg}
        </div>
      )}

      <Suspense fallback={<SkeletonTable rows={6} />}>
        {activeTab === "attention" ? (
          <ReviewQueue
            key={`rq-${refreshTick}`}
            onOpenReview={onOpenReview}
            onCountsChange={onCountsChange}
          />
        ) : activeTab === "files" ? (
          <Receipts onSelectReceipt={onSelectReceipt} />
        ) : activeTab === "unpaid" ? (
          <Expenses
            key={`unpaid-${refreshTick}`}
            onSelectReceipt={onSelectReceipt}
            onOpenReview={onOpenReview}
            onCountsChange={onCountsChange}
            initialFilter={{ ...(initialFilter || {}), paymentStatus: "UNPAID" }}
          />
        ) : (
          <Expenses
            key={`all-${refreshTick}`}
            onSelectReceipt={onSelectReceipt}
            onOpenReview={onOpenReview}
            onCountsChange={onCountsChange}
            initialFilter={initialFilter}
          />
        )}
      </Suspense>
    </div>
  );
}
