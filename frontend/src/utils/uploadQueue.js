/**
 * Plain Upload Queue Manager module (decoupled from React components).
 * Handles batch limits (20), concurrency (3), retries with jitter + Retry-After,
 * cancellation via AbortController, SHA-256 duplicate checks, and exponential-backoff status polling.
 */

import { computeSha256Hex, MAX_UPLOAD_BYTES, prepareFileForUpload } from "./imageCompress.js";

export const MAX_BATCH_FILES = 20;
export const UPLOAD_CONCURRENCY = 3;
export const MAX_UPLOAD_RETRIES = 3;
export const POLL_INITIAL_MS = 2000;
export const POLL_MAX_MS = 10000;

export const UPLOAD_STATES = {
  QUEUED: "QUEUED",
  COMPRESSING: "COMPRESSING",
  HASHING: "HASHING",
  REQUESTING_URL: "REQUESTING_URL",
  UPLOADING: "UPLOADING",
  UPLOADED: "UPLOADED",
  PROCESSING: "PROCESSING",
  DONE: "DONE",
  FAILED: "FAILED",
  DUPLICATE: "DUPLICATE",
  CANCELLED: "CANCELLED",
};

const ACTIVE_UPLOAD_STATES = new Set([
  UPLOAD_STATES.QUEUED,
  UPLOAD_STATES.COMPRESSING,
  UPLOAD_STATES.HASHING,
  UPLOAD_STATES.REQUESTING_URL,
  UPLOAD_STATES.UPLOADING,
]);

const TERMINAL_STATES = new Set([
  UPLOAD_STATES.DONE,
  UPLOAD_STATES.FAILED,
  UPLOAD_STATES.DUPLICATE,
  UPLOAD_STATES.CANCELLED,
]);

function defaultSleep(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      cleanup();
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      cleanup();
      reject(new DOMException("Aborted", "AbortError"));
    };
    const cleanup = () => signal?.removeEventListener("abort", onAbort);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function isAbortError(err) {
  return err?.name === "AbortError";
}

function isRetryableUploadError(err) {
  if (isAbortError(err)) return false;
  if (err?.status === 409 || err?.code === "DUPLICATE_FILE") return false;
  if (err?.status === 429 || err?.status >= 500) return true;
  if (err?.status >= 400 && err?.status < 500) return false;
  return true; // Network errors / timeouts
}

export function buildBatchSummaryText(items) {
  let processed = 0;
  let needReview = 0;
  let failed = 0;
  for (const item of items) {
    if (item.state === UPLOAD_STATES.DONE) {
      if (item.outcome === "NEEDS_REVIEW") needReview += 1;
      else processed += 1;
    } else if (item.state === UPLOAD_STATES.FAILED) {
      failed += 1;
    }
  }
  return `${processed} processed, ${needReview} need review, ${failed} failed`;
}

export function createUploadQueueManager({
  requestPresignFn,
  uploadPutFn,
  fetchStatusFn,
  prepareFileFn = prepareFileForUpload,
  hashFn = computeSha256Hex,
  sleepFn = defaultSleep,
  randomFn = Math.random,
  concurrency = UPLOAD_CONCURRENCY,
  maxRetries = MAX_UPLOAD_RETRIES,
  pollInitialMs = POLL_INITIAL_MS,
  pollMaxMs = POLL_MAX_MS,
  onChange = () => {},
  onBatchComplete = () => {},
} = {}) {
  let seq = 0;
  const items = [];
  const controllers = new Map();
  let started = false;
  let runningCount = 0;
  let polling = false;

  function snapshot() {
    return items.map((it) => ({ ...it }));
  }

  function emit() {
    onChange(snapshot());
  }

  function hasActiveUploads() {
    return items.some((it) => ACTIVE_UPLOAD_STATES.has(it.state));
  }

  function addFiles(fileList, rotations = {}) {
    const incoming = Array.from(fileList || []);
    const remainingSlots = Math.max(0, MAX_BATCH_FILES - items.length);
    const accepted = incoming.slice(0, remainingSlots);
    const rejectedCount = Math.max(0, incoming.length - accepted.length);

    for (const file of accepted) {
      seq += 1;
      const id = `q-${seq}-${Date.now()}`;
      const rotation = Number(rotations[file.name] || 0);
      items.push({
        id,
        file,
        fileName: file.name || `receipt-${seq}`,
        originalSize: file.size || 0,
        finalSize: file.size || 0,
        rotationDegrees: rotation,
        progress: 0,
        state: UPLOAD_STATES.QUEUED,
        outcome: null,
        receiptId: null,
        expenseId: null,
        existingReceiptId: null,
        contentHash: null,
        prepared: null,
        error: "",
        compressed: false,
        forceDuplicate: false,
      });
    }
    emit();
    if (started) pump();
    return { added: accepted.length, rejectedOverflow: rejectedCount };
  }

  function rotateItem(id, deltaDegrees) {
    const item = items.find((x) => x.id === id);
    if (!item || item.state !== UPLOAD_STATES.QUEUED) return;
    item.rotationDegrees = (((item.rotationDegrees + deltaDegrees) % 360) + 360) % 360;
    item.prepared = null;
    item.contentHash = null;
    emit();
  }

  function removeItem(id) {
    cancelItem(id);
    const idx = items.findIndex((x) => x.id === id);
    if (idx >= 0) {
      items.splice(idx, 1);
      emit();
    }
  }

  function cancelItem(id) {
    const ctrl = controllers.get(id);
    if (ctrl) ctrl.abort();
    const item = items.find((x) => x.id === id);
    if (item && ACTIVE_UPLOAD_STATES.has(item.state)) {
      item.state = UPLOAD_STATES.CANCELLED;
      item.error = "Upload cancelled.";
      emit();
    }
  }

  function cancelAll() {
    for (const item of items) {
      if (ACTIVE_UPLOAD_STATES.has(item.state)) {
        const ctrl = controllers.get(item.id);
        if (ctrl) ctrl.abort();
        item.state = UPLOAD_STATES.CANCELLED;
        item.error = "Upload cancelled.";
      }
    }
    emit();
  }

  function retryItem(id, { forceDuplicate = false } = {}) {
    const item = items.find((x) => x.id === id);
    if (!item) return;
    if (forceDuplicate) item.forceDuplicate = true;
    item.state = UPLOAD_STATES.QUEUED;
    item.error = "";
    item.progress = 0;
    item.outcome = null;
    emit();
    if (started) pump();
  }

  async function processOne(item) {
    const ctrl = new AbortController();
    controllers.set(item.id, ctrl);

    try {
      let prepared = item.prepared;
      if (!prepared) {
        item.state = UPLOAD_STATES.COMPRESSING;
        emit();
        prepared = await prepareFileFn(item.file, {
          rotationDegrees: item.rotationDegrees,
        });
        if (ctrl.signal.aborted) throw new DOMException("Aborted", "AbortError");
        if (prepared.finalSize > MAX_UPLOAD_BYTES) {
          throw new Error("File exceeds the 10 MB upload limit.");
        }
        item.prepared = prepared;
        item.originalSize = prepared.originalSize;
        item.finalSize = prepared.finalSize;
        item.compressed = Boolean(prepared.compressed);
        item.fileName = prepared.fileName || item.fileName;
      }

      if (!item.contentHash) {
        item.state = UPLOAD_STATES.HASHING;
        emit();
        item.contentHash = await hashFn(prepared.blob);
        if (ctrl.signal.aborted) throw new DOMException("Aborted", "AbortError");
      }

      let lastErr = null;
      for (let attempt = 1; attempt <= maxRetries; attempt += 1) {
        try {
          item.state = UPLOAD_STATES.REQUESTING_URL;
          item.error = "";
          emit();

          const presign = await requestPresignFn(
            {
              contentType: prepared.contentType,
              fileSize: prepared.finalSize,
              fileName: prepared.fileName,
              contentHash: item.contentHash,
              force: Boolean(item.forceDuplicate),
            },
            { signal: ctrl.signal }
          );

          item.receiptId = presign.receiptId;
          item.state = UPLOAD_STATES.UPLOADING;
          item.progress = 0;
          emit();

          await uploadPutFn(
            presign.uploadUrl,
            prepared.blob,
            (pct) => {
              item.progress = pct;
              emit();
            },
            {
              signal: ctrl.signal,
              contentType: prepared.contentType,
            }
          );

          item.progress = 100;
          item.state = UPLOAD_STATES.UPLOADED;
          emit();
          schedulePolling();
          return;
        } catch (err) {
          if (isAbortError(err) || ctrl.signal.aborted) {
            item.state = UPLOAD_STATES.CANCELLED;
            item.error = "Upload cancelled.";
            emit();
            return;
          }
          if (err?.status === 409 || err?.code === "DUPLICATE_FILE") {
            item.state = UPLOAD_STATES.DUPLICATE;
            item.existingReceiptId = err.existingReceiptId || null;
            item.error = "Already uploaded.";
            emit();
            return;
          }
          lastErr = err;
          if (!isRetryableUploadError(err) || attempt >= maxRetries) {
            break;
          }
          const retryAfterMs =
            err?.status === 429 && err?.retryAfterSeconds
              ? err.retryAfterSeconds * 1000
              : null;
          const baseDelay = 500 * Math.pow(2, attempt - 1);
          const jitter = Math.round(randomFn() * 400);
          const waitMs = retryAfterMs !== null ? retryAfterMs : baseDelay + jitter;
          await sleepFn(waitMs, ctrl.signal);
        }
      }

      item.state = UPLOAD_STATES.FAILED;
      item.error = lastErr?.message || "Upload failed.";
      emit();
    } catch (err) {
      if (isAbortError(err) || ctrl.signal.aborted) {
        item.state = UPLOAD_STATES.CANCELLED;
        item.error = "Upload cancelled.";
      } else {
        item.state = UPLOAD_STATES.FAILED;
        item.error = err?.message || "Preparation failed.";
      }
      emit();
    } finally {
      controllers.delete(item.id);
    }
  }

  function pump() {
    while (runningCount < concurrency) {
      const next = items.find((x) => x.state === UPLOAD_STATES.QUEUED);
      if (!next) break;
      runningCount += 1;
      processOne(next).finally(() => {
        runningCount -= 1;
        pump();
      });
    }
  }

  async function schedulePolling() {
    if (polling || !fetchStatusFn) return;
    polling = true;
    let delayMs = pollInitialMs;
    try {
      while (true) {
        const pending = items.filter(
          (x) =>
            x.receiptId &&
            (x.state === UPLOAD_STATES.UPLOADED || x.state === UPLOAD_STATES.PROCESSING)
        );
        if (pending.length === 0) break;

        await sleepFn(delayMs);
        const ids = pending.map((x) => x.receiptId).slice(0, MAX_BATCH_FILES);
        try {
          const res = await fetchStatusFn(ids);
          const map = res?.statuses || {};
          let changed = false;
          for (const item of pending) {
            const st = map[item.receiptId];
            if (!st || st.status === "not_found") continue;
            if (st.expenseId) item.expenseId = st.expenseId;

            if (st.status === "PROCESSING" || st.status === "EXTRACTED" || st.status === "UPLOADED") {
              const target =
                st.status === "UPLOADED" ? UPLOAD_STATES.UPLOADED : UPLOAD_STATES.PROCESSING;
              if (item.state !== target) {
                item.state = target;
                changed = true;
              }
            } else if (st.status === "PROCESSED") {
              item.state = UPLOAD_STATES.DONE;
              item.outcome = st.expenseStatus === "NEEDS_REVIEW" ? "NEEDS_REVIEW" : "PROCESSED";
              changed = true;
            } else if (st.status === "FAILED") {
              item.state = UPLOAD_STATES.FAILED;
              item.error = st.errorMessage || st.errorCode || "Processing failed.";
              changed = true;
            }
          }
          if (changed) emit();
        } catch {
          // Transient poll errors are tolerated cleanly until next backoff cycle.
        }
        delayMs = Math.min(pollMaxMs, Math.round(delayMs * 1.5));
      }

      if (items.length > 0 && items.every((x) => TERMINAL_STATES.has(x.state))) {
        onBatchComplete({
          summaryText: buildBatchSummaryText(items),
          items: snapshot(),
        });
      }
    } finally {
      polling = false;
    }
  }

  function start() {
    started = true;
    pump();
  }

  return {
    addFiles,
    rotateItem,
    removeItem,
    cancelItem,
    cancelAll,
    retryItem,
    start,
    getItems: snapshot,
    hasActiveUploads,
    schedulePolling,
  };
}
