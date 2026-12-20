import StatusBadge from "./StatusBadge";

const PLAIN_LABELS = {
  VALIDATED: "Ready",
  CONFIRMED: "Approved",
  NEEDS_REVIEW: "Needs attention",
  PROCESSED: "Done",
  FAILED: "Failed",
  UPLOADED: "Uploaded",
  PROCESSING: "Reading",
  REFUNDED: "Refunded",
};

export default function StatusChip({ status, label, title, className = "" }) {
  const key = String(status || "UNKNOWN").trim().toUpperCase();
  const display = label || PLAIN_LABELS[key] || status;
  return (
    <span title={title} className={className}>
      <StatusBadge status={status} label={display} />
    </span>
  );
}
