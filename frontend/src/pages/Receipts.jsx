import { useCallback, useEffect, useState } from "react";
import { listReceipts } from "../api/client";
import EmptyState from "../components/EmptyState";
import PageHeader from "../components/PageHeader";
import ShopAvatar from "../components/ShopAvatar";
import StatusBadge from "../components/StatusBadge";

const FINAL_STATUSES = new Set(["EXTRACTED", "PROCESSED", "FAILED"]);
const POLL_INTERVAL_MS = 3000;

function formatDate(isoString) {
  if (!isoString) return "—";
  const date = new Date(isoString);
  return Number.isNaN(date.getTime()) ? isoString : date.toLocaleString();
}

function formatSize(bytes) {
  if (typeof bytes !== "number") return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function Receipts({ onSelectReceipt }) {
  const [receipts, setReceipts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const fetchReceipts = useCallback(async ({ silent = false } = {}) => {
    if (!silent) {
      setLoading(true);
    }
    setError("");
    try {
      const data = await listReceipts();
      setReceipts(data.receipts || []);
    } catch (err) {
      setError(err.message || "Failed to load receipts.");
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    fetchReceipts();
  }, [fetchReceipts]);

  const hasInProgressReceipt = receipts.some(
    (receipt) => !FINAL_STATUSES.has(receipt.status)
  );

  useEffect(() => {
    if (!hasInProgressReceipt) {
      return undefined;
    }
    const timer = setInterval(() => {
      fetchReceipts({ silent: true });
    }, POLL_INTERVAL_MS);

    return () => clearInterval(timer);
  }, [hasInProgressReceipt, fetchReceipts]);

  return (
    <section className="card">
      <PageHeader
        icon="receipts"
        title="Receipts"
        subtitle={`Your uploaded receipts, newest first.${
          hasInProgressReceipt ? " Auto-refreshing every 3s while processing..." : ""
        }`}
        actions={
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => fetchReceipts()}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        }
      />

      {error && <div className="alert alert-error">{error}</div>}

      {loading && receipts.length === 0 ? (
        <div className="form-stack" aria-label="Loading receipts">
          <div className="skeleton-block" style={{ width: "60%" }} />
          <div className="skeleton-block" style={{ width: "100%", height: "36px" }} />
          <div className="skeleton-block" style={{ width: "100%", height: "36px" }} />
        </div>
      ) : receipts.length === 0 ? (
        <EmptyState message="No receipts uploaded yet." />
      ) : (
        <div className="table-wrap">
          <table className="receipts-table">
            <thead>
              <tr>
                <th>Receipt ID</th>
                <th>File</th>
                <th>Type</th>
                <th className="num">Size</th>
                <th>Status</th>
                <th className="num">Confidence</th>
                <th>Created</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {receipts.map((receipt) => (
                <tr key={receipt.receiptId}>
                  <td>
                    <code title={receipt.receiptId}>
                      {receipt.receiptId.slice(0, 8)}...
                    </code>
                  </td>
                  <td>
                    <div className="vendor-cell">
                      <ShopAvatar name={receipt.fileName || "Receipt"} size="sm" />
                      <span>{receipt.fileName || "original"}</span>
                    </div>
                  </td>
                  <td>{receipt.contentType}</td>
                  <td className="num">{formatSize(receipt.fileSize)}</td>
                  <td>
                    <StatusBadge status={receipt.status || "UNKNOWN"} />
                  </td>
                  <td className="num">
                    {typeof receipt.overallConfidence === "number"
                      ? `${Math.round(receipt.overallConfidence)}%`
                      : "—"}
                  </td>
                  <td>{formatDate(receipt.createdAt)}</td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => onSelectReceipt(receipt.receiptId)}
                    >
                      View
                    </button>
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
