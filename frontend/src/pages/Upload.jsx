import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  getReceiptsBatchStatus,
  requestPresignedUpload,
  uploadFileToS3,
} from "../api/client";
import UploadDropzone from "../components/UploadDropzone";
import Icon from "../components/Icon";
import PageHeader from "../components/PageHeader";
import ShopAvatar from "../components/ShopAvatar";
import {
  createUploadQueueManager,
  MAX_BATCH_FILES,
  UPLOAD_STATES,
} from "../utils/uploadQueue";

const UPLOAD_STEPS = ["Upload", "Extract", "Verify", "Done"];

function getStepIndex(state) {
  switch (state) {
    case UPLOAD_STATES.QUEUED:
    case UPLOAD_STATES.COMPRESSING:
    case UPLOAD_STATES.HASHING:
    case UPLOAD_STATES.REQUESTING_URL:
    case UPLOAD_STATES.UPLOADING:
      return 0;
    case UPLOAD_STATES.UPLOADED:
    case UPLOAD_STATES.PROCESSING:
      return 1;
    case UPLOAD_STATES.DONE:
      return 3;
    default:
      return 0;
  }
}

function formatBytes(bytes) {
  if (!bytes || bytes < 1024) return `${bytes || 0} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function statusBadgeInfo(item) {
  switch (item.state) {
    case UPLOAD_STATES.DONE:
      return item.outcome === "NEEDS_REVIEW"
        ? { cls: "badge-amber", text: "Needs Review" }
        : { cls: "badge-green", text: "Processed" };
    case UPLOAD_STATES.FAILED:
      return { cls: "badge-red", text: "Failed" };
    case UPLOAD_STATES.DUPLICATE:
      return { cls: "badge-amber", text: "Already uploaded" };
    case UPLOAD_STATES.CANCELLED:
      return { cls: "badge-muted", text: "Cancelled" };
    case UPLOAD_STATES.UPLOADING:
      return { cls: "badge-blue", text: `Uploading ${item.progress}%` };
    case UPLOAD_STATES.PROCESSING:
      return { cls: "badge-blue", text: "Processing" };
    case UPLOAD_STATES.UPLOADED:
      return { cls: "badge-blue", text: "Uploaded" };
    case UPLOAD_STATES.COMPRESSING:
    case UPLOAD_STATES.HASHING:
    case UPLOAD_STATES.REQUESTING_URL:
      return { cls: "badge-blue", text: item.state.replace("_", " ") };
    default:
      return { cls: "badge-muted", text: "Queued" };
  }
}

export default function Upload({ onUploadComplete, onOpenReceipt, onOpenExpense }) {
  const [queueItems, setQueueItems] = useState([]);
  const [previews, setPreviews] = useState({});
  const [summaryToast, setSummaryToast] = useState("");
  const [notice, setNotice] = useState("");
  const previewsRef = useRef({});

  const manager = useMemo(
    () =>
      createUploadQueueManager({
        requestPresignFn: requestPresignedUpload,
        uploadPutFn: uploadFileToS3,
        fetchStatusFn: getReceiptsBatchStatus,
        onChange: (snap) => setQueueItems(snap),
        onBatchComplete: ({ summaryText }) => {
          setSummaryToast(summaryText);
        },
      }),
    []
  );

  // Clean up object URLs on unmount
  useEffect(() => {
    return () => {
      for (const url of Object.values(previewsRef.current)) {
        URL.revokeObjectURL(url);
      }
      manager.cancelAll();
    };
  }, [manager]);

  // Warn before closing tab/window while uploads are actively running
  useEffect(() => {
    const active = queueItems.some((it) =>
      [
        UPLOAD_STATES.COMPRESSING,
        UPLOAD_STATES.HASHING,
        UPLOAD_STATES.REQUESTING_URL,
        UPLOAD_STATES.UPLOADING,
      ].includes(it.state)
    );
    if (!active) return undefined;
    const handler = (e) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [queueItems]);

  const enqueueFiles = useCallback(
    (incomingFiles) => {
      setSummaryToast("");
      const res = manager.addFiles(incomingFiles);
      const snap = manager.getItems();
      const nextPreviews = { ...previewsRef.current };
      for (const it of snap) {
        if (!nextPreviews[it.id] && it.file && String(it.file.type || "").startsWith("image/")) {
          nextPreviews[it.id] = URL.createObjectURL(it.file);
        }
      }
      previewsRef.current = nextPreviews;
      setPreviews(nextPreviews);
      if (res.rejectedOverflow > 0) {
        setNotice(`Batch limit is ${MAX_BATCH_FILES} files; ${res.rejectedOverflow} extra file(s) skipped.`);
      } else {
        setNotice("");
      }
    },
    [manager]
  );

  // Paste screenshot / image from clipboard (Ctrl+V)
  useEffect(() => {
    const onPaste = (event) => {
      const items = event.clipboardData?.items;
      if (!items) return;
      const files = [];
      for (const item of items) {
        if (item.kind === "file") {
          const f = item.getAsFile();
          if (f) files.push(f);
        }
      }
      if (files.length > 0) {
        enqueueFiles(files);
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [enqueueFiles]);

  const queuedCount = queueItems.filter((it) => it.state === UPLOAD_STATES.QUEUED).length;
  const activeCount = queueItems.filter((it) =>
    [
      UPLOAD_STATES.QUEUED,
      UPLOAD_STATES.COMPRESSING,
      UPLOAD_STATES.HASHING,
      UPLOAD_STATES.REQUESTING_URL,
      UPLOAD_STATES.UPLOADING,
    ].includes(it.state)
  ).length;

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Upload Receipts</h2>
          <p className="muted" style={{ marginTop: "0.25rem" }}>
            Batch upload up to {MAX_BATCH_FILES} photos or PDFs straight to S3 with automatic duplicate
            checks and client-side compression.
          </p>
        </div>
        <div className="button-row">
          <button
            type="button"
            className="btn btn-primary"
            disabled={queuedCount === 0}
            onClick={() => manager.start()}
          >
            Start Upload ({queuedCount})
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={activeCount === 0}
            onClick={() => manager.cancelAll()}
          >
            Cancel All
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={onUploadComplete}
          >
            View Receipts
          </button>
        </div>
      </div>

      <UploadDropzone onFilesSelected={enqueueFiles} disabled={false} />

      <div className="sr-only" role="status" aria-live="polite">
        {summaryToast || (queueItems.length > 0 ? `${queueItems.length} file(s) in queue.` : "")}
      </div>

      {notice && (
        <div className="alert alert-info" style={{ marginTop: "0.75rem" }}>
          {notice}
        </div>
      )}

      {summaryToast && (
        <div className="alert alert-success" role="status" style={{ marginTop: "0.75rem" }}>
          <strong>Batch complete:</strong> {summaryToast}
        </div>
      )}

      {queueItems.length > 0 && (
        <div className="insights-list" style={{ marginTop: "1rem" }}>
          {queueItems.map((item) => {
            const badge = statusBadgeInfo(item);
            const previewUrl = previews[item.id];
            const isImage = Boolean(previewUrl);
            const canRotate = isImage && item.state === UPLOAD_STATES.QUEUED;
            const savedBytes =
              item.compressed && item.originalSize > item.finalSize
                ? item.originalSize - item.finalSize
                : 0;

            return (
              <div key={item.id} className="insight-card" style={{ display: "grid", gridTemplateColumns: "auto 1fr auto", gap: "0.85rem", alignItems: "center" }}>
                {isImage ? (
                  <div
                    style={{
                      width: "64px",
                      height: "64px",
                      overflow: "hidden",
                      borderRadius: "6px",
                      border: "1px solid #d1d5db",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      background: "#f9fafb",
                    }}
                  >
                    <img
                      src={previewUrl}
                      alt={`Preview of ${item.fileName}`}
                      style={{
                        maxWidth: "100%",
                        maxHeight: "100%",
                        transform: `rotate(${item.rotationDegrees}deg)`,
                      }}
                    />
                  </div>
                ) : (
                  <div
                    style={{
                      width: "64px",
                      height: "64px",
                      borderRadius: "6px",
                      border: "1px solid #d1d5db",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      fontSize: "0.75rem",
                      fontWeight: 700,
                      background: "#f3f4f6",
                    }}
                  >
                    PDF
                  </div>
                )}

                <div>
                  <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
                    <ShopAvatar name={item.fileName} size="sm" />
                    <strong>{item.fileName}</strong>
                    <span className={`badge ${badge.cls}`}>{badge.text}</span>
                    {item.state === UPLOAD_STATES.DONE && (
                      <span className="upload-check-pop" aria-label="Upload and processing complete">
                        <Icon name="check" size={14} />
                      </span>
                    )}
                    {item.rotationDegrees !== 0 && (
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        Rotated {item.rotationDegrees}&deg;
                      </span>
                    )}
                  </div>

                  {![UPLOAD_STATES.FAILED, UPLOAD_STATES.CANCELLED, UPLOAD_STATES.DUPLICATE].includes(item.state) && (
                    <div className="upload-stepper" aria-label={`Pipeline progress for ${item.fileName}`}>
                      {UPLOAD_STEPS.map((stepLabel, idx) => {
                        const activeIdx = getStepIndex(item.state);
                        const isDone = item.state === UPLOAD_STATES.DONE || idx < activeIdx;
                        const isCurrent = item.state !== UPLOAD_STATES.DONE && idx === activeIdx;
                        return (
                          <span
                            key={stepLabel}
                            className={`upload-step ${isDone ? "upload-step-done" : ""} ${
                              isCurrent ? "upload-step-active" : ""
                            }`}
                          >
                            <span className="upload-step-dot" aria-hidden="true" />
                            <span>{stepLabel}</span>
                          </span>
                        );
                      })}
                    </div>
                  )}

                  <div className="muted" style={{ fontSize: "0.82rem", marginTop: "0.2rem" }}>
                    Size: {formatBytes(item.originalSize)}
                    {item.compressed && (
                      <>
                        {" "}&rarr; <strong>{formatBytes(item.finalSize)}</strong>
                        {savedBytes > 0 ? ` (saved ${formatBytes(savedBytes)})` : ""}
                      </>
                    )}
                  </div>

                  {item.state === UPLOAD_STATES.UPLOADING && (
                    <div className="progress-track" aria-label={`Progress for ${item.fileName}`} style={{ marginTop: "0.35rem" }}>
                      <div className="progress-fill" style={{ width: `${item.progress}%` }} />
                    </div>
                  )}

                  {item.error && item.state !== UPLOAD_STATES.DUPLICATE && (
                    <div style={{ color: "#b91c1c", fontSize: "0.82rem", marginTop: "0.25rem" }}>
                      {item.error}
                    </div>
                  )}

                  {item.state === UPLOAD_STATES.DUPLICATE && (
                    <div className="button-row" style={{ marginTop: "0.35rem" }}>
                      <span style={{ fontSize: "0.82rem", color: "#92400e" }}>
                        Already uploaded previously.
                      </span>
                      {item.existingReceiptId && typeof onOpenReceipt === "function" && (
                        <button
                          type="button"
                          className="link-btn"
                          onClick={() => onOpenReceipt(item.existingReceiptId)}
                        >
                          View existing receipt
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => manager.retryItem(item.id, { forceDuplicate: true })}
                      >
                        Upload anyway
                      </button>
                    </div>
                  )}

                  {item.state === UPLOAD_STATES.DONE && (
                    <div className="button-row" style={{ marginTop: "0.3rem" }}>
                      {item.expenseId && typeof onOpenExpense === "function" && (
                        <button
                          type="button"
                          className="link-btn"
                          onClick={() => onOpenExpense(item.expenseId)}
                        >
                          Review Expense &rarr;
                        </button>
                      )}
                      {item.receiptId && typeof onOpenReceipt === "function" && (
                        <button
                          type="button"
                          className="link-btn"
                          onClick={() => onOpenReceipt(item.receiptId)}
                        >
                          Open Receipt
                        </button>
                      )}
                    </div>
                  )}
                </div>

                <div className="button-row">
                  {canRotate && (
                    <>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        aria-label={`Rotate ${item.fileName} 90 degrees left`}
                        onClick={() => manager.rotateItem(item.id, -90)}
                      >
                        &curvearrowleft; 90&deg;
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        aria-label={`Rotate ${item.fileName} 90 degrees right`}
                        onClick={() => manager.rotateItem(item.id, 90)}
                      >
                        &curvearrowright; 90&deg;
                      </button>
                    </>
                  )}

                  {item.state === UPLOAD_STATES.FAILED && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => manager.retryItem(item.id)}
                    >
                      Retry
                    </button>
                  )}

                  {![UPLOAD_STATES.DONE, UPLOAD_STATES.PROCESSING, UPLOAD_STATES.UPLOADED].includes(item.state) && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() =>
                        item.state === UPLOAD_STATES.QUEUED || item.state === UPLOAD_STATES.CANCELLED || item.state === UPLOAD_STATES.FAILED || item.state === UPLOAD_STATES.DUPLICATE
                          ? manager.removeItem(item.id)
                          : manager.cancelItem(item.id)
                      }
                    >
                      {item.state === UPLOAD_STATES.QUEUED || item.state === UPLOAD_STATES.CANCELLED || item.state === UPLOAD_STATES.FAILED || item.state === UPLOAD_STATES.DUPLICATE
                        ? "Remove"
                        : "Cancel"}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
