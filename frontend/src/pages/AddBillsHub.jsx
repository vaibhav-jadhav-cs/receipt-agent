import { Suspense, lazy } from "react";
import PageHeader from "../components/PageHeader";
import SegmentedTabs from "../components/SegmentedTabs";
import { SkeletonCard } from "../components/Skeleton";

const Upload = lazy(() => import("./Upload"));
const Batches = lazy(() => import("./Batches"));

export default function AddBillsHub({
  activeTab = "single",
  onTabChange,
  onUploadComplete,
  onOpenReceipt,
  onOpenExpense,
  onOpenReviewQueue,
}) {
  const tabs = [
    { id: "single", label: "Upload & Camera" },
    { id: "batches", label: "Batches" },
  ];

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <PageHeader
        title="Add bills"
        subtitle="Drop a photo or PDF, snap with camera, or upload a batch for CA pack or split."
        icon="upload"
      />
      <SegmentedTabs
        tabs={tabs}
        activeId={activeTab}
        onChange={onTabChange}
        ariaLabel="Add bills mode"
      />
      <Suspense fallback={<SkeletonCard lines={4} />}>
        {activeTab === "batches" ? (
          <Batches
            onOpenReceipt={onOpenReceipt}
            onOpenReview={onOpenExpense}
            onOpenReviewQueue={onOpenReviewQueue}
          />
        ) : (
          <Upload
            onUploadComplete={onUploadComplete}
            onOpenReceipt={onOpenReceipt}
            onOpenExpense={onOpenExpense}
          />
        )}
      </Suspense>
    </div>
  );
}
