import { fetchAuthSession } from "aws-amplify/auth";
import { AWS_CONFIG } from "../aws-config";

async function getAuthToken() {
  const session = await fetchAuthSession();
  const token = session.tokens?.idToken?.toString();
  if (!token) {
    throw new Error("Not authenticated. Please sign in again.");
  }
  return token;
}

async function apiFetch(path, options = {}) {
  if (!AWS_CONFIG.apiUrl) {
    throw new Error("VITE_API_URL is not configured.");
  }
  const token = await getAuthToken();
  const response = await fetch(`${AWS_CONFIG.apiUrl}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
      ...(options.headers || {}),
    },
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = new Error(data?.error?.message || `Request failed (${response.status})`);
    err.status = response.status;
    err.code = data?.error?.code || data?.code;
    err.retryable = Boolean(data?.error?.retryable);
    err.existingReceiptId = data?.existingReceiptId;
    err.duplicateExpenseIds = data?.error?.duplicateExpenseIds || [];
    const retryRaw = Number(response.headers?.get?.("Retry-After") || 0);
    err.retryAfterSeconds = Number.isFinite(retryRaw) && retryRaw > 0 ? retryRaw : null;
    throw err;
  }
  return data;
}

export async function requestPresignedUpload(
  { contentType, fileSize, fileName, contentHash, force = false },
  { signal } = {}
) {
  return apiFetch("/receipts/presign", {
    method: "POST",
    signal,
    body: JSON.stringify({ contentType, fileSize, fileName, contentHash, force }),
  });
}

export async function listReceipts() {
  return apiFetch("/receipts", { method: "GET" });
}

export async function getReceiptsBatchStatus(ids, { signal } = {}) {
  const clean = (ids || []).slice(0, 20).map((id) => encodeURIComponent(id));
  return apiFetch(`/receipts/status?ids=${clean.join(",")}`, { method: "GET", signal });
}

export async function getReceiptDetail(receiptId) {
  return apiFetch(`/receipts/${encodeURIComponent(receiptId)}`, { method: "GET" });
}

export async function listExpenses({
  q,
  tags,
  type,
  reimbursable,
  status,
  category,
  categorySource,
  documentType,
  paymentMethod,
  refundStatus,
  vendor,
  from,
  to,
  minAmount,
  maxAmount,
  missingTaxBreakup = false,
  limit,
  cursor,
  nextToken,
} = {}) {
  const params = new URLSearchParams();
  if (q && q.trim()) params.set("q", q.trim());
  if (Array.isArray(tags)) {
    for (const t of tags) {
      if (t && String(t).trim()) params.append("tag", String(t).trim());
    }
  }
  if (type && type !== "ALL") params.set("type", type);
  if (reimbursable === true || reimbursable === "true") params.set("reimbursable", "true");
  if (reimbursable === false || reimbursable === "false") params.set("reimbursable", "false");
  if (status && status !== "ALL") params.set("status", status);
  if (category && category !== "ALL") params.set("category", category);
  if (categorySource && categorySource !== "ALL") params.set("categorySource", categorySource);
  if (documentType && documentType !== "ALL") params.set("documentType", documentType);
  if (paymentMethod && paymentMethod !== "ALL") params.set("paymentMethod", paymentMethod);
  if (refundStatus && refundStatus !== "ALL") params.set("refundStatus", refundStatus);
  if (vendor && vendor.trim()) params.set("vendor", vendor.trim());
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  if (minAmount !== undefined && minAmount !== null && String(minAmount).trim() !== "") {
    params.set("minAmount", String(minAmount).trim());
  }
  if (maxAmount !== undefined && maxAmount !== null && String(maxAmount).trim() !== "") {
    params.set("maxAmount", String(maxAmount).trim());
  }
  if (missingTaxBreakup) params.set("missingTaxBreakup", "true");
  if (limit) params.set("limit", String(limit));
  const pageCursor = cursor || nextToken;
  if (pageCursor) params.set("cursor", pageCursor);
  const qs = params.toString();
  return apiFetch(`/expenses${qs ? `?${qs}` : ""}`, { method: "GET" });
}

export async function bulkOrganiseExpenses(payload) {
  return apiFetch("/expenses/bulk", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function listTags() {
  return apiFetch("/tags", { method: "GET" });
}

export async function getExpenseDetail(expenseId) {
  return apiFetch(`/expenses/${encodeURIComponent(expenseId)}`, { method: "GET" });
}

export async function updateExpense(expenseId, payload) {
  return apiFetch(`/expenses/${encodeURIComponent(expenseId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function confirmExpense(expenseId, { force = false, version } = {}) {
  return apiFetch(`/expenses/${encodeURIComponent(expenseId)}/confirm`, {
    method: "POST",
    body: JSON.stringify({ force, ...(version !== undefined ? { version } : {}) }),
  });
}

export async function proposeVoiceEdit(expenseId, { transcript, locale = "en-IN" }) {
  return apiFetch(`/expenses/${encodeURIComponent(expenseId)}/voice-edit`, {
    method: "POST",
    body: JSON.stringify({ transcript, locale }),
  });
}

export async function markRefundPending(expenseId, { status = "PENDING", expectedBy, refundAmount, version } = {}) {
  return apiFetch(`/expenses/${encodeURIComponent(expenseId)}/refund`, {
    method: "POST",
    body: JSON.stringify({
      status,
      ...(expectedBy ? { expectedBy } : {}),
      ...(refundAmount !== undefined && refundAmount !== "" ? { refundAmount } : {}),
      ...(version !== undefined ? { version } : {}),
    }),
  });
}

export async function linkCreditNote(creditId, originalId) {
  return apiFetch(`/expenses/${encodeURIComponent(creditId)}/link`, {
    method: "POST",
    body: JSON.stringify({ originalId }),
  });
}

export async function unlinkCreditNote(creditId) {
  return apiFetch(`/expenses/${encodeURIComponent(creditId)}/unlink`, {
    method: "POST",
  });
}

export async function recategorizeExpenses({ vendorKey, category, dryRun = true }) {
  return apiFetch("/expenses/recategorize", {
    method: "POST",
    body: JSON.stringify({ vendorKey, category, dryRun }),
  });
}

export async function getCategories() {
  return apiFetch("/categories", { method: "GET" });
}

export async function createCategory(name) {
  return apiFetch("/categories", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export async function deleteCategory(name, reassignTo) {
  const qs = reassignTo ? `?reassignTo=${encodeURIComponent(reassignTo)}` : "";
  return apiFetch(`/categories/${encodeURIComponent(name)}${qs}`, {
    method: "DELETE",
  });
}

export async function listRules() {
  return apiFetch("/rules", { method: "GET" });
}

export async function deleteRule(vendorKey) {
  return apiFetch(`/rules/${encodeURIComponent(vendorKey)}`, {
    method: "DELETE",
  });
}

export async function getAnalyticsSummary({ from, to, includeUnreviewed = false } = {}) {
  const params = new URLSearchParams();
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  if (includeUnreviewed) params.set("includeUnreviewed", "true");
  const qs = params.toString();
  return apiFetch(`/analytics/summary${qs ? `?${qs}` : ""}`, { method: "GET" });
}

export async function getAnalyticsGst({ month, fy, includeUnreviewed = false } = {}) {
  const params = new URLSearchParams();
  if (month) params.set("month", month);
  if (fy) params.set("fy", String(fy));
  if (includeUnreviewed) params.set("includeUnreviewed", "true");
  const qs = params.toString();
  return apiFetch(`/analytics/gst${qs ? `?${qs}` : ""}`, { method: "GET" });
}

export async function sendChatMessage({ sessionId, message }) {
  return apiFetch("/chat", {
    method: "POST",
    body: JSON.stringify({ ...(sessionId ? { sessionId } : {}), message }),
  });
}

export async function getChatSession(sessionId) {
  return apiFetch(`/chat/sessions/${encodeURIComponent(sessionId)}`, { method: "GET" });
}

export async function deleteChatSession(sessionId) {
  return apiFetch(`/chat/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
}

export async function getInsights({ includeDismissed = false } = {}) {
  const qs = includeDismissed ? "?includeDismissed=true" : "";
  return apiFetch(`/insights${qs}`, { method: "GET" });
}

export async function refreshInsights() {
  return apiFetch("/insights/refresh", { method: "POST" });
}

export async function dismissInsight(insightId) {
  return apiFetch(`/insights/${encodeURIComponent(insightId)}/dismiss`, {
    method: "POST",
  });
}

export async function getMyPrefs() {
  return apiFetch("/me/prefs", { method: "GET" });
}

export async function updateMyPrefs({ reminderOptIn }) {
  return apiFetch("/me/prefs", {
    method: "PUT",
    body: JSON.stringify({ reminderOptIn: Boolean(reminderOptIn) }),
  });
}

export async function listWarrantyItems({ status, expiringWithinDays, expenseId } = {}) {
  const params = new URLSearchParams();
  if (status && status !== "ALL") params.set("status", status);
  if (expiringWithinDays !== undefined && expiringWithinDays !== null && expiringWithinDays !== "") {
    params.set("expiringWithinDays", String(expiringWithinDays));
  }
  if (expenseId) params.set("expenseId", expenseId);
  const qs = params.toString();
  return apiFetch(`/warranty${qs ? `?${qs}` : ""}`, { method: "GET" });
}

export async function getWarrantySummary() {
  return apiFetch("/warranty/summary", { method: "GET" });
}

export async function getWarrantyItemDetail(warrantyId) {
  return apiFetch(`/warranty/${encodeURIComponent(warrantyId)}`, { method: "GET" });
}

export async function createWarrantyItem({ expenseId, itemDescription, warrantyMonths }) {
  return apiFetch("/warranty", {
    method: "POST",
    body: JSON.stringify({
      expenseId,
      itemDescription,
      ...(warrantyMonths !== "" && warrantyMonths !== null && warrantyMonths !== undefined
        ? { warrantyMonths: Number(warrantyMonths) }
        : {}),
    }),
  });
}

export async function updateWarrantyItem(warrantyId, payload) {
  return apiFetch(`/warranty/${encodeURIComponent(warrantyId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteWarrantyItem(warrantyId) {
  return apiFetch(`/warranty/${encodeURIComponent(warrantyId)}`, { method: "DELETE" });
}

export async function getExportPreview({ from, to, status = "CONFIRMED" } = {}) {
  const params = new URLSearchParams();
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  if (status) params.set("status", status);
  const qs = params.toString();
  return apiFetch(`/exports/preview${qs ? `?${qs}` : ""}`, { method: "GET" });
}

export async function createExport({ format = "xlsx", from, to, status = "CONFIRMED" } = {}) {
  const params = new URLSearchParams();
  params.set("format", format);
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  if (status) params.set("status", status);
  return apiFetch(`/exports?${params.toString()}`, { method: "GET" });
}

export async function getBudgets() {
  return apiFetch("/budgets", { method: "GET" });
}

export async function upsertBudget(budgetKey, { monthlyLimit, currency = "INR", alertAtPercent = 80 }) {
  return apiFetch(`/budgets/${encodeURIComponent(budgetKey)}`, {
    method: "PUT",
    body: JSON.stringify({ monthlyLimit, currency, alertAtPercent }),
  });
}

export async function deleteBudget(budgetKey) {
  return apiFetch(`/budgets/${encodeURIComponent(budgetKey)}`, {
    method: "DELETE",
  });
}

export async function getBudgetStatus({ month } = {}) {
  const qs = month ? `?month=${encodeURIComponent(month)}` : "";
  return apiFetch(`/budgets/status${qs}`, { method: "GET" });
}

export async function getPriceItems({ q = "", limit = 25, cursor = null } = {}) {
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (limit) params.set("limit", String(limit));
  if (cursor) params.set("cursor", cursor);
  const qs = params.toString();
  return apiFetch(`/prices/items${qs ? `?${qs}` : ""}`, { method: "GET" });
}

export async function getPriceItemDetail(itemKey) {
  return apiFetch(`/prices/items/${encodeURIComponent(itemKey)}`, { method: "GET" });
}

export async function patchPriceItem(itemKey, payload) {
  return apiFetch(`/prices/items/${encodeURIComponent(itemKey)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function mergePriceItems({ sourceKeys, targetKey, dryRun = true }) {
  return apiFetch("/prices/items/merge", {
    method: "POST",
    body: JSON.stringify({ sourceKeys, targetKey, dryRun }),
  });
}

export async function sendTestEmail() {
  return apiFetch("/me/prefs/test-email", { method: "POST" });
}

export async function getMonthlyReports() {
  return apiFetch("/reports/monthly", { method: "GET" });
}

export async function getMonthlyReport(month) {
  return apiFetch(`/reports/monthly?month=${encodeURIComponent(month)}`, { method: "GET" });
}

export async function sendMonthlyReportNow(month) {
  const qs = month ? `?month=${encodeURIComponent(month)}` : "";
  return apiFetch(`/reports/monthly/send${qs}`, { method: "POST" });
}

export async function checkChatHealth({ ping = false } = {}) {
  const qs = ping ? "?ping=true" : "";
  return apiFetch(`/chat/health${qs}`, { method: "GET" });
}

export async function listDrafts() {
  return apiFetch("/drafts", { method: "GET" });
}

export async function updateDraft(draftId, fields) {
  return apiFetch(`/drafts/${encodeURIComponent(draftId)}`, {
    method: "PATCH",
    body: JSON.stringify(fields),
  });
}

export async function discardDraft(draftId) {
  return apiFetch(`/drafts/${encodeURIComponent(draftId)}`, {
    method: "DELETE",
  });
}

export async function confirmDraft(draftId, { acknowledgeDuplicate = false } = {}) {
  return apiFetch(`/drafts/${encodeURIComponent(draftId)}/confirm`, {
    method: "POST",
    body: JSON.stringify(acknowledgeDuplicate ? { acknowledgeDuplicate: true } : {}),
  });
}

export async function createAccountantPackJob({ month, from, to, status = "CONFIRMED", includeImages = true } = {}) {
  const payload = { status, includeImages };
  if (month) {
    payload.month = month;
  } else {
    payload.from = from;
    payload.to = to;
  }
  return apiFetch("/exports/accountant-pack", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getExportJobStatus(jobId) {
  return apiFetch(`/jobs/${encodeURIComponent(jobId)}`, { method: "GET" });
}

export async function startDataExportJob() {
  return apiFetch("/me/data-export", { method: "GET" });
}

export async function startDataDeleteJob({ confirm, deleteAccount = true }) {
  return apiFetch("/me/data", {
    method: "DELETE",
    body: JSON.stringify({ confirm, deleteAccount }),
  });
}

export async function getSubscriptions({ status = "" } = {}) {
  const qs = status && status !== "ALL" ? `?status=${encodeURIComponent(status)}` : "";
  return apiFetch(`/subscriptions${qs}`, { method: "GET" });
}

export async function getSubscriptionsSummary() {
  return apiFetch("/subscriptions/summary", { method: "GET" });
}

export async function createSubscription({ displayName, typicalAmount, cadence, nextExpectedDate, currency = "INR" }) {
  return apiFetch("/subscriptions", {
    method: "POST",
    body: JSON.stringify({ displayName, typicalAmount, cadence, nextExpectedDate, currency }),
  });
}

export async function patchSubscription(subscriptionId, payload) {
  return apiFetch(`/subscriptions/${encodeURIComponent(subscriptionId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteSubscription(subscriptionId) {
  return apiFetch(`/subscriptions/${encodeURIComponent(subscriptionId)}`, {
    method: "DELETE",
  });
}

export async function refreshSubscriptions() {
  return apiFetch("/subscriptions/refresh", { method: "POST" });
}

export async function getTelegramStatus() {
  return apiFetch("/me/telegram", { method: "GET" });
}

export async function createTelegramLinkCode() {
  return apiFetch("/me/telegram/link-code", { method: "POST" });
}

export async function disconnectTelegram() {
  return apiFetch("/me/telegram", { method: "DELETE" });
}

export async function getGuidance() {
  return apiFetch("/analytics/guidance", { method: "GET" });
}

export async function snoozeGuidance(category, action = "snooze") {
  return apiFetch("/analytics/guidance/snooze", {
    method: "POST",
    body: JSON.stringify({ category, action }),
  });
}

export async function listBatches() {
  return apiFetch("/batches", { method: "GET" });
}

export async function createBatch(title = "") {
  return apiFetch("/batches", {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

export async function getBatchDetail(batchId) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}`, { method: "GET" });
}

export async function addBatchItems(batchId, receiptIds) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}/items`, {
    method: "POST",
    body: JSON.stringify({ receiptIds }),
  });
}

export async function closeBatch(batchId) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}/close`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function createBatchGstPack(batchId) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}/outputs/gst-pack`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function createBatchReimbursement(batchId, payload = {}) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}/outputs/reimbursement`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function parseBatchSplit(batchId, text) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}/split/parse`, {
    method: "POST",
    body: JSON.stringify({ text }),
  });
}

export async function saveBatchSplit(batchId, payload) {
  return apiFetch(`/batches/${encodeURIComponent(batchId)}/split`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function getAutopilotSettings() {
  return apiFetch("/autopilot/settings", { method: "GET" });
}

export async function updateAutopilotSettings(payload) {
  return apiFetch("/autopilot/settings", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function optInAutopilot(enable = true, accountType = "PERSONAL") {
  return apiFetch("/autopilot/opt-in", {
    method: "POST",
    body: JSON.stringify({ enable, accountType }),
  });
}

export async function getAutopilotActivity() {
  return apiFetch("/autopilot/activity", { method: "GET" });
}

export async function undoAutopilotAction(auditId) {
  return apiFetch(`/autopilot/undo/${encodeURIComponent(auditId)}`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function getAutopilotAttention() {
  return apiFetch("/autopilot/attention", { method: "GET" });
}

export async function bulkAutopilotAttention(expenseIds, action = "confirm") {
  return apiFetch("/autopilot/attention/bulk", {
    method: "POST",
    body: JSON.stringify({ expenseIds, action }),
  });
}

export async function reEvaluateAutopilot(dryRun = true) {
  return apiFetch("/autopilot/re-evaluate", {
    method: "POST",
    body: JSON.stringify({ dryRun }),
  });
}

export async function verifyExpenseGstin(expenseId) {
  return apiFetch(`/autopilot/verify-gstin/${encodeURIComponent(expenseId)}`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function reCheckExpense(expenseId) {
  return apiFetch(`/autopilot/re-check/${encodeURIComponent(expenseId)}`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function getMySetup() {
  return apiFetch("/me/setup", { method: "GET" });
}

export async function updateMySetup(payload) {
  return apiFetch("/me/setup", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function switchAccountType(targetAccountType, confirm = false) {
  return apiFetch("/me/setup/switch-account-type", {
    method: "POST",
    body: JSON.stringify({ targetAccountType, confirm }),
  });
}

export async function dismissSetupCard() {
  return apiFetch("/me/setup/dismiss", {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function uploadFileToS3(uploadUrl, file, onProgress, { signal, contentType } = {}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Upload aborted.", "AbortError"));
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", uploadUrl, true);
    xhr.setRequestHeader("Content-Type", contentType || file.type || "application/octet-stream");

    const onAbort = () => xhr.abort();
    signal?.addEventListener("abort", onAbort, { once: true });
    const cleanup = () => signal?.removeEventListener("abort", onAbort);

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && typeof onProgress === "function") {
        const pct = Math.round((event.loaded / event.total) * 100);
        onProgress(pct);
      }
    };

    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
      } else {
        const err = new Error(`S3 upload failed with status ${xhr.status}`);
        err.status = xhr.status;
        reject(err);
      }
    };

    xhr.onerror = () => {
      cleanup();
      reject(new Error("Network error while uploading file to S3."));
    };
    xhr.onabort = () => {
      cleanup();
      reject(new DOMException("Upload was aborted.", "AbortError"));
    };
    xhr.send(file);
  });
}
