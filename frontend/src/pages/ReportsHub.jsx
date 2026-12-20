import { Suspense, lazy, useState } from "react";
import PageHeader from "../components/PageHeader";
import SegmentedTabs from "../components/SegmentedTabs";
import { SkeletonCard } from "../components/Skeleton";

const Reports = lazy(() => import("./Reports"));
const Insights = lazy(() => import("./Insights"));
const Budgets = lazy(() => import("./Budgets"));
const Subscriptions = lazy(() => import("./Subscriptions"));
const GstReport = lazy(() => import("./GstReport"));
const Export = lazy(() => import("./Export"));
const PriceWatch = lazy(() => import("./PriceWatch"));

export default function ReportsHub({
  activeTab = "summary",
  summarySection = "monthly",
  onSummarySectionChange,
  onTabChange,
  onOpenReview,
  onSelectReceipt,
  onOpenMissingBreakup,
  onActiveInsightsCountChange,
}) {
  const [localSub, setLocalSub] = useState(summarySection || "monthly");
  const activeSub = onSummarySectionChange ? summarySection : localSub;
  const setSub = (next) => {
    setLocalSub(next);
    onSummarySectionChange?.(next);
  };

  const tabs = [
    { id: "summary", label: "Summary" },
    { id: "gst", label: "GST" },
    { id: "export", label: "Export & CA pack" },
    { id: "prices", label: "Price watch" },
  ];

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <PageHeader
        title="Reports"
        subtitle="Monthly summaries, GST breakup, CA packs, and price tracking."
        icon="reports"
      />
      <SegmentedTabs
        tabs={tabs}
        activeId={activeTab}
        onChange={onTabChange}
        ariaLabel="Report sections"
      />
      <Suspense fallback={<SkeletonCard lines={5} />}>
        {activeTab === "gst" ? (
          <GstReport onOpenReview={onOpenReview} onSelectReceipt={onSelectReceipt} />
        ) : activeTab === "export" ? (
          <Export onOpenMissingBreakup={onOpenMissingBreakup} />
        ) : activeTab === "prices" ? (
          <PriceWatch onOpenExpense={onOpenReview} />
        ) : (
          <div style={{ display: "grid", gap: "1rem" }}>
            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
              {[
                { id: "monthly", label: "Monthly" },
                { id: "insights", label: "Insights" },
                { id: "budgets", label: "Budgets" },
                { id: "subscriptions", label: "Subscriptions" },
              ].map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className={`btn btn-sm ${activeSub === s.id ? "btn-primary" : "btn-secondary"}`}
                  onClick={() => setSub(s.id)}
                >
                  {s.label}
                </button>
              ))}
            </div>
            {activeSub === "insights" ? (
              <Insights onOpenExpense={onOpenReview} onActiveCountChange={onActiveInsightsCountChange} />
            ) : activeSub === "budgets" ? (
              <Budgets onOpenReviewQueue={() => onOpenReview?.()} />
            ) : activeSub === "subscriptions" ? (
              <Subscriptions onOpenExpense={onOpenReview} />
            ) : (
              <Reports onOpenExport={() => onTabChange?.("export")} />
            )}
          </div>
        )}
      </Suspense>
    </div>
  );
}
