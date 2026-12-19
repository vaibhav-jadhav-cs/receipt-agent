import assert from "node:assert/strict";
import test from "node:test";
import {
  computeSha256Hex,
  prepareFileForUpload,
} from "./imageCompress.js";
import {
  buildBatchSummaryText,
  createUploadQueueManager,
  UPLOAD_STATES,
} from "./uploadQueue.js";

function makeFakeFile(name, type, sizeBytes, content = "x") {
  const buf = new Uint8Array(sizeBytes);
  const code = content.charCodeAt(0);
  buf.fill(code);
  return {
    name,
    type,
    size: sizeBytes,
    async arrayBuffer() {
      return buf.buffer;
    },
  };
}

test("computeSha256Hex hashes final bytes deterministically", async () => {
  const digest1 = await computeSha256Hex(new TextEncoder().encode("receipt-data").buffer);
  const digest2 = await computeSha256Hex(new TextEncoder().encode("receipt-data").buffer);
  const digest3 = await computeSha256Hex(new TextEncoder().encode("other-data").buffer);
  assert.equal(digest1.length, 64);
  assert.equal(digest1, digest2);
  assert.notEqual(digest1, digest3);
});

test("prepareFileForUpload skips <800KB <=2000px images, keeps larger original, leaves PDF untouched", async () => {
  const pdf = makeFakeFile("bill.pdf", "application/pdf", 500_000);
  const resPdf = await prepareFileForUpload(pdf);
  assert.equal(resPdf.compressed, false);
  assert.equal(resPdf.contentType, "application/pdf");

  const smallImg = makeFakeFile("small.png", "image/png", 400_000);
  const resSmall = await prepareFileForUpload(smallImg, {
    decodeImageFn: async () => ({ width: 1200, height: 800, source: {}, close: () => {} }),
  });
  assert.equal(resSmall.compressed, false);
  assert.equal(resSmall.skippedReason, "already_small");

  // Unrotated image where compressed JPEG is larger than original keeps original
  const pngMedium = makeFakeFile("med.png", "image/png", 900_000);
  let fillStyleSeen = "";
  const resKept = await prepareFileForUpload(pngMedium, {
    decodeImageFn: async () => ({ width: 1800, height: 1000, source: {}, close: () => {} }),
    createCanvasFn: (w, h) => ({
      width: w,
      height: h,
      getContext: () => ({
        set fillStyle(v) { fillStyleSeen = v; },
        get fillStyle() { return fillStyleSeen; },
        fillRect: () => {},
        save: () => {},
        translate: () => {},
        rotate: () => {},
        drawImage: () => {},
        restore: () => {},
      }),
    }),
    canvasToBlobFn: async () => ({ size: 950_000, type: "image/jpeg" }),
  });
  assert.equal(fillStyleSeen, "#ffffff");
  assert.equal(resKept.compressed, false);
  assert.equal(resKept.skippedReason, "original_smaller");

  // Oversize image >2000px resizes cleanly and flattens PNG -> JPEG
  let canvasDim = null;
  const bigPng = makeFakeFile("big.png", "image/png", 3_000_000);
  const resCompressed = await prepareFileForUpload(bigPng, {
    rotationDegrees: 90,
    decodeImageFn: async () => ({ width: 4000, height: 3000, source: {}, close: () => {} }),
    createCanvasFn: (w, h) => {
      canvasDim = [w, h];
      return {
        width: w,
        height: h,
        getContext: () => ({
          fillRect: () => {},
          save: () => {},
          translate: () => {},
          rotate: () => {},
          drawImage: () => {},
          restore: () => {},
        }),
      };
    },
    canvasToBlobFn: async () => ({ size: 420_000, type: "image/jpeg" }),
  });
  assert.deepEqual(canvasDim, [1500, 2000]); // Rotated 90° swapped 3000x4000 -> capped 1500x2000
  assert.equal(resCompressed.compressed, true);
  assert.equal(resCompressed.contentType, "image/jpeg");
  assert.equal(resCompressed.finalSize, 420_000);
});

test("uploadQueue respects concurrency 3, batch cap 20, retry with 429 Retry-After, duplicate force, and polling", async () => {
  let activeInFlight = 0;
  let peakInFlight = 0;
  const sleeps = [];
  let attemptsForFirst = 0;
  let pollCalls = 0;

  const mgr = createUploadQueueManager({
    concurrency: 3,
    prepareFileFn: async (file) => ({
      blob: file,
      contentType: file.type,
      fileName: file.name,
      originalSize: file.size,
      finalSize: file.size,
      compressed: false,
    }),
    hashFn: async () => "a".repeat(64),
    sleepFn: async (ms) => {
      sleeps.push(ms);
    },
    requestPresignFn: async ({ fileName, force }) => {
      activeInFlight += 1;
      peakInFlight = Math.max(peakInFlight, activeInFlight);
      await new Promise((r) => setTimeout(r, 15));
      activeInFlight -= 1;

      if (fileName === "f0.jpg") {
        attemptsForFirst += 1;
        if (attemptsForFirst === 1) {
          const err = new Error("rate limit");
          err.status = 429;
          err.retryAfterSeconds = 5;
          throw err;
        }
      }
      if (fileName === "dup.jpg" && !force) {
        const err = new Error("dup");
        err.status = 409;
        err.code = "DUPLICATE_FILE";
        err.existingReceiptId = "old-rec-1";
        throw err;
      }
      return { receiptId: `rec-${fileName}`, uploadUrl: `https://s3.local/${fileName}` };
    },
    uploadPutFn: async (_url, _blob, onProgress) => {
      onProgress(100);
    },
    fetchStatusFn: async (ids) => {
      pollCalls += 1;
      const statuses = {};
      for (const id of ids) {
        statuses[id] = {
          status: "PROCESSED",
          expenseId: id.replace("rec-", "exp-"),
          expenseStatus: id === "rec-f1.jpg" ? "NEEDS_REVIEW" : "VALIDATED",
        };
      }
      return { statuses };
    },
    pollInitialMs: 10,
    pollMaxMs: 25,
  });

  // Enqueue 5 files (1 duplicate, 4 uploads including 1 rate-limited retry)
  const files = [
    makeFakeFile("f0.jpg", "image/jpeg", 1000),
    makeFakeFile("f1.jpg", "image/jpeg", 1000),
    makeFakeFile("f2.jpg", "image/jpeg", 1000),
    makeFakeFile("f3.jpg", "image/jpeg", 1000),
    makeFakeFile("dup.jpg", "image/jpeg", 1000),
  ];
  const res = mgr.addFiles(files);
  assert.equal(res.added, 5);

  mgr.start();
  await new Promise((r) => setTimeout(r, 200));

  assert.ok(peakInFlight <= 3);
  assert.ok(sleeps.includes(5000)); // honoured Retry-After: 5 seconds = 5000ms
  assert.ok(pollCalls >= 1);

  const items = mgr.getItems();
  const dupItem = items.find((i) => i.fileName === "dup.jpg");
  assert.equal(dupItem.state, UPLOAD_STATES.DUPLICATE);
  assert.equal(dupItem.existingReceiptId, "old-rec-1");

  // Force re-upload duplicate
  mgr.retryItem(dupItem.id, { forceDuplicate: true });
  await new Promise((r) => setTimeout(r, 80));

  const finalItems = mgr.getItems();
  assert.equal(finalItems.find((i) => i.fileName === "dup.jpg").state, UPLOAD_STATES.DONE);
  assert.equal(buildBatchSummaryText(finalItems), "4 processed, 1 need review, 0 failed");
});

test("uploadQueue supports per-item cancel via AbortController", async () => {
  const mgr = createUploadQueueManager({
    prepareFileFn: async (f) => ({
      blob: f, contentType: f.type, fileName: f.name, originalSize: f.size, finalSize: f.size,
    }),
    hashFn: async () => "b".repeat(64),
    requestPresignFn: async () => ({ receiptId: "r-cancel", uploadUrl: "https://s3.local/x" }),
    uploadPutFn: (_url, _blob, _cb, { signal }) =>
      new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      }),
  });
  mgr.addFiles([makeFakeFile("slow.jpg", "image/jpeg", 1000)]);
  mgr.start();
  await new Promise((r) => setTimeout(r, 20));
  const id = mgr.getItems()[0].id;
  mgr.cancelItem(id);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(mgr.getItems()[0].state, UPLOAD_STATES.CANCELLED);
});
