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
    err.code = data?.error?.code;
    throw err;
  }
  return data;
}

export async function requestPresignedUpload({ contentType, fileSize, fileName }) {
  return apiFetch("/receipts/presign", {
    method: "POST",
    body: JSON.stringify({ contentType, fileSize, fileName }),
  });
}

export async function listReceipts() {
  return apiFetch("/receipts", { method: "GET" });
}

export async function getReceiptDetail(receiptId) {
  return apiFetch(`/receipts/${encodeURIComponent(receiptId)}`, { method: "GET" });
}

export async function listExpenses({
  status,
  category,
  categorySource,
  vendor,
  missingTaxBreakup = false,
  limit,
  nextToken,
} = {}) {
  const params = new URLSearchParams();
  if (status && status !== "ALL") params.set("status", status);
  if (category && category !== "ALL") params.set("category", category);
  if (categorySource && categorySource !== "ALL") params.set("categorySource", categorySource);
  if (vendor && vendor.trim()) params.set("vendor", vendor.trim());
  if (missingTaxBreakup) params.set("missingTaxBreakup", "true");
  if (limit) params.set("limit", String(limit));
  if (nextToken) params.set("nextToken", nextToken);
  const qs = params.toString();
  return apiFetch(`/expenses${qs ? `?${qs}` : ""}`, { method: "GET" });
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

export function uploadFileToS3(uploadUrl, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", uploadUrl, true);
    xhr.setRequestHeader("Content-Type", file.type);

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && typeof onProgress === "function") {
        const pct = Math.round((event.loaded / event.total) * 100);
        onProgress(pct);
      }
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
      } else {
        reject(new Error(`S3 upload failed with status ${xhr.status}`));
      }
    };

    xhr.onerror = () => reject(new Error("Network error while uploading file to S3."));
    xhr.onabort = () => reject(new Error("Upload was aborted."));
    xhr.send(file);
  });
}
