import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  addBatchItems,
  closeBatch,
  createBatch,
  createBatchGstPack,
  createBatchReimbursement,
  getBatchDetail,
  getExportJobStatus,
  getReceiptsBatchStatus,
  listBatches,
  parseBatchSplit,
  requestPresignedUpload,
  saveBatchSplit,
  uploadFileToS3,
} from "../api/client";
import Card from "../components/Card";
import EmptyState from "../components/EmptyState";
import PageHeader from "../components/PageHeader";
import StatusBadge from "../components/StatusBadge";
import UploadDropzone from "../components/UploadDropzone";
import { createUploadQueueManager, UPLOAD_STATES } from "../utils/uploadQueue";

function formatInr(val) {
  if (val === null || val === undefined || val === "") return "—";
  const num = Number(val);
  if (!Number.isFinite(num)) return String(val);
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  }).format(num);
}

function badgeToneForBatchStatus(status) {
  const s = String(status || "").toUpperCase();
  if (s === "CLOSED") return "success";
  if (s === "OPEN") return "info";
  return "neutral";
}

function badgeToneForItemStatus(status) {
  const s = String(status || "").toUpperCase();
  if (s === "PROCESSED" || s === "VALIDATED" || s === "CONFIRMED") return "success";
  if (s === "NEEDS_REVIEW") return "warning";
  if (s === "FAILED") return "danger";
  return "info";
}

export default function Batches({ onOpenReceipt, onOpenReview, onOpenReviewQueue }) {
  const [batches, setBatches] = useState([]);
  const [selectedBatchId, setSelectedBatchId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [statusMessage, setStatusMessage] = useState("");

  // Upload queue state for attaching bills directly to the selected batch
  const [queueItems, setQueueItems] = useState([]);
  const attachedReceiptIdsRef = useRef(new Set());
  const managerRef = useRef(null);
  const selectedBatchIdRef = useRef(selectedBatchId);
  selectedBatchIdRef.current = selectedBatchId;

  // Output panels
  const [activeTool, setActiveTool] = useState(null); // "reimburse" | "split" | null
  const [busyAction, setBusyAction] = useState("");
  const [packJobStatus, setPackJobStatus] = useState(null);

  // Reimbursement form
  const [reimburseForm, setReimburseForm] = useState({
    employeeName: "",
    purpose: "",
    tripStart: "",
    tripEnd: "",
    perDiem: "",
    nonReimbursableRules: "alcohol, liquor, tobacco, personal",
  });
  const [reimbursePreview, setReimbursePreview] = useState(null);

  // Split state
  const [splitText, setSplitText] = useState("");
  const [splitDraft, setSplitDraft] = useState(null);
  const [excludedReceiptIds, setExcludedReceiptIds] = useState([]);
  const [savedSplit, setSavedSplit] = useState(null);
  const [upiId, setUpiId] = useState("");
  const [copiedNotice, setCopiedNotice] = useState("");

  const loadBatches = useCallback(async () => {
    setLoadingList(true);
    setError("");
    try {
      const data = await listBatches();
      const list = data?.batches || [];
      setBatches(list);
      if (!selectedBatchIdRef.current && list.length > 0) {
        setSelectedBatchId(list[0].batchId);
      }
    } catch (err) {
      setError(err.message || "Failed to load batches.");
    } finally {
      setLoadingList(false);
    }
  }, []);

  const loadDetail = useCallback(async (batchId) => {
    if (!batchId) return;
    setLoadingDetail(true);
    setError("");
    try {
      const data = await getBatchDetail(batchId);
      setDetail(data);
      setSavedSplit(data?.split || null);
      if (data?.split?.excludedReceiptIds) {
        setExcludedReceiptIds(data.split.excludedReceiptIds);
      } else {
        setExcludedReceiptIds([]);
      }
    } catch (err) {
      setError(err.message || "Failed to load batch detail.");
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    loadBatches();
  }, [loadBatches]);

  useEffect(() => {
    if (selectedBatchId) {
      setReimbursePreview(null);
      setSplitDraft(null);
      setPackJobStatus(null);
      loadDetail(selectedBatchId);
    } else {
      setDetail(null);
    }
  }, [selectedBatchId, loadDetail]);

  // Upload queue manager bound to the currently selected batch
  useEffect(() => {
    const manager = createUploadQueueManager({
      requestPresignFn: requestPresignedUpload,
      uploadPutFn: uploadFileToS3,
      fetchStatusFn: getReceiptsBatchStatus,
      onChange: (snapshot) => {
        setQueueItems(snapshot);
        const batchId = selectedBatchIdRef.current;
        if (!batchId) return;
        const newlyUploaded = snapshot
          .filter(
            (it) =>
              it.receiptId &&
              (it.state === UPLOAD_STATES.UPLOADED ||
                it.state === UPLOAD_STATES.PROCESSING ||
                it.state === UPLOAD_STATES.DONE) &&
              !attachedReceiptIdsRef.current.has(it.receiptId)
          )
          .map((it) => it.receiptId);
        if (newlyUploaded.length > 0) {
          newlyUploaded.forEach((id) => attachedReceiptIdsRef.current.add(id));
          addBatchItems(batchId, newlyUploaded)
            .then(() => loadDetail(batchId))
            .catch((err) => setError(err.message || "Failed to attach uploaded bills."));
        }
      },
      onBatchComplete: () => {
        if (selectedBatchIdRef.current) {
          loadDetail(selectedBatchIdRef.current);
          loadBatches();
        }
      },
    });
    managerRef.current = manager;
    return () => manager.cancelAll();
  }, [loadBatches, loadDetail]);

  async function handleCreateBatch(e) {
    e.preventDefault();
    setCreating(true);
    setError("");
    try {
      const created = await createBatch(newTitle.trim());
      setNewTitle("");
      await loadBatches();
      if (created?.batchId) {
        setSelectedBatchId(created.batchId);
      }
      setStatusMessage("Batch created. Drop bills below to add them.");
    } catch (err) {
      setError(err.message || "Failed to create batch.");
    } finally {
      setCreating(false);
    }
  }

  async function handleFilesSelected(files) {
    if (!files || files.length === 0) return;
    let targetBatchId = selectedBatchId;
    if (!targetBatchId) {
      try {
        const created = await createBatch("Web Batch");
        targetBatchId = created?.batchId;
        setSelectedBatchId(targetBatchId);
        await loadBatches();
      } catch (err) {
        setError(err.message || "Could not create a batch for uploads.");
        return;
      }
    }
    managerRef.current?.enqueue(files);
    managerRef.current?.start();
  }

  async function handleCloseBatch() {
    if (!selectedBatchId) return;
    setBusyAction("close");
    setError("");
    try {
      await closeBatch(selectedBatchId);
      await loadDetail(selectedBatchId);
      await loadBatches();
      setStatusMessage("Batch closed.");
    } catch (err) {
      setError(err.message || "Failed to close batch.");
    } finally {
      setBusyAction("");
    }
  }

  async function handleGenerateGstPack() {
    if (!selectedBatchId) return;
    setBusyAction("gst");
    setError("");
    setPackJobStatus(null);
    try {
      const res = await createBatchGstPack(selectedBatchId);
      if (res?.jobId) {
        setPackJobStatus({ jobId: res.jobId, status: res.status || "QUEUED", progress: 0 });
        pollJob(res.jobId);
      }
      setStatusMessage("CA GST Pack queued. It will appear under Outputs when ready.");
      await loadDetail(selectedBatchId);
    } catch (err) {
      setError(err.message || "Failed to start CA GST Pack.");
    } finally {
      setBusyAction("");
    }
  }

  async function pollJob(jobId) {
    for (let i = 0; i < 20; i += 1) {
      await new Promise((r) => setTimeout(r, 2000));
      try {
        const job = await getExportJobStatus(jobId);
        setPackJobStatus(job);
        if (job?.status === "DONE" || job?.status === "FAILED") {
          if (selectedBatchIdRef.current) {
            await loadDetail(selectedBatchIdRef.current);
          }
          break;
        }
      } catch {
        break;
      }
    }
  }

  async function handleGenerateReimbursement(e) {
    e.preventDefault();
    if (!selectedBatchId) return;
    setBusyAction("reimburse");
    setError("");
    try {
      const rules = reimburseForm.nonReimbursableRules
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const payload = {
        employeeName: reimburseForm.employeeName.trim(),
        purpose: reimburseForm.purpose.trim(),
        tripStart: reimburseForm.tripStart.trim(),
        tripEnd: reimburseForm.tripEnd.trim(),
        perDiem: reimburseForm.perDiem ? reimburseForm.perDiem.trim() : null,
        nonReimbursableRules: rules,
      };
      const res = await createBatchReimbursement(selectedBatchId, payload);
      setReimbursePreview(res);
      setStatusMessage("Reimbursement claim sheet generated.");
      await loadDetail(selectedBatchId);
    } catch (err) {
      setError(err.message || "Failed to generate reimbursement summary.");
    } finally {
      setBusyAction("");
    }
  }

  async function handleParseSplit(e) {
    e.preventDefault();
    if (!selectedBatchId || !splitText.trim()) return;
    setBusyAction("splitParse");
    setError("");
    try {
      const res = await parseBatchSplit(selectedBatchId, splitText.trim());
      setSplitDraft(res);
    } catch (err) {
      setError(err.message || "Could not parse split instruction.");
    } finally {
      setBusyAction("");
    }
  }

  function toggleExclusion(receiptId) {
    setExcludedReceiptIds((prev) =>
      prev.includes(receiptId) ? prev.filter((id) => id !== receiptId) : [...prev, receiptId]
    );
  }

  async function handleConfirmSplit() {
    if (!selectedBatchId || !splitDraft) return;
    setBusyAction("splitSave");
    setError("");
    try {
      const res = await saveBatchSplit(selectedBatchId, {
        participants: splitDraft.participants || [],
        rule: splitDraft.rule || { mode: "equal", weights: {} },
        excludedReceiptIds,
        payer: splitDraft.payer || (splitDraft.participants || [])[0] || "Me",
        upiId: upiId.trim(),
      });
      setSavedSplit(res);
      setSplitDraft(null);
      setStatusMessage("Split saved and balances computed.");
      await loadDetail(selectedBatchId);
    } catch (err) {
      setError(err.message || "Failed to save split.");
    } finally {
      setBusyAction("");
    }
  }

  const shareText = useMemo(() => {
    if (!savedSplit) return "";
    const lines = ["Receipt Agent — Split Summary"];
    lines.push(`Included total: ${formatInr(savedSplit.includedTotal)}`);
    if (Array.isArray(savedSplit.transfers) && savedSplit.transfers.length > 0) {
      lines.push("Transfers:");
      for (const t of savedSplit.transfers) {
        lines.push(`- ${t.from} pays ${t.to}: ${formatInr(t.amount)}`);
      }
    } else {
      lines.push("All settled!");
    }
    if (savedSplit.upiText) {
      lines.push(savedSplit.upiText);
    }
    return lines.join("\n");
  }, [savedSplit]);

  async function copyShareText() {
    if (!shareText) return;
    try {
      await navigator.clipboard.writeText(shareText);
      setCopiedNotice("Copied!");
      setTimeout(() => setCopiedNotice(""), 2000);
    } catch {
      setCopiedNotice("Copy failed");
    }
  }

  const batch = detail?.batch;
  const items = detail?.items || [];
  const outputs = detail?.outputs || [];
  const needsLookCount = detail?.needsLookCount ?? 0;

  return (
    <div className="page-stack">
      <PageHeader
        icon="receipts"
        title="Batches & One-Tap Outputs"
        subtitle="Group bills from Telegram or web upload, then export a CA GST pack, employee reimbursement sheet, or roommate split."
      />

      {error && (
        <div className="alert-banner alert-danger" role="alert">
          {error}
        </div>
      )}
      {statusMessage && (
        <div className="alert-banner alert-info" role="status">
          {statusMessage}
        </div>
      )}

      <div className="split-grid" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(280px, 100%), 1fr))", gap: "16px" }}>
        <Card title="Your Batches">
          <form onSubmit={handleCreateBatch} style={{ display: "flex", gap: "8px", marginBottom: "12px" }}>
            <input
              type="text"
              placeholder="New batch title (optional)"
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              aria-label="New batch title"
            />
            <button type="submit" className="btn-primary" disabled={creating}>
              {creating ? "..." : "New"}
            </button>
          </form>

          {loadingList ? (
            <p className="muted-text">Loading batches...</p>
          ) : batches.length === 0 ? (
            <EmptyState
              title="No batches yet"
              description="Create a batch or forward bills to @ReceiptAgentBot with /batch."
            />
          ) : (
            <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: "8px" }}>
              {batches.map((b) => {
                const isSelected = b.batchId === selectedBatchId;
                return (
                  <li key={b.batchId}>
                    <button
                      type="button"
                      className={isSelected ? "btn-primary" : "btn-secondary"}
                      style={{
                        width: "100%",
                        textAlign: "left",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                      }}
                      onClick={() => setSelectedBatchId(b.batchId)}
                    >
                      <span>{b.title || `Batch ${b.batchId.slice(0, 8)}`}</span>
                      <StatusBadge tone={badgeToneForBatchStatus(b.status)} label={b.status || "OPEN"} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <div className="page-stack">
          {!selectedBatchId ? (
            <Card title="Select or create a batch">
              <EmptyState
                title="No batch selected"
                description="Choose a batch on the left or create a new one to upload bills and generate outputs."
              />
            </Card>
          ) : loadingDetail && !batch ? (
            <Card title="Batch Details">
              <p className="muted-text">Loading batch...</p>
            </Card>
          ) : (
            <>
              <Card
                title={batch?.title || `Batch ${(batch?.batchId || "").slice(0, 8)}`}
                subtitle={detail?.summaryText || `${items.length} bills received`}
              >
                <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginBottom: "12px" }}>
                  <StatusBadge tone={badgeToneForBatchStatus(batch?.status)} label={batch?.status || "OPEN"} />
                  {needsLookCount > 0 && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => onOpenReviewQueue?.()}
                    >
                      Fix the {needsLookCount}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busyAction === "gst" || items.length === 0}
                    onClick={handleGenerateGstPack}
                  >
                    {busyAction === "gst" ? "Starting..." : "CA GST Pack"}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={items.length === 0}
                    onClick={() => setActiveTool(activeTool === "reimburse" ? null : "reimburse")}
                  >
                    Reimbursement
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={items.length === 0}
                    onClick={() => setActiveTool(activeTool === "split" ? null : "split")}
                  >
                    Split
                  </button>
                  {batch?.status !== "CLOSED" && (
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={busyAction === "close"}
                      onClick={handleCloseBatch}
                    >
                      Close Batch
                    </button>
                  )}
                </div>

                {packJobStatus && (
                  <p className="muted-text" style={{ marginBottom: "8px" }}>
                    GST Pack Job: <strong>{packJobStatus.status}</strong> ({packJobStatus.progress ?? 0}%)
                    {packJobStatus.downloadUrl && (
                      <>
                        {" "}
                        —{" "}
                        <a href={packJobStatus.downloadUrl} target="_blank" rel="noreferrer">
                          Download ZIP
                        </a>
                      </>
                    )}
                  </p>
                )}

                <UploadDropzone onFilesSelected={handleFilesSelected} disabled={batch?.status === "CLOSED"} />

                {queueItems.length > 0 && (
                  <div style={{ marginTop: "10px" }}>
                    <small className="muted-text">
                      Active uploads: {queueItems.map((q) => `${q.fileName} (${q.state})`).join(", ")}
                    </small>
                  </div>
                )}
              </Card>

              {activeTool === "reimburse" && (
                <Card title="Employee Reimbursement Summary">
                  <form onSubmit={handleGenerateReimbursement} style={{ display: "grid", gap: "10px" }}>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" }}>
                      <input
                        type="text"
                        placeholder="Employee name (optional)"
                        value={reimburseForm.employeeName}
                        onChange={(e) => setReimburseForm((p) => ({ ...p, employeeName: e.target.value }))}
                      />
                      <input
                        type="text"
                        placeholder="Purpose / client trip (optional)"
                        value={reimburseForm.purpose}
                        onChange={(e) => setReimburseForm((p) => ({ ...p, purpose: e.target.value }))}
                      />
                    </div>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: "10px" }}>
                      <input
                        type="date"
                        aria-label="Trip start date"
                        value={reimburseForm.tripStart}
                        onChange={(e) => setReimburseForm((p) => ({ ...p, tripStart: e.target.value }))}
                      />
                      <input
                        type="date"
                        aria-label="Trip end date"
                        value={reimburseForm.tripEnd}
                        onChange={(e) => setReimburseForm((p) => ({ ...p, tripEnd: e.target.value }))}
                      />
                      <input
                        type="number"
                        step="0.01"
                        placeholder="Per-diem limit (INR, optional)"
                        value={reimburseForm.perDiem}
                        onChange={(e) => setReimburseForm((p) => ({ ...p, perDiem: e.target.value }))}
                      />
                    </div>
                    <input
                      type="text"
                      placeholder="Non-reimbursable keywords (comma separated)"
                      value={reimburseForm.nonReimbursableRules}
                      onChange={(e) => setReimburseForm((p) => ({ ...p, nonReimbursableRules: e.target.value }))}
                    />
                    <div>
                      <button type="submit" className="btn-primary" disabled={busyAction === "reimburse"}>
                        {busyAction === "reimburse" ? "Generating..." : "Confirm & Generate XLSX"}
                      </button>
                    </div>
                  </form>

                  {reimbursePreview?.summary && (
                    <div style={{ marginTop: "12px" }}>
                      <p>
                        <strong>Claimable:</strong> {formatInr(reimbursePreview.summary.claimableTotal)} |{" "}
                        <strong>Flagged non-reimbursable:</strong>{" "}
                        {formatInr(reimbursePreview.summary.flaggedTotal)}
                      </p>
                      {reimbursePreview.downloadUrl && (
                        <a className="btn-primary" href={reimbursePreview.downloadUrl} target="_blank" rel="noreferrer">
                          Download Reimbursement XLSX
                        </a>
                      )}
                    </div>
                  )}
                </Card>
              )}

              {activeTool === "split" && (
                <Card title="Roommate / Trip Split">
                  <form onSubmit={handleParseSplit} style={{ display: "flex", gap: "8px", marginBottom: "12px" }}>
                    <input
                      type="text"
                      placeholder='e.g. "split with Rahul and Priya" or "Aman 50, rest equal"'
                      value={splitText}
                      onChange={(e) => setSplitText(e.target.value)}
                      aria-label="Split instruction"
                    />
                    <button type="submit" className="btn-primary" disabled={busyAction === "splitParse"}>
                      {busyAction === "splitParse" ? "Parsing..." : "Preview Split"}
                    </button>
                  </form>

                  {splitDraft && (
                    <div style={{ display: "grid", gap: "10px", marginBottom: "12px" }}>
                      <p>
                        <strong>Participants:</strong> {(splitDraft.participants || []).join(", ")}{" "}
                        <span>({splitDraft.rule?.mode || "equal"})</span>
                      </p>
                      <input
                        type="text"
                        placeholder="Optional UPI ID for shareable link (e.g. name@upi)"
                        value={upiId}
                        onChange={(e) => setUpiId(e.target.value)}
                      />
                      <div>
                        <strong>Exclude bills from split:</strong>
                        <ul style={{ listStyle: "none", padding: 0, margin: "6px 0" }}>
                          {items.map((it) => (
                            <li key={it.receiptId}>
                              <label style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                                <input
                                  type="checkbox"
                                  checked={excludedReceiptIds.includes(it.receiptId)}
                                  onChange={() => toggleExclusion(it.receiptId)}
                                />
                                <span>
                                  {it.vendorName || it.filename || it.receiptId.slice(0, 8)} —{" "}
                                  {formatInr(it.total)}
                                </span>
                              </label>
                            </li>
                          ))}
                        </ul>
                      </div>
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={busyAction === "splitSave"}
                        onClick={handleConfirmSplit}
                      >
                        {busyAction === "splitSave" ? "Saving..." : "Confirm & Save Split"}
                      </button>
                    </div>
                  )}

                  {savedSplit && (
                    <div style={{ borderTop: "1px solid var(--border)", paddingTop: "12px" }}>
                      <p>
                        <strong>Included Total:</strong> {formatInr(savedSplit.includedTotal)}
                      </p>
                      <ul>
                        {(savedSplit.transfers || []).map((t, idx) => (
                          <li key={idx}>
                            {t.from} pays {t.to}: <strong>{formatInr(t.amount)}</strong>
                          </li>
                        ))}
                      </ul>
                      <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
                        <button type="button" className="btn-secondary" onClick={copyShareText}>
                          {copiedNotice || "Copy Summary + UPI"}
                        </button>
                        <a
                          className="btn-secondary"
                          href={`https://wa.me/?text=${encodeURIComponent(shareText)}`}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Share on WhatsApp
                        </a>
                      </div>
                    </div>
                  )}
                </Card>
              )}

              <Card title={`Bills in Batch (${items.length})`}>
                {items.length === 0 ? (
                  <EmptyState
                    title="No bills in this batch yet"
                    description="Drop photos or PDFs above, or forward bills to @ReceiptAgentBot."
                  />
                ) : (
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Vendor / File</th>
                        <th>Date</th>
                        <th style={{ textAlign: "right" }}>Total</th>
                        <th>Status</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((it) => (
                        <tr key={it.receiptId}>
                          <td>{it.vendorName || it.filename || it.receiptId}</td>
                          <td>{it.invoiceDate || "—"}</td>
                          <td style={{ textAlign: "right", fontVariantNumeric: "tabular-nums" }}>
                            {formatInr(it.total)}
                          </td>
                          <td>
                            <StatusBadge tone={badgeToneForItemStatus(it.status)} label={it.status || "UPLOADED"} />
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn-ghost"
                              onClick={() => onOpenReceipt?.(it.receiptId)}
                            >
                              Receipt
                            </button>
                            {it.expenseId && (
                              <button
                                type="button"
                                className="btn-ghost"
                                onClick={() => onOpenReview?.(it.expenseId)}
                              >
                                Review
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>

              <Card title={`Generated Outputs (${outputs.length})`}>
                {outputs.length === 0 ? (
                  <p className="muted-text">No outputs generated for this batch yet.</p>
                ) : (
                  <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: "8px" }}>
                    {outputs.map((out, idx) => (
                      <li
                        key={out.outputId || idx}
                        style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}
                      >
                        <span>
                          <strong>{out.type}</strong> — {out.createdAt || ""}
                        </span>
                        {out.downloadUrl && (
                          <a className="btn-secondary" href={out.downloadUrl} target="_blank" rel="noreferrer">
                            Download
                          </a>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
