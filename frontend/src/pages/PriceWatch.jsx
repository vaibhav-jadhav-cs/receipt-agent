import { useCallback, useEffect, useMemo, useState } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  getPriceItemDetail,
  getPriceItems,
  mergePriceItems,
  patchPriceItem,
} from "../api/client";

const VENDOR_COLORS = ["#2563eb", "#059669", "#d97706", "#7c3aed", "#dc2626", "#0891b2"];

function formatChangeText(item) {
  if (item.changePercent === null || item.changePercent === undefined) {
    return "Single observation";
  }
  const num = Number(item.changePercent);
  const arrow = num > 0 ? "▲ +" : num < 0 ? "▼ " : "— ";
  return `${arrow}${item.changePercent}%`;
}

export default function PriceWatch({ onOpenExpense }) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  const [selectedKey, setSelectedKey] = useState("");
  const [detail, setDetail] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [viewAsTable, setViewAsTable] = useState(false);

  const [renameValue, setRenameValue] = useState("");
  const [busy, setBusy] = useState(false);

  const [mergeTargetKey, setMergeTargetKey] = useState("");
  const [mergePreview, setMergePreview] = useState(null);

  const loadList = useCallback(async (searchText, cursor = null, append = false) => {
    if (append) setLoadingMore(true);
    else setLoading(true);
    setError("");
    try {
      const res = await getPriceItems({ q: searchText.trim(), limit: 25, cursor });
      const rows = res.items || [];
      setItems((prev) => (append ? [...prev, ...rows] : rows));
      setTotal(res.total || rows.length);
      setNextCursor(res.nextCursor || null);
    } catch (err) {
      setError(err.message || "Failed to load price memory items.");
    } finally {
      setLoading(false);
      setLoadingMore(false);
    }
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => {
      loadList(query);
    }, 250);
    return () => clearTimeout(timer);
  }, [query, loadList]);

  const loadDetail = useCallback(async (itemKey) => {
    if (!itemKey) {
      setDetail(null);
      return;
    }
    setDetailLoading(true);
    setError("");
    setMergePreview(null);
    setMergeTargetKey("");
    try {
      const res = await getPriceItemDetail(itemKey);
      setDetail(res);
      setRenameValue(res.item?.displayName || "");
    } catch (err) {
      setError(err.message || "Failed to load price history.");
    } finally {
      setDetailLoading(false);
    }
  }, []);

  function handleSelectItem(itemKey) {
    setSelectedKey(itemKey);
    loadDetail(itemKey);
  }

  async function handleToggleIgnore() {
    if (!detail?.item) return;
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const nextIgnored = !Boolean(detail.item.ignored);
      await patchPriceItem(detail.item.itemKey, { ignored: nextIgnored });
      setInfo(
        nextIgnored
          ? `Muted price alerts for ${detail.item.displayName}.`
          : `Re-enabled price alerts for ${detail.item.displayName}.`
      );
      await Promise.all([loadList(query), loadDetail(detail.item.itemKey)]);
    } catch (err) {
      setError(err.message || "Failed to update item.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRename(e) {
    e.preventDefault();
    if (!detail?.item || !renameValue.trim()) return;
    setBusy(true);
    setError("");
    setInfo("");
    try {
      await patchPriceItem(detail.item.itemKey, { displayName: renameValue.trim() });
      setInfo("Updated display name.");
      await Promise.all([loadList(query), loadDetail(detail.item.itemKey)]);
    } catch (err) {
      setError(err.message || "Failed to rename item.");
    } finally {
      setBusy(false);
    }
  }

  async function handleMergeDryRun() {
    if (!detail?.item || !mergeTargetKey) return;
    setBusy(true);
    setError("");
    setMergePreview(null);
    try {
      const res = await mergePriceItems({
        sourceKeys: [detail.item.itemKey],
        targetKey: mergeTargetKey,
        dryRun: true,
      });
      setMergePreview(res);
    } catch (err) {
      setError(err.message || "Cannot merge selected items.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmMerge() {
    if (!detail?.item || !mergeTargetKey) return;
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const res = await mergePriceItems({
        sourceKeys: [detail.item.itemKey],
        targetKey: mergeTargetKey,
        dryRun: false,
      });
      setInfo(`Merged ${res.movedObservations || 0} price observation(s) into ${mergeTargetKey}.`);
      setSelectedKey(mergeTargetKey);
      setMergePreview(null);
      await Promise.all([loadList(query), loadDetail(mergeTargetKey)]);
    } catch (err) {
      setError(err.message || "Failed to merge items.");
    } finally {
      setBusy(false);
    }
  }

  const compatibleMergeTargets = useMemo(() => {
    if (!detail?.item) return [];
    return items.filter(
      (it) =>
        it.itemKey !== detail.item.itemKey &&
        (it.sizeUnit ?? null) === (detail.item.sizeUnit ?? null)
    );
  }, [detail, items]);

  const chartData = useMemo(() => {
    if (!detail?.vendors?.length) return [];
    const byDate = new Map();
    for (const v of detail.vendors) {
      for (const pt of v.series || []) {
        if (!byDate.has(pt.date)) byDate.set(pt.date, { date: pt.date });
        byDate.get(pt.date)[v.vendorKey] = Number(pt.unitPricePerBase || 0);
      }
    }
    return Array.from(byDate.values()).sort((a, b) => a.date.localeCompare(b.date));
  }, [detail]);

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Price Watch</h2>
          <p className="muted" style={{ marginTop: "0.25rem" }}>
            Track unit prices per 100g, 100ml, or piece across verified INVOICE bills.
          </p>
        </div>
        <div className="button-row">
          <label htmlFor="price-search" className="sr-only">
            Search price items
          </label>
          <input
            id="price-search"
            type="search"
            placeholder="Search item or vendor..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ minWidth: "240px" }}
          />
        </div>
      </div>

      <div className="alert alert-info" role="note" style={{ marginBottom: "1rem" }}>
        Unit price differences may reflect temporary promotions, pack changes, or variant differences.
        Distinct products or units are kept separate unless you merge them explicitly.
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {info && <div className="alert alert-success">{info}</div>}

      <div className="review-grid" style={{ gap: "1.25rem" }}>
        <div>
          <p className="muted" style={{ marginTop: 0 }}>
            Showing {items.length} of {total} item(s)
          </p>
          {loading ? (
            <p className="muted">Loading price history...</p>
          ) : items.length === 0 ? (
            <div className="alert alert-info">
              No price memory items recorded yet. Upload validated INVOICE bills with consistent line
              item prices (quantity &times; unit price) or run the local backfill script.
            </div>
          ) : (
            <>
              <div className="table-wrap">
                <table className="receipts-table">
                  <thead>
                    <tr>
                      <th>Item</th>
                      <th>Latest Price</th>
                      <th>Trend</th>
                      <th>Vendor</th>
                      <th>Obs</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((it) => {
                      const selected = it.itemKey === selectedKey;
                      const dir = it.direction || "flat";
                      const badgeCls = it.ignored
                        ? "badge-muted"
                        : dir === "up"
                          ? "badge-amber"
                          : dir === "down"
                            ? "badge-green"
                            : "badge-blue";
                      return (
                        <tr
                          key={it.itemKey}
                          style={{ background: selected ? "#eff6ff" : undefined }}
                        >
                          <td>
                            <button
                              type="button"
                              className="link-btn"
                              onClick={() => handleSelectItem(it.itemKey)}
                            >
                              <strong>{it.displayName}</strong>
                            </button>
                            <div className="muted" style={{ fontSize: "0.78rem" }}>
                              {it.sizeValue ? `${it.sizeValue}${it.sizeUnit || ""}` : it.sizeUnit || "unit"}{" "}
                              {it.ignored ? "(Ignored)" : ""}
                            </div>
                          </td>
                          <td>
                            {it.currency || "INR"} {it.latestUnitPrice ?? it.lastUnitPrice}{" "}
                            <span className="muted" style={{ fontSize: "0.78rem" }}>
                              {it.baseUnitLabel}
                            </span>
                          </td>
                          <td>
                            <span className={`badge ${badgeCls}`}>{formatChangeText(it)}</span>
                          </td>
                          <td>{it.lastVendorKey || "—"}</td>
                          <td>{it.observationCount || 0}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {nextCursor && (
                <div style={{ marginTop: "0.75rem" }}>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={loadingMore}
                    onClick={() => loadList(query, nextCursor, true)}
                  >
                    {loadingMore ? "Loading..." : "Load more"}
                  </button>
                </div>
              )}
            </>
          )}
        </div>

        <div>
          {!selectedKey ? (
            <div className="insight-card">
              <p className="muted" style={{ margin: 0 }}>
                Select an item from the list to inspect its unit-price timeline across stores, ignore
                alerts, rename it, or merge duplicates.
              </p>
            </div>
          ) : detailLoading ? (
            <p className="muted">Loading item detail...</p>
          ) : detail?.item ? (
            <div className="insight-card">
              <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                <div>
                  <h3 style={{ margin: 0 }}>{detail.item.displayName}</h3>
                  <p className="muted" style={{ margin: "0.2rem 0 0 0", fontSize: "0.85rem" }}>
                    Key: <code>{detail.item.itemKey}</code> &middot; Unit: {detail.item.baseUnitLabel}
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={busy}
                  onClick={handleToggleIgnore}
                >
                  {detail.item.ignored ? "Unignore alerts" : "Ignore item"}
                </button>
              </div>

              <div className="kpi-grid" style={{ marginBottom: "1rem" }}>
                <div className="kpi-card">
                  <div className="kpi-label">Latest ({detail.item.baseUnitLabel})</div>
                  <div className="kpi-value">
                    {detail.item.currency || "INR"} {detail.summary?.lastUnitPrice}
                  </div>
                </div>
                <div className="kpi-card">
                  <div className="kpi-label">Min Observed</div>
                  <div className="kpi-value">
                    {detail.item.currency || "INR"} {detail.summary?.minUnitPrice}
                  </div>
                </div>
                <div className="kpi-card">
                  <div className="kpi-label">Max Observed</div>
                  <div className="kpi-value">
                    {detail.item.currency || "INR"} {detail.summary?.maxUnitPrice}
                  </div>
                </div>
              </div>

              <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                <h4 style={{ margin: 0 }}>Vendor Price History ({detail.item.baseUnitLabel})</h4>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  aria-pressed={viewAsTable}
                  onClick={() => setViewAsTable((v) => !v)}
                >
                  {viewAsTable ? "View as chart" : "View as table"}
                </button>
              </div>

              {viewAsTable ? (
                <div className="table-wrap" style={{ marginBottom: "1rem" }}>
                  <table className="receipts-table">
                    <thead>
                      <tr>
                        <th>Date</th>
                        <th>Vendor</th>
                        <th>Unit Price ({detail.item.baseUnitLabel})</th>
                        <th>Qty</th>
                        <th>Line Unit Price</th>
                        <th>Expense</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(detail.observations || []).map((o) => (
                        <tr key={o.obsKey}>
                          <td>{o.date}</td>
                          <td>{o.vendorKey}</td>
                          <td>
                            {o.currency || "INR"} {o.unitPricePerBase}
                          </td>
                          <td>{o.quantity}</td>
                          <td>
                            {o.currency || "INR"} {o.unitPrice}
                          </td>
                          <td>
                            {typeof onOpenExpense === "function" && o.expenseId ? (
                              <button
                                type="button"
                                className="link-btn"
                                onClick={() => onOpenExpense(o.expenseId)}
                              >
                                View bill
                              </button>
                            ) : (
                              o.expenseId
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : chartData.length > 0 ? (
                <div style={{ width: "100%", height: 240, marginBottom: "1rem" }}>
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={chartData}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="date" />
                      <YAxis />
                      <Tooltip />
                      <Legend />
                      {(detail.vendors || []).map((v, idx) => (
                        <Line
                          key={v.vendorKey}
                          type="monotone"
                          dataKey={v.vendorKey}
                          name={v.vendorKey}
                          stroke={VENDOR_COLORS[idx % VENDOR_COLORS.length]}
                          connectNulls
                        />
                      ))}
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              ) : null}

              <form onSubmit={handleRename} className="button-row" style={{ marginBottom: "1rem" }}>
                <label htmlFor="price-rename" className="sr-only">
                  Rename display name
                </label>
                <input
                  id="price-rename"
                  type="text"
                  maxLength={80}
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  placeholder="Custom display name"
                />
                <button type="submit" className="btn btn-secondary btn-sm" disabled={busy}>
                  Save Name
                </button>
              </form>

              {compatibleMergeTargets.length > 0 && (
                <div style={{ borderTop: "1px solid #e5e7eb", paddingTop: "0.75rem" }}>
                  <label htmlFor="merge-target-select" style={{ display: "block", marginBottom: "0.35rem" }}>
                    <strong>Merge into another tracked item (same base unit)</strong>
                  </label>
                  <div className="button-row">
                    <select
                      id="merge-target-select"
                      value={mergeTargetKey}
                      onChange={(e) => {
                        setMergeTargetKey(e.target.value);
                        setMergePreview(null);
                      }}
                    >
                      <option value="">Select target item...</option>
                      {compatibleMergeTargets.map((cand) => (
                        <option key={cand.itemKey} value={cand.itemKey}>
                          {cand.displayName} ({cand.itemKey})
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={!mergeTargetKey || busy}
                      onClick={handleMergeDryRun}
                    >
                      Preview Merge
                    </button>
                  </div>
                  {mergePreview && (
                    <div className="alert alert-info" style={{ marginTop: "0.6rem" }}>
                      Move <strong>{mergePreview.observationsToMove}</strong> observation(s) from{" "}
                      <code>{detail.item.itemKey}</code> into <code>{mergePreview.targetKey}</code>?{" "}
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={busy}
                        onClick={handleConfirmMerge}
                        style={{ marginLeft: "0.5rem" }}
                      >
                        Confirm Merge
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : null}
        </div>
      </div>
    </section>
  );
}
