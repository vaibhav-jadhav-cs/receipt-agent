import { useCallback, useEffect, useState } from "react";
import {
  deleteWarrantyItem,
  getWarrantyItemDetail,
  getWarrantySummary,
  listWarrantyItems,
  updateWarrantyItem,
} from "../api/client";

const SOURCE_META = {
  PRINTED: { label: "Printed on bill", cls: "badge-validated" },
  SUGGESTED: { label: "Suggested, please verify", cls: "badge-needs_review" },
  USER: { label: "You set this", cls: "badge-confirmed" },
};

function SourceBadge({ source, snippet }) {
  if (!source) {
    return (
      <span className="badge badge-pending_validation">
        Period not set
      </span>
    );
  }
  const meta = SOURCE_META[source] || { label: source, cls: "badge-uploaded" };
  return (
    <span className={`badge ${meta.cls}`} title={snippet || meta.label}>
      {meta.label}
    </span>
  );
}

function StatusBadge({ status }) {
  const s = String(status || "ACTIVE").toUpperCase();
  const cls =
    s === "ACTIVE"
      ? "badge-validated"
      : s === "CLAIMED"
        ? "badge-confirmed"
        : s === "EXPIRED"
          ? "badge-failed"
          : "badge-uploaded";
  return <span className={`badge ${cls}`}>{s}</span>;
}

export default function Warranty({ onOpenExpense }) {
  const [items, setItems] = useState([]);
  const [summary, setSummary] = useState(null);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [windowFilter, setWindowFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  // Edit period modal state
  const [editTarget, setEditTarget] = useState(null);
  const [editDesc, setEditDesc] = useState("");
  const [editMonths, setEditMonths] = useState("");
  const [editExpiresOn, setEditExpiresOn] = useState("");
  const [editBusy, setEditBusy] = useState(false);

  // Proof modal state
  const [proofDetail, setProofDetail] = useState(null);
  const [proofLoading, setProofLoading] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [listRes, sumRes] = await Promise.all([
        listWarrantyItems({
          status: statusFilter,
          expiringWithinDays: windowFilter,
        }),
        getWarrantySummary(),
      ]);
      setItems(listRes.items || []);
      setSummary(sumRes);
    } catch (err) {
      setError(err.message || "Failed to load warranty vault.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, windowFilter]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  function openEdit(item) {
    setEditTarget(item);
    setEditDesc(item.itemDescription || "");
    setEditMonths(item.warrantyMonths ? String(item.warrantyMonths) : "");
    setEditExpiresOn(item.expiresOn || "");
    setError("");
    setInfo("");
  }

  async function handleSaveEdit(e) {
    e.preventDefault();
    if (!editTarget) return;
    setEditBusy(true);
    setError("");
    try {
      const payload = {
        version: editTarget.version || 1,
        itemDescription: editDesc.trim(),
      };
      if (editMonths.trim() !== "") {
        payload.warrantyMonths = Number(editMonths.trim());
      } else if (editExpiresOn.trim() !== "") {
        payload.expiresOn = editExpiresOn.trim();
      }
      await updateWarrantyItem(editTarget.warrantyId, payload);
      setEditTarget(null);
      setInfo("Updated warranty item.");
      await loadData();
    } catch (err) {
      if (err.status === 409) {
        setError("Conflict (409): This warranty item changed elsewhere. Reloaded latest list.");
        setEditTarget(null);
        await loadData();
      } else {
        setError(err.message || "Failed to update warranty item.");
      }
    } finally {
      setEditBusy(false);
    }
  }

  async function handleStatusChange(item, nextStatus) {
    setBusyId(item.warrantyId);
    setError("");
    setInfo("");
    try {
      await updateWarrantyItem(item.warrantyId, {
        version: item.version || 1,
        status: nextStatus,
      });
      setInfo(`Marked '${item.itemDescription}' as ${nextStatus}.`);
      await loadData();
    } catch (err) {
      if (err.status === 409) {
        setError("Conflict (409): Item updated concurrently. Refreshing.");
        await loadData();
      } else {
        setError(err.message || "Unable to update warranty status.");
      }
    } finally {
      setBusyId("");
    }
  }

  async function handleDelete(item) {
    setBusyId(item.warrantyId);
    setError("");
    setInfo("");
    try {
      await deleteWarrantyItem(item.warrantyId);
      setInfo(`Removed '${item.itemDescription}' from warranty vault.`);
      await loadData();
    } catch (err) {
      setError(err.message || "Unable to delete warranty item.");
    } finally {
      setBusyId("");
    }
  }

  async function handleViewProof(item) {
    setProofLoading(true);
    setProofDetail({ item, originalUrl: null, enhancedUrl: null });
    setError("");
    try {
      const res = await getWarrantyItemDetail(item.warrantyId);
      setProofDetail(res);
    } catch (err) {
      setError(err.message || "Could not load warranty proof links.");
      setProofDetail(null);
    } finally {
      setProofLoading(false);
    }
  }

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Warranty Vault</h2>
          <p className="muted">
            Durable purchases, printed or suggested warranty terms, archival proof copies, and expiry tracking.
          </p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={loadData} disabled={loading}>
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      </div>

      {summary && (
        <div className="kpi-grid" style={{ marginBottom: "1rem" }}>
          <div className="kpi-card">
            <span className="kpi-label">Active Warranties</span>
            <strong className="kpi-value">{summary.active}</strong>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Expiring Within 30d</span>
            <strong className="kpi-value">{summary.expiringWithin30Days}</strong>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Claimed</span>
            <strong className="kpi-value">{summary.claimed}</strong>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Expired</span>
            <strong className="kpi-value">{summary.expired}</strong>
          </div>
        </div>
      )}

      <div className="filter-bar" style={{ marginBottom: "1rem" }}>
        <label htmlFor="warranty-status-filter" className="muted" style={{ margin: 0 }}>
          Status:
        </label>
        <select
          id="warranty-status-filter"
          className="select-input"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="ALL">All statuses</option>
          <option value="ACTIVE">ACTIVE</option>
          <option value="CLAIMED">CLAIMED</option>
          <option value="EXPIRED">EXPIRED</option>
          <option value="IGNORED">IGNORED</option>
        </select>

        <label htmlFor="warranty-window-filter" className="muted" style={{ margin: 0 }}>
          Expiring within:
        </label>
        <select
          id="warranty-window-filter"
          className="select-input"
          value={windowFilter}
          onChange={(e) => setWindowFilter(e.target.value)}
        >
          <option value="">Any timeframe</option>
          <option value="7">7 days</option>
          <option value="15">15 days</option>
          <option value="30">30 days</option>
          <option value="90">90 days</option>
        </select>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {info && <div className="alert alert-success" role="status">{info}</div>}

      {editTarget && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="warranty-edit-title">
          <div className="card modal-card">
            <h3 id="warranty-edit-title" style={{ marginTop: 0 }}>
              Set / Edit Warranty Period
            </h3>
            <form onSubmit={handleSaveEdit} className="form-stack">
              <div className="field">
                <label htmlFor="w-edit-desc">Item description</label>
                <input
                  id="w-edit-desc"
                  type="text"
                  maxLength={200}
                  value={editDesc}
                  onChange={(e) => setEditDesc(e.target.value)}
                  required
                />
              </div>
              <div className="form-two-col">
                <div className="field">
                  <label htmlFor="w-edit-months">Warranty months (1–120)</label>
                  <input
                    id="w-edit-months"
                    type="number"
                    min={1}
                    max={120}
                    placeholder="e.g. 12"
                    value={editMonths}
                    onChange={(e) => setEditMonths(e.target.value)}
                  />
                  <span className="helper-text">
                    Recalculates expiry automatically from purchase date ({editTarget.purchaseDate}).
                  </span>
                </div>
                <div className="field">
                  <label htmlFor="w-edit-expires">Or set expiry date directly</label>
                  <input
                    id="w-edit-expires"
                    type="date"
                    value={editExpiresOn}
                    disabled={Boolean(editMonths.trim())}
                    onChange={(e) => setEditExpiresOn(e.target.value)}
                  />
                </div>
              </div>
              <div className="button-row" style={{ justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={editBusy}
                  onClick={() => setEditTarget(null)}
                >
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary" disabled={editBusy}>
                  {editBusy ? "Saving..." : "Save Warranty"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {proofDetail && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="warranty-proof-title">
          <div className="card modal-card" style={{ maxWidth: "820px" }}>
            <div className="section-header" style={{ marginBottom: "0.75rem" }}>
              <h3 id="warranty-proof-title" style={{ margin: 0 }}>
                Proof of Purchase: {proofDetail.item?.itemDescription}
              </h3>
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setProofDetail(null)}>
                Close
              </button>
            </div>
            {proofLoading ? (
              <p className="muted">Loading proof URLs...</p>
            ) : (
              <div className="form-two-col">
                <div>
                  <h4 style={{ marginTop: 0 }}>Original Proof</h4>
                  {proofDetail.originalUrl ? (
                    <>
                      <img src={proofDetail.originalUrl} alt="Original receipt proof" className="image-preview" />
                      <p style={{ marginTop: "0.5rem" }}>
                        <a href={proofDetail.originalUrl} target="_blank" rel="noreferrer" download>
                          Download / Open original
                        </a>
                      </p>
                    </>
                  ) : (
                    <p className="muted">No original file reference.</p>
                  )}
                </div>
                <div>
                  <h4 style={{ marginTop: 0 }}>Enhanced Archival Copy</h4>
                  {proofDetail.enhancedUrl ? (
                    <>
                      <img src={proofDetail.enhancedUrl} alt="Enhanced grayscale proof" className="image-preview" />
                      <p style={{ marginTop: "0.5rem" }}>
                        <a href={proofDetail.enhancedUrl} target="_blank" rel="noreferrer" download>
                          Download enhanced JPEG
                        </a>
                      </p>
                    </>
                  ) : (
                    <p className="muted">No enhanced copy (PDF or skipped).</p>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {loading && items.length === 0 ? (
        <p className="muted">Loading warranty items...</p>
      ) : items.length === 0 ? (
        <div className="empty-state">
          <h3>No warranty items found</h3>
          <p className="muted">
            When you upload bills containing durable electronics, appliances, or tools, Receipt Agent
            automatically preserves proof copies here and tracks expiry dates. You can also add any
            expense manually from its Review page.
          </p>
        </div>
      ) : (
        <div className="insights-list">
          {items.map((item) => (
            <article key={item.warrantyId} className="insight-card">
              <div className="insight-header">
                <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
                  <strong>{item.itemDescription}</strong>
                  <StatusBadge status={item.status} />
                  <SourceBadge source={item.warrantySource} snippet={item.printedSnippet} />
                </div>
                <span className="muted" style={{ margin: 0 }}>
                  {item.daysLeft !== null && item.daysLeft !== undefined
                    ? item.daysLeft < 0
                      ? `Expired ${Math.abs(item.daysLeft)} day(s) ago (${item.expiresOn})`
                      : `${item.daysLeft} day(s) left (expires ${item.expiresOn})`
                    : item.warrantyMonths
                      ? `${item.warrantyMonths} months`
                      : "Period not set — tap Edit period"}
                </span>
              </div>

              <div className="filter-chip-row" style={{ marginTop: "0.45rem" }}>
                <span className="source-tag">Vendor: {item.vendorName || "Unknown"}</span>
                <span className="source-tag">Purchased: {item.purchaseDate || "—"}</span>
                {item.amount && <span className="source-tag">Amount: INR {item.amount}</span>}
                <span className="source-tag">
                  Period: {item.warrantyMonths ? `${item.warrantyMonths} months` : "Needs period"}
                </span>
                {item.printedSnippet && (
                  <span className="source-tag" title={item.printedSnippet}>
                    OCR: &ldquo;{item.printedSnippet}&rdquo;
                  </span>
                )}
              </div>

              <div className="button-row" style={{ marginTop: "0.65rem", flexWrap: "wrap" }}>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => openEdit(item)}>
                  {item.warrantyMonths ? "Edit period" : "Set period"}
                </button>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => handleViewProof(item)}>
                  View proof
                </button>
                {item.status !== "CLAIMED" && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={busyId === item.warrantyId}
                    onClick={() => handleStatusChange(item, "CLAIMED")}
                  >
                    Mark claimed
                  </button>
                )}
                {item.status === "ACTIVE" && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={busyId === item.warrantyId}
                    onClick={() => handleStatusChange(item, "IGNORED")}
                  >
                    Ignore
                  </button>
                )}
                {typeof onOpenExpense === "function" && item.expenseId && (
                  <button
                    type="button"
                    className="link-btn"
                    onClick={() => onOpenExpense(item.expenseId, [item.expenseId])}
                  >
                    Open Expense &rarr;
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={busyId === item.warrantyId}
                  onClick={() => handleDelete(item)}
                >
                  Delete
                </button>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
