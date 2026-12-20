import { useCallback, useEffect, useMemo, useState } from "react";
import {
  bulkOrganiseExpenses,
  confirmDraft,
  discardDraft,
  getCategories,
  getExpenseDetail,
  listDrafts,
  listExpenses,
  listTags,
  recategorizeExpenses,
  updateExpense,
} from "../api/client";
import CategoryBadge from "../components/CategoryBadge";
import FilterDrawer from "../components/FilterDrawer";
import RecategorizeDialog from "../components/RecategorizeDialog";
import ShopAvatar from "../components/ShopAvatar";
import SpeakToFix from "../components/SpeakToFix";
import { formatDraftExpiryCountdown } from "../utils/chatDrafts";
import { formatInrIndian } from "../utils/autopilotUi";

const STATUS_OPTIONS = ["ALL", "NEEDS_REVIEW", "VALIDATED", "CONFIRMED"];
const TYPE_OPTIONS = ["ALL", "BUSINESS", "PERSONAL", "UNSET"];
const REIMB_OPTIONS = [
  { value: "ALL", label: "All" },
  { value: "true", label: "Reimbursable only" },
  { value: "false", label: "Non-reimbursable" },
];
const SOURCE_OPTIONS = ["ALL", "RULE", "AGENT", "USER"];
const DOC_TYPE_OPTIONS = ["ALL", "INVOICE", "CREDIT_NOTE", "RETURN", "OTHER"];
const PAYMENT_METHOD_OPTIONS = ["ALL", "UPI", "CARD", "NETBANKING", "WALLET", "CASH", "UNKNOWN"];
const REFUND_STATUS_OPTIONS = ["ALL", "NONE", "PENDING", "PARTIAL", "REFUNDED", "REJECTED"];

function readFiltersFromUrl() {
  if (typeof window === "undefined") return {};
  const params = new URLSearchParams(window.location.search);
  return {
    q: params.get("q") || "",
    tags: params.getAll("tag").filter(Boolean),
    type: params.get("type") || "ALL",
    reimbursable: params.get("reimbursable") || "ALL",
    status: params.get("status") || "ALL",
    category: params.get("category") || "ALL",
    source: params.get("categorySource") || "ALL",
    documentType: params.get("documentType") || "ALL",
    paymentMethod: params.get("paymentMethod") || "ALL",
    refundStatus: params.get("refundStatus") || "ALL",
    vendor: params.get("vendor") || "",
    from: params.get("from") || "",
    to: params.get("to") || "",
    minAmount: params.get("minAmount") || "",
    maxAmount: params.get("maxAmount") || "",
    missingTaxBreakup: params.get("missingTaxBreakup") === "true",
  };
}

function sumTotalsByCurrency(expenses) {
  const buckets = new Map();
  for (const exp of expenses) {
    if (exp.total === null || exp.total === undefined || exp.total === "") {
      continue;
    }
    const raw = String(exp.total).trim();
    const match = raw.match(/^(-?)(\d+)(?:\.(\d+))?$/);
    if (!match) continue;
    const sign = match[1] === "-" ? -1n : 1n;
    const whole = BigInt(match[2]);
    const fracPadded = (match[3] || "").slice(0, 2).padEnd(2, "0");
    const minor = sign * (whole * 100n + BigInt(fracPadded));
    const currency = exp.currency || "INR";
    buckets.set(currency, (buckets.get(currency) || 0n) + minor);
  }

  return Array.from(buckets.entries()).map(([currency, totalMinor]) => {
    const absMinor = totalMinor < 0n ? -totalMinor : totalMinor;
    const whole = absMinor / 100n;
    const frac = String(absMinor % 100n).padStart(2, "0");
    const prefix = totalMinor < 0n ? "-" : "";
    return `${currency} ${prefix}${whole}.${frac}`;
  });
}

function TypeBadge({ type }) {
  if (type === "BUSINESS") {
    return <span className="type-badge type-business">BUSINESS</span>;
  }
  if (type === "PERSONAL") {
    return <span className="type-badge type-personal">PERSONAL</span>;
  }
  return <span className="type-badge type-unset">Unset</span>;
}

export default function Expenses({
  onSelectReceipt,
  onOpenReview,
  onCountsChange,
  initialFilter,
}) {
  const urlInit = useMemo(() => readFiltersFromUrl(), []);

  const [searchInput, setSearchInput] = useState(initialFilter?.q ?? urlInit.q ?? "");
  const [debouncedQ, setDebouncedQ] = useState(initialFilter?.q ?? urlInit.q ?? "");
  const [tagsFilter, setTagsFilter] = useState(initialFilter?.tags ?? urlInit.tags ?? []);
  const [tagInputFilter, setTagInputFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState(initialFilter?.type || urlInit.type || "ALL");
  const [reimbFilter, setReimbFilter] = useState(
    initialFilter?.reimbursable || urlInit.reimbursable || "ALL"
  );
  const [statusFilter, setStatusFilter] = useState(initialFilter?.status || urlInit.status || "ALL");
  const [categoryFilter, setCategoryFilter] = useState(
    initialFilter?.category || urlInit.category || "ALL"
  );
  const [sourceFilter, setSourceFilter] = useState(urlInit.source || "ALL");
  const [docTypeFilter, setDocTypeFilter] = useState(
    initialFilter?.documentType || urlInit.documentType || "ALL"
  );
  const [paymentMethodFilter, setPaymentMethodFilter] = useState(
    initialFilter?.paymentMethod || urlInit.paymentMethod || "ALL"
  );
  const [refundStatusFilter, setRefundStatusFilter] = useState(
    initialFilter?.refundStatus || urlInit.refundStatus || "ALL"
  );
  const [vendorFilter, setVendorFilter] = useState(initialFilter?.vendor ?? urlInit.vendor ?? "");
  const [fromDate, setFromDate] = useState(initialFilter?.from || urlInit.from || "");
  const [toDate, setToDate] = useState(initialFilter?.to || urlInit.to || "");
  const [minAmount, setMinAmount] = useState(urlInit.minAmount || "");
  const [maxAmount, setMaxAmount] = useState(urlInit.maxAmount || "");
  const [missingTaxBreakup, setMissingTaxBreakup] = useState(
    Boolean(initialFilter?.missingTaxBreakup ?? urlInit.missingTaxBreakup)
  );

  const [expenses, setExpenses] = useState([]);
  const [totalMatches, setTotalMatches] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);
  const [truncated, setTruncated] = useState(false);
  const [truncatedMsg, setTruncatedMsg] = useState("");
  const [categories, setCategories] = useState([]);
  const [availableTags, setAvailableTags] = useState([]);
  const [drafts, setDrafts] = useState([]);
  const [showDraftsView, setShowDraftsView] = useState(false);
  const [draftBusyId, setDraftBusyId] = useState("");
  const [draftDupMap, setDraftDupMap] = useState({});
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [savingId, setSavingId] = useState("");
  const [filterDrawerOpen, setFilterDrawerOpen] = useState(false);

  // Selection & bulk bar state
  const [selectedIds, setSelectedIds] = useState([]);
  const [bulkAddTag, setBulkAddTag] = useState("");
  const [bulkRemoveTag, setBulkRemoveTag] = useState("");
  const [bulkType, setBulkType] = useState("");
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkSummary, setBulkSummary] = useState(null);

  // Organise drawer/modal state
  const [organiseTarget, setOrganiseTarget] = useState(null);
  const [orgTags, setOrgTags] = useState([]);
  const [orgTagInput, setOrgTagInput] = useState("");
  const [orgNotes, setOrgNotes] = useState("");
  const [orgType, setOrgType] = useState("");
  const [orgClientProject, setOrgClientProject] = useState("");
  const [orgReimbursable, setOrgReimbursable] = useState(false);
  const [orgSaving, setOrgSaving] = useState(false);

  const [recatPrompt, setRecatPrompt] = useState(null);
  const [recatBusy, setRecatBusy] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  // Debounce search query input (300ms)
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQ(searchInput);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  // Apply external initialFilter navigation from Dashboard/Export
  useEffect(() => {
    if (!initialFilter) return;
    setCategoryFilter(initialFilter.category || "ALL");
    setVendorFilter(initialFilter.vendor || "");
    setStatusFilter(initialFilter.status || "ALL");
    setTypeFilter(initialFilter.type || "ALL");
    setTagsFilter(Array.isArray(initialFilter.tags) ? initialFilter.tags : []);
    setReimbFilter(initialFilter.reimbursable || "ALL");
    setFromDate(initialFilter.from || "");
    setToDate(initialFilter.to || "");
    setSearchInput(initialFilter.q || "");
    setDebouncedQ(initialFilter.q || "");
    setSourceFilter("ALL");
    setDocTypeFilter(initialFilter.documentType || "ALL");
    setPaymentMethodFilter(initialFilter.paymentMethod || "ALL");
    setRefundStatusFilter(initialFilter.refundStatus || "ALL");
    setMissingTaxBreakup(Boolean(initialFilter.missingTaxBreakup));
  }, [initialFilter]);

  // Sync active filters to URL query params so view is bookmarkable
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams();
    params.set("page", "expenses");
    if (debouncedQ.trim()) params.set("q", debouncedQ.trim());
    for (const t of tagsFilter) params.append("tag", t);
    if (typeFilter && typeFilter !== "ALL") params.set("type", typeFilter);
    if (reimbFilter && reimbFilter !== "ALL") params.set("reimbursable", reimbFilter);
    if (statusFilter && statusFilter !== "ALL") params.set("status", statusFilter);
    if (categoryFilter && categoryFilter !== "ALL") params.set("category", categoryFilter);
    if (sourceFilter && sourceFilter !== "ALL") params.set("categorySource", sourceFilter);
    if (docTypeFilter && docTypeFilter !== "ALL") params.set("documentType", docTypeFilter);
    if (paymentMethodFilter && paymentMethodFilter !== "ALL") params.set("paymentMethod", paymentMethodFilter);
    if (refundStatusFilter && refundStatusFilter !== "ALL") params.set("refundStatus", refundStatusFilter);
    if (vendorFilter.trim()) params.set("vendor", vendorFilter.trim());
    if (fromDate) params.set("from", fromDate);
    if (toDate) params.set("to", toDate);
    if (minAmount.trim()) params.set("minAmount", minAmount.trim());
    if (maxAmount.trim()) params.set("maxAmount", maxAmount.trim());
    if (missingTaxBreakup) params.set("missingTaxBreakup", "true");
    window.history.replaceState(null, "", `?${params.toString()}`);
  }, [
    debouncedQ,
    tagsFilter,
    typeFilter,
    reimbFilter,
    statusFilter,
    categoryFilter,
    sourceFilter,
    docTypeFilter,
    paymentMethodFilter,
    refundStatusFilter,
    vendorFilter,
    fromDate,
    toDate,
    minAmount,
    maxAmount,
    missingTaxBreakup,
  ]);

  const refreshMetadata = useCallback(async () => {
    try {
      const [catRes, tagRes, draftRes] = await Promise.all([
        getCategories(),
        listTags(),
        listDrafts().catch(() => ({ drafts: [] })),
      ]);
      setCategories(catRes.categories || []);
      setAvailableTags(tagRes.tags || []);
      setDrafts(draftRes?.drafts || []);
    } catch {
      // Non-fatal metadata fetch failure.
    }
  }, []);

  const buildQueryOpts = useCallback(
    (cursorVal = null) => ({
      q: debouncedQ,
      tags: tagsFilter,
      type: typeFilter,
      reimbursable: reimbFilter,
      status: statusFilter,
      category: categoryFilter,
      categorySource: sourceFilter,
      documentType: docTypeFilter,
      paymentMethod: paymentMethodFilter,
      refundStatus: refundStatusFilter,
      vendor: vendorFilter,
      from: fromDate,
      to: toDate,
      minAmount,
      maxAmount,
      missingTaxBreakup,
      limit: 25,
      ...(cursorVal ? { cursor: cursorVal } : {}),
    }),
    [
      debouncedQ,
      tagsFilter,
      typeFilter,
      reimbFilter,
      statusFilter,
      categoryFilter,
      sourceFilter,
      docTypeFilter,
      paymentMethodFilter,
      refundStatusFilter,
      vendorFilter,
      fromDate,
      toDate,
      minAmount,
      maxAmount,
      missingTaxBreakup,
    ]
  );

  const fetchExpenses = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [data] = await Promise.all([listExpenses(buildQueryOpts()), refreshMetadata()]);
      setExpenses(data.expenses || []);
      setTotalMatches(data.total ?? (data.expenses || []).length);
      setNextCursor(data.cursor || data.nextToken || null);
      setTruncated(Boolean(data.truncated));
      setTruncatedMsg(data.truncatedMessage || "");
      setSelectedIds([]);
      if (typeof onCountsChange === "function" && data.counts) {
        onCountsChange(data.counts);
      }
    } catch (err) {
      setError(err.message || "Failed to load expenses.");
    } finally {
      setLoading(false);
    }
  }, [buildQueryOpts, refreshMetadata, onCountsChange]);

  useEffect(() => {
    fetchExpenses();
  }, [fetchExpenses]);

  async function handleLoadMore() {
    if (!nextCursor) return;
    setLoadingMore(true);
    setError("");
    try {
      const data = await listExpenses(buildQueryOpts(nextCursor));
      setExpenses((prev) => [...prev, ...(data.expenses || [])]);
      setNextCursor(data.cursor || data.nextToken || null);
    } catch (err) {
      setError(err.message || "Failed to load more expenses.");
    } finally {
      setLoadingMore(false);
    }
  }

  function clearAllFilters() {
    setSearchInput("");
    setDebouncedQ("");
    setTagsFilter([]);
    setTagInputFilter("");
    setTypeFilter("ALL");
    setReimbFilter("ALL");
    setStatusFilter("ALL");
    setCategoryFilter("ALL");
    setSourceFilter("ALL");
    setDocTypeFilter("ALL");
    setPaymentMethodFilter("ALL");
    setRefundStatusFilter("ALL");
    setVendorFilter("");
    setFromDate("");
    setToDate("");
    setMinAmount("");
    setMaxAmount("");
    setMissingTaxBreakup(false);
  }

  function addTagToFilter(raw) {
    const t = raw.trim().toLowerCase();
    if (!t) return;
    setTagsFilter((prev) => (prev.includes(t) ? prev : [...prev, t]));
    setTagInputFilter("");
  }

  const activeFilterChips = useMemo(() => {
    const chips = [];
    if (debouncedQ.trim()) {
      chips.push({ key: "q", label: `Search: ${debouncedQ.trim()}`, clear: () => { setSearchInput(""); setDebouncedQ(""); } });
    }
    for (const t of tagsFilter) {
      chips.push({
        key: `tag-${t}`,
        label: `Tag: ${t}`,
        clear: () => setTagsFilter((prev) => prev.filter((x) => x !== t)),
      });
    }
    if (typeFilter !== "ALL") {
      chips.push({ key: "type", label: `Type: ${typeFilter}`, clear: () => setTypeFilter("ALL") });
    }
    if (reimbFilter !== "ALL") {
      chips.push({
        key: "reimb",
        label: reimbFilter === "true" ? "Reimbursable: Yes" : "Reimbursable: No",
        clear: () => setReimbFilter("ALL"),
      });
    }
    if (statusFilter !== "ALL") {
      chips.push({ key: "status", label: `Status: ${statusFilter}`, clear: () => setStatusFilter("ALL") });
    }
    if (categoryFilter !== "ALL") {
      chips.push({
        key: "cat",
        label: `Category: ${categoryFilter === "__UNCATEGORISED__" ? "Uncategorised" : categoryFilter}`,
        clear: () => setCategoryFilter("ALL"),
      });
    }
    if (sourceFilter !== "ALL") {
      chips.push({ key: "src", label: `Source: ${sourceFilter}`, clear: () => setSourceFilter("ALL") });
    }
    if (vendorFilter.trim()) {
      chips.push({ key: "vendor", label: `Vendor: ${vendorFilter.trim()}`, clear: () => setVendorFilter("") });
    }
    if (fromDate || toDate) {
      chips.push({
        key: "date",
        label: `Date: ${fromDate || "..."} to ${toDate || "..."}`,
        clear: () => { setFromDate(""); setToDate(""); },
      });
    }
    if (minAmount.trim() || maxAmount.trim()) {
      chips.push({
        key: "amt",
        label: `Amount: ${minAmount || "0"} - ${maxAmount || "any"}`,
        clear: () => { setMinAmount(""); setMaxAmount(""); },
      });
    }
    if (missingTaxBreakup) {
      chips.push({
        key: "missingTax",
        label: "GST breakup missing",
        clear: () => setMissingTaxBreakup(false),
      });
    }
    return chips;
  }, [
    debouncedQ,
    tagsFilter,
    typeFilter,
    reimbFilter,
    statusFilter,
    categoryFilter,
    sourceFilter,
    vendorFilter,
    fromDate,
    toDate,
    minAmount,
    maxAmount,
    missingTaxBreakup,
  ]);

  const totalSummaries = useMemo(() => sumTotalsByCurrency(expenses), [expenses]);

  function toggleRowSelect(eid) {
    setSelectedIds((prev) =>
      prev.includes(eid) ? prev.filter((x) => x !== eid) : prev.length < 50 ? [...prev, eid] : prev
    );
  }

  function toggleSelectAll() {
    if (selectedIds.length === Math.min(50, expenses.length) && expenses.length > 0) {
      setSelectedIds([]);
    } else {
      setSelectedIds(expenses.slice(0, 50).map((e) => e.expenseId));
    }
  }

  async function runBulkAction(payload) {
    if (selectedIds.length === 0) return;
    setBulkBusy(true);
    setError("");
    setBulkSummary(null);
    try {
      const res = await bulkOrganiseExpenses({ ids: selectedIds, ...payload });
      setBulkSummary(res);
      setBulkAddTag("");
      setBulkRemoveTag("");
      await fetchExpenses();
    } catch (err) {
      setError(err.message || "Bulk update failed.");
    } finally {
      setBulkBusy(false);
    }
  }

  function openOrganisePanel(exp) {
    setOrganiseTarget(exp);
    setOrgTags(Array.isArray(exp.tags) ? [...exp.tags] : []);
    setOrgTagInput("");
    setOrgNotes(exp.notes || "");
    setOrgType(exp.expenseType || "");
    setOrgClientProject(exp.clientProject || "");
    setOrgReimbursable(Boolean(exp.reimbursable));
    setError("");
    setInfo("");
  }

  function addDraftTag() {
    const cleaned = orgTagInput.trim().toLowerCase().replace(/\s+/g, " ");
    if (!cleaned) return;
    if (cleaned.length > 30) {
      setError("Each tag must be at most 30 characters.");
      return;
    }
    if (orgTags.includes(cleaned)) {
      setOrgTagInput("");
      return;
    }
    if (orgTags.length >= 10) {
      setError("At most 10 tags per expense.");
      return;
    }
    setOrgTags((prev) => [...prev, cleaned]);
    setOrgTagInput("");
    setError("");
  }

  async function handleSaveOrganise(event) {
    event.preventDefault();
    if (!organiseTarget) return;
    if (orgNotes.length > 500) {
      setError("Notes must be 500 characters or fewer.");
      return;
    }
    setOrgSaving(true);
    setError("");
    try {
      const res = await updateExpense(organiseTarget.expenseId, {
        version: organiseTarget.version || 1,
        tags: orgTags,
        notes: orgNotes.trim() || null,
        expenseType: orgType || null,
        clientProject: orgClientProject.trim() || null,
        reimbursable: orgReimbursable,
      });
      const updated = res.expense;
      setExpenses((prev) =>
        prev.map((item) => (item.expenseId === updated.expenseId ? updated : item))
      );
      setOrganiseTarget(null);
      setInfo(`Updated organisation fields for ${updated.vendorName || updated.expenseId}.`);
      await refreshMetadata();
    } catch (err) {
      if (err.status === 409) {
        setError("Conflict (409): Expense changed elsewhere. Reloading list.");
        setOrganiseTarget(null);
        await fetchExpenses();
      } else {
        setError(err.message || "Failed to save organisation fields.");
      }
    } finally {
      setOrgSaving(false);
    }
  }

  async function handleInlineCategoryChange(expense, newCategory) {
    if (!newCategory || newCategory === expense.category) return;
    setSavingId(expense.expenseId);
    setError("");
    setInfo("");
    try {
      const res = await updateExpense(expense.expenseId, {
        version: expense.version || 1,
        category: newCategory,
      });
      const updated = res.expense;
      setExpenses((prev) =>
        prev.map((item) => (item.expenseId === expense.expenseId ? updated : item))
      );
      if (typeof onCountsChange === "function") {
        const refreshed = await listExpenses({ status: "NEEDS_REVIEW", limit: 1 });
        if (refreshed.counts) onCountsChange(refreshed.counts);
      }
      if (updated.vendorKey) {
        const dry = await recategorizeExpenses({
          vendorKey: updated.vendorKey,
          category: newCategory,
          dryRun: true,
        });
        if (dry.count > 0) {
          setRecatPrompt({
            vendorKey: updated.vendorKey,
            vendorLabel: updated.vendorName || updated.vendorKey,
            category: newCategory,
            count: dry.count,
            examples: dry.examples || [],
          });
        }
      }
    } catch (err) {
      setError(
        err.status === 409
          ? "Conflict (409): Expense changed elsewhere. Refreshing list."
          : err.message || "Failed to update category."
      );
      if (err.status === 409) {
        await fetchExpenses();
      }
    } finally {
      setSavingId("");
    }
  }

  async function handleApplyRecategorize() {
    if (!recatPrompt) return;
    setRecatBusy(true);
    setError("");
    try {
      const res = await recategorizeExpenses({
        vendorKey: recatPrompt.vendorKey,
        category: recatPrompt.category,
        dryRun: false,
      });
      setInfo(
        `Applied '${recatPrompt.category}' to ${res.updatedCount} earlier expense(s) from ${recatPrompt.vendorLabel}.`
      );
      setRecatPrompt(null);
      await fetchExpenses();
    } catch (err) {
      setError(err.message || "Failed to recategorize earlier expenses.");
    } finally {
      setRecatBusy(false);
    }
  }

  async function handleConfirmDraftRow(draftId, acknowledgeDuplicate = false) {
    setDraftBusyId(draftId);
    setError("");
    setInfo("");
    try {
      const res = await confirmDraft(draftId, { acknowledgeDuplicate });
      setDraftDupMap((prev) => {
        const next = { ...prev };
        delete next[draftId];
        return next;
      });
      setInfo(
        `Confirmed draft (${res?.expense?.vendorName || draftId}) and saved to Expenses.`
      );
      await fetchExpenses();
    } catch (err) {
      if (err.status === 409 && err.code === "DUPLICATE_SUSPECTED") {
        setDraftDupMap((prev) => ({
          ...prev,
          [draftId]: err.duplicateExpenseIds || ["existing"],
        }));
        setError(err.message || "Possible duplicate expense detected.");
      } else {
        setError(err.message || "Failed to confirm draft.");
      }
    } finally {
      setDraftBusyId("");
    }
  }

  async function handleDiscardDraftRow(draftId) {
    setDraftBusyId(draftId);
    setError("");
    setInfo("");
    try {
      await discardDraft(draftId);
      setDrafts((prev) => prev.filter((d) => d.draftId !== draftId));
      setInfo("Draft discarded.");
    } catch (err) {
      setError(err.message || "Failed to discard draft.");
    } finally {
      setDraftBusyId("");
    }
  }

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Expenses</h2>
          <p className="muted">Search, filter, organise with tags/notes/types, and bulk-edit.</p>
        </div>
        <div className="button-row">
          <button
            type="button"
            className={`btn ${showDraftsView ? "btn-primary" : "btn-secondary"}`}
            aria-pressed={showDraftsView}
            onClick={() => setShowDraftsView((v) => !v)}
          >
            Drafts ({drafts.length})
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={fetchExpenses}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>
      </div>

      {showDraftsView && (
        <div className="card" style={{ background: "#eff6ff", marginBottom: "1rem" }}>
          <div className="section-header" style={{ marginBottom: "0.5rem" }}>
            <div>
              <h3 style={{ margin: 0 }}>Chat Expense Drafts ({drafts.length})</h3>
              <p className="muted" style={{ margin: 0 }}>
                Drafts created via Ask Receipt Agent stay here until you confirm or discard them.
              </p>
            </div>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setShowDraftsView(false)}
            >
              Hide Drafts
            </button>
          </div>
          {drafts.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>
              No open drafts. Use Ask Receipt Agent to propose an expense draft.
            </p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Vendor</th>
                    <th>Date</th>
                    <th>Total</th>
                    <th>Category</th>
                    <th>Expiry</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {drafts.map((d) => {
                    const f = d.fields || d;
                    const busy = draftBusyId === d.draftId;
                    const dupIds = draftDupMap[d.draftId] || (d.possibleDuplicate ? d.duplicateExpenseIds || [] : []);
                    return (
                      <tr key={d.draftId}>
                        <td>
                          <strong>{f.vendorName || "-"}</strong>
                          {dupIds.length > 0 && (
                            <div className="muted" style={{ fontSize: "0.75rem", margin: 0 }}>
                              Possible duplicate ({dupIds.slice(0, 2).join(", ")})
                            </div>
                          )}
                        </td>
                        <td>{f.invoiceDate || "-"}</td>
                        <td>
                          {f.currency || "INR"} {f.total || "-"}
                        </td>
                        <td>{f.category || "Uncategorised"}</td>
                        <td>{formatDraftExpiryCountdown(d.expiresAt)}</td>
                        <td>
                          <div className="button-row">
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={busy}
                              onClick={() => handleConfirmDraftRow(d.draftId, false)}
                            >
                              {busy ? "Working..." : "Confirm"}
                            </button>
                            {dupIds.length > 0 && (
                              <button
                                type="button"
                                className="btn btn-secondary btn-sm"
                                disabled={busy}
                                onClick={() => handleConfirmDraftRow(d.draftId, true)}
                              >
                                Confirm Anyway
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              disabled={busy}
                              onClick={() => handleDiscardDraftRow(d.draftId)}
                            >
                              Discard
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      <datalist id="tags-autocomplete-list">
        {availableTags.map((item) => (
          <option key={item.tag} value={item.tag}>
            {item.tag} ({item.count})
          </option>
        ))}
      </datalist>

      {/* Search & Quick Chips + FilterDrawer */}
      <div className="card" style={{ background: "var(--surface-subtle, #f9fafb)", marginBottom: "1rem" }}>
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" }}>
          <input
            id="expense-search-q"
            type="search"
            aria-label="Search bills"
            placeholder="Search supplier, notes, tags, invoice..."
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            style={{ flex: "1 1 240px" }}
          />
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => setFilterDrawerOpen(true)}
          >
            Filters{activeFilterChips.length > 0 ? ` (${activeFilterChips.length})` : ""}
          </button>
        </div>

        <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "0.65rem", alignItems: "center" }}>
          <button
            type="button"
            className={`btn btn-sm ${fromDate ? "btn-primary" : "btn-secondary"}`}
            onClick={() => {
              if (fromDate) {
                setFromDate("");
                setToDate("");
              } else {
                const d = new Date();
                const yyyy = d.getFullYear();
                const mm = String(d.getMonth() + 1).padStart(2, "0");
                setFromDate(`${yyyy}-${mm}-01`);
                setToDate("");
              }
            }}
          >
            This month
          </button>
          <button
            type="button"
            className={`btn btn-sm ${statusFilter === "NEEDS_REVIEW" ? "btn-primary" : "btn-secondary"}`}
            onClick={() => setStatusFilter((s) => (s === "NEEDS_REVIEW" ? "ALL" : "NEEDS_REVIEW"))}
          >
            Needs attention
          </button>
          <button
            type="button"
            className={`btn btn-sm ${paymentMethodFilter === "UPI" ? "btn-primary" : "btn-secondary"}`}
            onClick={() => setPaymentMethodFilter((p) => (p === "UPI" ? "ALL" : "UPI"))}
          >
            UPI
          </button>
          <span className="muted" style={{ marginLeft: "auto", fontSize: "0.86rem", fontVariantNumeric: "tabular-nums" }}>
            {expenses.length} bills · {formatInrIndian(expenses.reduce((acc, row) => acc + Number(row.total || 0), 0))}
          </span>
        </div>

        <FilterDrawer
          open={filterDrawerOpen}
          title="Filter bills"
          onClose={() => setFilterDrawerOpen(false)}
          onClearAll={clearAllFilters}
        >
          <div className="field">
            <label htmlFor="expense-tag-add">Tags</label>
            <div className="button-row">
              <input
                id="expense-tag-add"
                type="text"
                list="tags-autocomplete-list"
                placeholder="Type or choose tag..."
                value={tagInputFilter}
                onChange={(e) => setTagInputFilter(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addTagToFilter(tagInputFilter);
                  }
                }}
              />
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => addTagToFilter(tagInputFilter)}
              >
                Add Tag
              </button>
            </div>
          </div>

          <div className="field">
            <label htmlFor="expense-status-filter">Status</label>
            <select
              id="expense-status-filter"
              className="select-input"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              {STATUS_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-type-filter">Expense type</label>
            <select
              id="expense-type-filter"
              className="select-input"
              value={typeFilter}
              onChange={(e) => setTypeFilter(e.target.value)}
            >
              {TYPE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt === "UNSET" ? "Unset" : opt}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-reimb-filter">Reimbursable</label>
            <select
              id="expense-reimb-filter"
              className="select-input"
              value={reimbFilter}
              onChange={(e) => setReimbFilter(e.target.value)}
            >
              {REIMB_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-category-filter">Category</label>
            <select
              id="expense-category-filter"
              className="select-input"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
            >
              <option value="ALL">ALL</option>
              <option value="__UNCATEGORISED__">Uncategorised</option>
              {categories.map((cat) => (
                <option key={cat.categoryName} value={cat.categoryName}>{cat.categoryName}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-source-filter">Category set by</label>
            <select
              id="expense-source-filter"
              className="select-input"
              value={sourceFilter}
              onChange={(e) => setSourceFilter(e.target.value)}
            >
              {SOURCE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-doctype-filter">Bill type</label>
            <select
              id="expense-doctype-filter"
              className="select-input"
              value={docTypeFilter}
              onChange={(e) => setDocTypeFilter(e.target.value)}
            >
              {DOC_TYPE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-pm-filter">Payment method</label>
            <select
              id="expense-pm-filter"
              className="select-input"
              value={paymentMethodFilter}
              onChange={(e) => setPaymentMethodFilter(e.target.value)}
            >
              {PAYMENT_METHOD_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="expense-refund-filter">Refund status</label>
            <select
              id="expense-refund-filter"
              className="select-input"
              value={refundStatusFilter}
              onChange={(e) => setRefundStatusFilter(e.target.value)}
            >
              {REFUND_STATUS_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
          </div>

          <div className="form-two-col">
            <div className="field">
              <label htmlFor="expense-from">From</label>
              <input id="expense-from" type="date" className="select-input" value={fromDate} onChange={(e) => setFromDate(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="expense-to">To</label>
              <input id="expense-to" type="date" className="select-input" value={toDate} onChange={(e) => setToDate(e.target.value)} />
            </div>
          </div>

          <div className="form-two-col">
            <div className="field">
              <label htmlFor="expense-min-amt">Min ₹</label>
              <input id="expense-min-amt" type="text" inputMode="decimal" className="select-input" placeholder="0" value={minAmount} onChange={(e) => setMinAmount(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="expense-max-amt">Max ₹</label>
              <input id="expense-max-amt" type="text" inputMode="decimal" className="select-input" placeholder="Any" value={maxAmount} onChange={(e) => setMaxAmount(e.target.value)} />
            </div>
          </div>

          <label className="checkbox-inline" htmlFor="expense-missing-breakup-filter">
            <input
              id="expense-missing-breakup-filter"
              type="checkbox"
              checked={missingTaxBreakup}
              onChange={(e) => setMissingTaxBreakup(e.target.checked)}
            />
            <span>GST breakup missing</span>
          </label>
        </FilterDrawer>

        {activeFilterChips.length > 0 && (
          <div className="filter-chip-row" style={{ marginTop: "0.75rem" }}>
            {activeFilterChips.map((chip) => (
              <span key={chip.key} className="tag-chip">
                {chip.label}
                <button
                  type="button"
                  aria-label={`Remove filter ${chip.label}`}
                  onClick={chip.clear}
                >
                  &times;
                </button>
              </span>
            ))}
            <button type="button" className="btn btn-secondary btn-sm" onClick={clearAllFilters}>
              Clear all
            </button>
          </div>
        )}
      </div>

      <RecategorizeDialog
        promptState={recatPrompt}
        busy={recatBusy}
        onApply={handleApplyRecategorize}
        onDismiss={() => setRecatPrompt(null)}
      />

      {organiseTarget && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="organise-dialog-title"
        >
          <div className="card modal-card">
            <h3 id="organise-dialog-title" style={{ marginTop: 0 }}>
              Organise: {organiseTarget.vendorName || organiseTarget.expenseId}
            </h3>
            <SpeakToFix
              expense={organiseTarget}
              onApplied={(updated) => {
                openOrganisePanel(updated);
                setExpenses((prev) =>
                  prev.map((item) => (item.expenseId === updated.expenseId ? updated : item))
                );
                setInfo("Applied voice edit.");
                loadTagsAutocomplete();
                if (typeof onCountsChange === "function") {
                  listExpenses({ status: "NEEDS_REVIEW", limit: 1 })
                    .then((r) => {
                      if (r.counts) onCountsChange(r.counts);
                    })
                    .catch(() => {});
                }
              }}
              onReloadExpense={async () => {
                try {
                  const detail = await getExpenseDetail(organiseTarget.expenseId);
                  if (detail?.expense) {
                    openOrganisePanel(detail.expense);
                    setExpenses((prev) =>
                      prev.map((item) =>
                        item.expenseId === detail.expense.expenseId ? detail.expense : item
                      )
                    );
                  }
                } catch {
                  // Ignore reload error; outer fetch will still refresh.
                }
              }}
            />
            <form onSubmit={handleSaveOrganise} className="form-stack">
              <div className="field">
                <label htmlFor="org-tag-input">Tags (max 10, 1–30 chars)</label>
                <div className="button-row">
                  <input
                    id="org-tag-input"
                    type="text"
                    list="tags-autocomplete-list"
                    placeholder="Add tag..."
                    value={orgTagInput}
                    onChange={(e) => setOrgTagInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addDraftTag();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={addDraftTag}
                  >
                    Add
                  </button>
                </div>
                {orgTags.length > 0 && (
                  <div className="filter-chip-row">
                    {orgTags.map((tag) => (
                      <span key={tag} className="tag-chip">
                        {tag}
                        <button
                          type="button"
                          aria-label={`Remove tag ${tag}`}
                          onClick={() => setOrgTags((prev) => prev.filter((x) => x !== tag))}
                        >
                          &times;
                        </button>
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <fieldset style={{ border: "1px solid #e5e7eb", borderRadius: "6px", padding: "0.5rem 0.75rem" }}>
                <legend style={{ fontSize: "0.85rem", fontWeight: 600 }}>Expense Type</legend>
                <div className="radio-group-row">
                  {[
                    { value: "", label: "Unset" },
                    { value: "BUSINESS", label: "Business" },
                    { value: "PERSONAL", label: "Personal" },
                  ].map((opt) => (
                    <label key={opt.label} className="radio-option">
                      <input
                        type="radio"
                        name="orgExpenseType"
                        value={opt.value}
                        checked={orgType === opt.value}
                        onChange={(e) => setOrgType(e.target.value)}
                      />
                      <span>{opt.label}</span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <div className="field">
                <label htmlFor="org-client-project">Client / Project (max 60 chars)</label>
                <input
                  id="org-client-project"
                  type="text"
                  maxLength={60}
                  value={orgClientProject}
                  onChange={(e) => setOrgClientProject(e.target.value)}
                />
              </div>

              <label className="checkbox-inline" htmlFor="org-reimbursable">
                <input
                  id="org-reimbursable"
                  type="checkbox"
                  checked={orgReimbursable}
                  onChange={(e) => setOrgReimbursable(e.target.checked)}
                />
                <span>Reimbursable expense</span>
              </label>

              <div className="field">
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <label htmlFor="org-notes">Notes (plain text)</label>
                  <span className="muted" style={{ margin: 0, fontSize: "0.78rem" }}>
                    {orgNotes.length} / 500 chars
                  </span>
                </div>
                <textarea
                  id="org-notes"
                  rows={3}
                  maxLength={500}
                  value={orgNotes}
                  onChange={(e) => setOrgNotes(e.target.value)}
                />
              </div>

              <div className="button-row" style={{ justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setOrganiseTarget(null)}
                  disabled={orgSaving}
                >
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary" disabled={orgSaving}>
                  {orgSaving ? "Saving..." : "Save Organise"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {selectedIds.length > 0 && (
        <div className="bulk-bar" role="region" aria-label="Bulk expense actions">
          <strong>{selectedIds.length} selected</strong>
          <input
            type="text"
            aria-label="Bulk add tag"
            list="tags-autocomplete-list"
            className="select-input"
            placeholder="Tag to add..."
            value={bulkAddTag}
            onChange={(e) => setBulkAddTag(e.target.value)}
          />
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={bulkBusy || !bulkAddTag.trim()}
            onClick={() => runBulkAction({ addTags: [bulkAddTag.trim()] })}
          >
            + Add Tag
          </button>

          <input
            type="text"
            aria-label="Bulk remove tag"
            list="tags-autocomplete-list"
            className="select-input"
            placeholder="Tag to remove..."
            value={bulkRemoveTag}
            onChange={(e) => setBulkRemoveTag(e.target.value)}
          />
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={bulkBusy || !bulkRemoveTag.trim()}
            onClick={() => runBulkAction({ removeTags: [bulkRemoveTag.trim()] })}
          >
            - Remove Tag
          </button>

          <select
            aria-label="Bulk expense type"
            className="select-input"
            value={bulkType}
            onChange={(e) => setBulkType(e.target.value)}
          >
            <option value="">Set type...</option>
            <option value="BUSINESS">Business</option>
            <option value="PERSONAL">Personal</option>
            <option value="UNSET">Unset</option>
          </select>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={bulkBusy || !bulkType}
            onClick={() =>
              runBulkAction({ expenseType: bulkType === "UNSET" ? null : bulkType })
            }
          >
            Apply Type
          </button>

          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={bulkBusy}
            onClick={() => runBulkAction({ reimbursable: true })}
          >
            Mark Reimbursable
          </button>
        </div>
      )}

      {bulkSummary && (
        <div className="alert alert-info" role="status">
          <strong>Bulk result:</strong> {bulkSummary.summary.ok} updated,{" "}
          {bulkSummary.summary.not_found} not found, {bulkSummary.summary.conflict} conflict,{" "}
          {bulkSummary.summary.invalid} invalid.
        </div>
      )}

      {truncated && (
        <div className="alert alert-warning" role="status">
          {truncatedMsg ||
            "Showing results from the first 5,000 scanned expenses. Narrow your date range to see older records."}
        </div>
      )}

      <div className="summary-banner">
        <div>
          <div className="muted" style={{ margin: 0 }}>Total (Loaded Rows)</div>
          <div className="summary-amount">
            {totalSummaries.length > 0 ? totalSummaries.join(" · ") : "INR 0.00"}
          </div>
        </div>
        <div className="muted" style={{ margin: 0 }}>
          Showing {expenses.length} of {totalMatches} matching{" "}
          {totalMatches === 1 ? "expense" : "expenses"}
        </div>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {info && <div className="alert alert-success" role="status">{info}</div>}

      {loading && expenses.length === 0 ? (
        <p className="muted">Loading expenses...</p>
      ) : expenses.length === 0 ? (
        <p className="muted">No expenses matching the selected filters.</p>
      ) : (
        <>
          <div className="table-wrap">
            <table className="receipts-table">
              <thead>
                <tr>
                  <th>
                    <input
                      type="checkbox"
                      aria-label="Select up to 50 displayed expenses"
                      checked={
                        expenses.length > 0 &&
                        selectedIds.length === Math.min(50, expenses.length)
                      }
                      onChange={toggleSelectAll}
                    />
                  </th>
                  <th>Date</th>
                  <th>Vendor &amp; Organise</th>
                  <th>Category</th>
                  <th>Change Category</th>
                  <th className="num">Total</th>
                  <th>Status</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {expenses.map((expense) => (
                  <tr key={expense.expenseId}>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`Select ${expense.vendorName || expense.expenseId}`}
                        checked={selectedIds.includes(expense.expenseId)}
                        onChange={() => toggleRowSelect(expense.expenseId)}
                      />
                    </td>
                    <td>{expense.invoiceDate || "—"}</td>
                    <td>
                      <div className="vendor-cell">
                        <ShopAvatar name={expense.vendorName || "Unknown"} size="sm" />
                        <div style={{ fontWeight: 600 }}>{expense.vendorName || "—"}</div>
                      </div>
                      <div className="filter-chip-row" style={{ marginTop: "0.25rem" }}>
                        <TypeBadge type={expense.expenseType} />
                        {expense.reimbursable && (
                          <span className="source-tag">Reimbursable</span>
                        )}
                        {expense.clientProject && (
                          <span className="source-tag">{expense.clientProject}</span>
                        )}
                        {expense.notes && (
                          <span
                            className="source-tag"
                            title={expense.notes}
                            aria-label={`Notes: ${expense.notes}`}
                          >
                            Notes
                          </span>
                        )}
                        {(expense.tags || []).map((t) => (
                          <span key={t} className="tag-chip">
                            {t}
                          </span>
                        ))}
                      </div>
                    </td>
                    <td>
                      <CategoryBadge
                        category={expense.category}
                        categorySource={expense.categorySource}
                        categoryConfidence={expense.categoryConfidence}
                        categoryRationale={expense.categoryRationale}
                      />
                    </td>
                    <td>
                      <select
                        aria-label={`Category for ${expense.vendorName || expense.expenseId}`}
                        className="select-input"
                        value={expense.category || ""}
                        disabled={savingId === expense.expenseId}
                        onChange={(e) => handleInlineCategoryChange(expense, e.target.value)}
                      >
                        <option value="">-- Select --</option>
                        {categories.map((cat) => (
                          <option key={cat.categoryName} value={cat.categoryName}>
                            {cat.categoryName}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td className="num money">
                      <strong>
                        {expense.total !== null && expense.total !== undefined
                          ? `${expense.currency ? `${expense.currency} ` : ""}${expense.total}`
                          : "—"}
                      </strong>
                    </td>
                    <td>
                      <span
                        className={`badge badge-${(
                          expense.status || "pending_validation"
                        ).toLowerCase()}`}
                      >
                        {expense.status}
                      </span>
                    </td>
                    <td>
                      <div className="button-row" style={{ flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => openOrganisePanel(expense)}
                        >
                          Organise
                        </button>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() =>
                            onOpenReview(
                              expense.expenseId,
                              expenses.map((e) => e.expenseId)
                            )
                          }
                        >
                          Review
                        </button>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => onSelectReceipt(expense.receiptId)}
                        >
                          Receipt
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {nextCursor && (
            <div style={{ marginTop: "1rem", textAlign: "center" }}>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={loadingMore}
                onClick={handleLoadMore}
              >
                {loadingMore ? "Loading more..." : "Load more"}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
