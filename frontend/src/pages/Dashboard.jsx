import { useCallback, useEffect, useMemo, useState } from "react";
import {
  bulkAutopilotAttention,
  dismissSetupCard,
  getAnalyticsSummary,
  getAutopilotAttention,
  getAutopilotSettings,
  getBudgetStatus,
  getGuidance,
  getPriceItems,
  getSubscriptionsSummary,
  getWarrantySummary,
  listExpenses,
  optInAutopilot,
  snoozeGuidance,
} from "../api/client";
import AccessibleChart from "../components/AccessibleChart";
import Icon from "../components/Icon";
import ShopAvatar from "../components/ShopAvatar";
import StatusBadge from "../components/StatusBadge";
import { SkeletonCard } from "../components/Skeleton";
import { shouldShowDashboardSetupCard } from "../utils/setupUi";
import { readUiPref, writeUiPref } from "../utils/navigation";
import {
  computeOrderedVisibleTiles,
  loadTilePrefs,
  moveTileInOrder,
  saveTilePrefs,
} from "../utils/toolsGrid";

function istTodayParts() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return {
    year: Number(map.year),
    month: Number(map.month),
    day: Number(map.day),
  };
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function daysInMonth(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function getPresetDates(preset) {
  const { year, month } = istTodayParts();
  if (preset === "last_month") {
    const prevMonth = month === 1 ? 12 : month - 1;
    const prevYear = month === 1 ? year - 1 : year;
    return {
      from: `${prevYear}-${pad2(prevMonth)}-01`,
      to: `${prevYear}-${pad2(prevMonth)}-${pad2(daysInMonth(prevYear, prevMonth))}`,
    };
  }
  if (preset === "this_fy") {
    const fyStart = month >= 4 ? year : year - 1;
    return {
      from: `${fyStart}-04-01`,
      to: `${fyStart + 1}-03-31`,
    };
  }
  return {
    from: `${year}-${pad2(month)}-01`,
    to: `${year}-${pad2(month)}-${pad2(daysInMonth(year, month))}`,
  };
}

function getGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function formatTodayDate() {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
  }).format(new Date());
}

function getDeltaMeta(summaryCurrency) {
  const prev = Number(summaryCurrency.previousTotalSpend || 0);
  const curr = Number(summaryCurrency.totalSpend || 0);
  const diff = Number(summaryCurrency.changeAmount || 0);
  const cur = summaryCurrency.currency;
  if (prev === 0 && curr === 0) {
    return { tone: "neutral", text: "No spend in current or previous period" };
  }
  if (prev === 0) {
    return { tone: "positive", text: `↑ +${cur} ${summaryCurrency.changeAmount} vs prior` };
  }
  if (diff > 0) {
    const pct = summaryCurrency.changePercent ? `+${summaryCurrency.changePercent}%` : `+${cur} ${summaryCurrency.changeAmount}`;
    return { tone: "negative", text: `↑ ${pct} vs previous period` };
  }
  if (diff < 0) {
    const pct = summaryCurrency.changePercent ? `${summaryCurrency.changePercent}%` : `${cur} ${summaryCurrency.changeAmount}`;
    return { tone: "positive", text: `↓ ${pct} vs previous period` };
  }
  return { tone: "neutral", text: "→ 0% vs previous period" };
}

function MiniSparkline({ values = [] }) {
  if (!Array.isArray(values) || values.length < 2) return null;
  const nums = values.map((v) => Number(v) || 0);
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const span = max - min || 1;
  const width = 96;
  const height = 26;
  const pts = nums
    .map((n, i) => {
      const x = (i / (nums.length - 1)) * width;
      const y = height - 3 - ((n - min) / span) * (height - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  return (
    <svg className="kpi-sparkline" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <polyline fill="none" stroke="var(--primary)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" points={pts} />
    </svg>
  );
}

export default function Dashboard({
  user,
  setupInfo = null,
  needsReviewCount = 0,
  onNavigate,
  onOpenWizard,
  onSetupUpdated,
  onFilterExpenses,
  onOpenUpload,
  onOpenExpense,
  onOpenReviewQueue,
  onOpenGstReport,
  onOpenBudgets,
  onOpenWarranty,
  onOpenPrices,
  onOpenSubscriptions,
}) {
  const initialRange = useMemo(() => getPresetDates("this_month"), []);
  const [preset, setPreset] = useState("this_month");
  const [fromDate, setFromDate] = useState(initialRange.from);
  const [toDate, setToDate] = useState(initialRange.to);
  const [includeUnreviewed, setIncludeUnreviewed] = useState(false);
  const [groupBy, setGroupBy] = useState("category");
  const [summary, setSummary] = useState(null);
  const [budgetStatus, setBudgetStatus] = useState(null);
  const [warrantySummary, setWarrantySummary] = useState(null);
  const [priceItems, setPriceItems] = useState([]);
  const [subsSummary, setSubsSummary] = useState(null);
  const [recentExpenses, setRecentExpenses] = useState([]);
  const [guidance, setGuidance] = useState(null);
  const [guidanceWhyOpen, setGuidanceWhyOpen] = useState(false);
  const [snoozeBusy, setSnoozeBusy] = useState(false);
  const [autopilotMeta, setAutopilotMeta] = useState(null);
  const [attentionData, setAttentionData] = useState(null);
  const [autopilotBusy, setAutopilotBusy] = useState(false);
  const [hintsDismissed, setHintsDismissed] = useState(() => Boolean(readUiPref("ra_hints_done", false)));
  const [editingTiles, setEditingTiles] = useState(false);
  const [quickAsk, setQuickAsk] = useState("");
  const userKey = user?.username || user?.userId || "anon";
  const acctType = setupInfo?.setup?.accountType || "PERSONAL";
  const buysCredit = setupInfo?.setup?.buysOnCredit || "NO";
  const [tilePrefs, setTilePrefs] = useState(() => loadTilePrefs(userKey, acctType, buysCredit));
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadSummary = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [data, bStatus, wSummary, pData, sSummary, recentRes, guidRes, apSettingsRes, apAttentionRes] = await Promise.all([
        getAnalyticsSummary({
          from: fromDate,
          to: toDate,
          includeUnreviewed,
        }),
        getBudgetStatus().catch(() => null),
        getWarrantySummary().catch(() => null),
        getPriceItems({ limit: 50 }).catch(() => null),
        getSubscriptionsSummary().catch(() => null),
        listExpenses({ limit: 5 }).catch(() => null),
        getGuidance().catch(() => null),
        getAutopilotSettings().catch(() => null),
        getAutopilotAttention().catch(() => null),
      ]);
      setSummary(data);
      if (bStatus) setBudgetStatus(bStatus);
      if (wSummary) setWarrantySummary(wSummary);
      if (pData && Array.isArray(pData.items)) setPriceItems(pData.items);
      if (sSummary) setSubsSummary(sSummary);
      const recentList = recentRes?.expenses || recentRes?.items || [];
      if (Array.isArray(recentList)) {
        setRecentExpenses(recentList.slice(0, 5));
      }
      if (guidRes) setGuidance(guidRes);
      if (apSettingsRes) setAutopilotMeta(apSettingsRes);
      if (apAttentionRes) setAttentionData(apAttentionRes);
    } catch (err) {
      setError(err.message || "Failed to load analytics summary.");
    } finally {
      setLoading(false);
    }
  }, [fromDate, toDate, includeUnreviewed]);

  useEffect(() => {
    loadSummary();
  }, [loadSummary]);

  function handlePresetChange(nextPreset) {
    setPreset(nextPreset);
    if (nextPreset !== "custom") {
      const range = getPresetDates(nextPreset);
      setFromDate(range.from);
      setToDate(range.to);
    }
  }

  const currencies = summary?.currencies || [];
  const primaryCurrency = currencies[0]?.currency || "INR";

  const categoryByCurrency = useMemo(() => {
    const map = new Map();
    for (const row of summary?.byCategory || []) {
      if (!map.has(row.currency)) map.set(row.currency, []);
      map.get(row.currency).push(row);
    }
    return Array.from(map.entries());
  }, [summary?.byCategory]);

  const tagByCurrency = useMemo(() => {
    const map = new Map();
    for (const row of summary?.byTag || []) {
      if (!map.has(row.currency)) map.set(row.currency, []);
      map.get(row.currency).push(row);
    }
    return Array.from(map.entries());
  }, [summary?.byTag]);

  const typeByCurrency = useMemo(() => {
    const map = new Map();
    for (const row of summary?.byType || []) {
      if (!map.has(row.currency)) map.set(row.currency, []);
      map.get(row.currency).push(row);
    }
    return Array.from(map.entries());
  }, [summary?.byType]);

  const reimbursableByCur = useMemo(() => {
    const map = new Map();
    for (const row of summary?.reimbursableTotal || []) {
      map.set(row.currency, row);
    }
    return map;
  }, [summary?.reimbursableTotal]);

  const topBudgets = useMemo(() => {
    const list = [...(budgetStatus?.budgets || [])];
    list.sort((a, b) => Number(b.percent || 0) - Number(a.percent || 0));
    return list.slice(0, 3);
  }, [budgetStatus?.budgets]);

  const monthlyByCurrency = useMemo(() => {
    const map = new Map();
    for (const row of summary?.byMonth || []) {
      if (!map.has(row.currency)) map.set(row.currency, []);
      map.get(row.currency).push(row);
    }
    return Array.from(map.entries());
  }, [summary?.byMonth]);

  const topVendorsByCurrency = useMemo(() => {
    const map = new Map();
    for (const row of summary?.topVendors || []) {
      if (!map.has(row.currency)) map.set(row.currency, []);
      map.get(row.currency).push(row);
    }
    return Array.from(map.entries());
  }, [summary?.topVendors]);

  const paymentMethodByCurrency = useMemo(() => {
    const map = new Map();
    for (const row of summary?.byPaymentMethod || []) {
      if (!map.has(row.currency)) map.set(row.currency, []);
      map.get(row.currency).push(row);
    }
    return Array.from(map.entries());
  }, [summary?.byPaymentMethod]);

  const greetingName = user?.givenName || user?.firstName || "";
  const greetingText = greetingName ? `${getGreeting()}, ${greetingName}` : getGreeting();
  const todayLabel = useMemo(() => formatTodayDate(), []);

  const attentionItems = useMemo(() => {
    const items = [];
    const reviewCount = Number(summary?.reviewBacklogCount || 0);
    if (reviewCount > 0) {
      items.push({
        id: "review",
        icon: "review",
        tone: "warning",
        label: `${reviewCount} bill${reviewCount === 1 ? "" : "s"} need review`,
        cta: "Review now",
        onClick: onOpenReviewQueue,
      });
    }
    const overdueRefunds = Number(summary?.refunds?.overdueCount || 0);
    if (overdueRefunds > 0) {
      items.push({
        id: "refunds",
        icon: "refund",
        tone: "danger",
        label: `${overdueRefunds} overdue refund${overdueRefunds === 1 ? "" : "s"}`,
        cta: "View refunds",
        onClick: () => onFilterExpenses({ refundStatus: "PENDING" }),
      });
    }
    const expiringWarranties = Number(warrantySummary?.expiringWithin30Days || 0);
    if (expiringWarranties > 0) {
      items.push({
        id: "warranty",
        icon: "warranty",
        tone: "info",
        label: `${expiringWarranties} warrant${expiringWarranties === 1 ? "y" : "ies"} expiring within 30 days`,
        cta: "Open vault",
        onClick: onOpenWarranty,
      });
    }
    const alertBudgets = (budgetStatus?.budgets || []).filter(
      (b) => b.status === "EXCEEDED" || b.status === "NEAR"
    );
    if (alertBudgets.length > 0) {
      items.push({
        id: "budgets",
        icon: "budgets",
        tone: "warning",
        label: `${alertBudgets.length} budget${alertBudgets.length === 1 ? "" : "s"} near or over limit`,
        cta: "Check budgets",
        onClick: onOpenBudgets,
      });
    }
    return items;
  }, [summary, warrantySummary, budgetStatus, onOpenReviewQueue, onFilterExpenses, onOpenWarranty, onOpenBudgets]);

  async function handleSnoozeCategory(cat) {
    if (!cat) return;
    setSnoozeBusy(true);
    try {
      await snoozeGuidance(cat, "snooze");
      const next = await getGuidance().catch(() => null);
      if (next) setGuidance(next);
    } finally {
      setSnoozeBusy(false);
    }
  }

  async function handleAutopilotOptIn(enable, accountType = "PERSONAL") {
    setAutopilotBusy(true);
    try {
      const res = await optInAutopilot(enable, accountType);
      setAutopilotMeta((prev) => ({ ...(prev || {}), ...res, onboardingSeen: true }));
    } finally {
      setAutopilotBusy(false);
    }
  }

  async function handleBulkAttention(ids, action) {
    if (!ids || ids.length === 0) return;
    setAutopilotBusy(true);
    try {
      await bulkAutopilotAttention(ids, action);
      await loadSummary();
    } finally {
      setAutopilotBusy(false);
    }
  }

  return (
    <div className="dashboard-stack">
      <section className="dashboard-hero card">
        <div className="dashboard-hero-left">
          <div className="dashboard-date-kicker">{todayLabel}</div>
          <h1 className="dashboard-greeting">{greetingText}</h1>
          <p className="muted" style={{ margin: 0 }}>
            Deterministic spend analytics grouped by currency (Asia/Kolkata dates).
          </p>
        </div>
        <div className="dashboard-hero-actions">
          {typeof onOpenUpload === "function" && (
            <button type="button" className="btn btn-primary" onClick={onOpenUpload}>
              <Icon name="upload" size={16} />
              <span>Upload a bill</span>
            </button>
          )}
          <button
            type="button"
            className="btn btn-secondary"
            onClick={loadSummary}
            disabled={loading}
          >
            {loading ? "Loading..." : "Refresh"}
          </button>
        </div>
      </section>

      {!hintsDismissed && (
        <section className="alert alert-info" aria-label="Quick tips" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap", marginBottom: "1rem" }}>
          <div style={{ fontSize: "0.88rem" }}>
            <strong>Quick tips:</strong> Drop a bill anywhere to upload · Fix flagged bills in{" "}
            <strong>Needs attention</strong> · Routine bills auto-approve with <strong>Autopilot</strong> · Press{" "}
            <code>Ctrl/Cmd+K</code> to jump anywhere.
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              setHintsDismissed(true);
              writeUiPref("ra_hints_done", true);
            }}
          >
            Got it
          </button>
        </section>
      )}

      {shouldShowDashboardSetupCard(setupInfo) && (
        <section className="card" aria-label="Finish your setup">
          <div className="section-header" style={{ alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: "0.75rem" }}>
            <div>
              <h2 style={{ margin: 0, fontSize: "1.05rem" }}>Finish your setup (1 minute)</h2>
              <p className="muted" style={{ margin: "0.25rem 0 0" }}>
                Tell us if this is for personal use or a shop so we can hide clutter and set safe defaults.
              </p>
            </div>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="button" className="btn btn-primary" onClick={() => onOpenWizard?.()}>
                Finish setup
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={async () => {
                  await dismissSetupCard().catch(() => null);
                  await onSetupUpdated?.();
                }}
              >
                Dismiss
              </button>
            </div>
          </div>
        </section>
      )}

      {autopilotMeta && !autopilotMeta.settings?.accountTypeSet && (
        <section className="card" aria-label="Autopilot account type">
          <div className="section-header" style={{ alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: "0.75rem" }}>
            <div>
              <h2 style={{ margin: 0, fontSize: "1.05rem" }}>Autopilot is ON — who is this for?</h2>
              <p className="muted" style={{ margin: "0.25rem 0 0" }}>
                Pick once so we set sensible limits automatically. Every automatic action is undoable for 30 days.
              </p>
            </div>
            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
              <button type="button" className="btn btn-secondary" disabled={autopilotBusy} onClick={() => handleAutopilotOptIn(true, "PERSONAL")}>
                Personal (₹10,000)
              </button>
              <button type="button" className="btn btn-primary" disabled={autopilotBusy} onClick={() => handleAutopilotOptIn(true, "BUSINESS")}>
                Shop / Business (₹1,00,000)
              </button>
            </div>
          </div>
        </section>
      )}

      {attentionData && (attentionData.items || []).length > 0 && (
        <section className="card" aria-label="Needs your attention">
          <div className="section-header" style={{ alignItems: "center", justifyContent: "space-between", marginBottom: "0.5rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.05rem" }}>
              Needs your attention ({attentionData.total})
            </h2>
            {(attentionData.groups || []).length > 0 && (
              <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
                {attentionData.groups.slice(0, 2).map((grp) => (
                  <button
                    key={grp.reason}
                    type="button"
                    className="btn btn-secondary"
                    disabled={autopilotBusy}
                    onClick={() => handleBulkAttention(grp.expenseIds, "confirm")}
                  >
                    Confirm {grp.count} ({grp.reason.slice(0, 28)})
                  </button>
                ))}
              </div>
            )}
          </div>
          <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: "0.5rem" }}>
            {attentionData.items.slice(0, 5).map((it) => (
              <li key={it.expenseId} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap", borderBottom: "1px solid var(--border)", paddingBottom: "0.4rem" }}>
                <div>
                  <strong>{it.vendorName}</strong> — {it.total ? `₹${it.total}` : "—"}
                  {Array.isArray(it.reasons) && it.reasons.length > 0 ? (
                    <ul className="muted" style={{ fontSize: "0.85rem", margin: "0.2rem 0 0 1.1rem", padding: 0 }}>
                      {it.reasons.map((r, idx) => (
                        <li key={`${r.code || "r"}-${idx}`}>{r.humanSentence || r.code}</li>
                      ))}
                    </ul>
                  ) : (
                    <div className="muted" style={{ fontSize: "0.85rem" }}>{it.reason}</div>
                  )}
                </div>
                <div style={{ display: "flex", gap: "0.4rem" }}>
                  <button type="button" className="btn btn-primary" disabled={autopilotBusy} onClick={() => handleBulkAttention([it.expenseId], "confirm")}>
                    Confirm
                  </button>
                  <button type="button" className="btn btn-secondary" onClick={() => onOpenExpense?.(it.expenseId)}>
                    Edit
                  </button>
                  <button type="button" className="btn btn-secondary" disabled={autopilotBusy} onClick={() => handleBulkAttention([it.expenseId], "dismiss")}>
                    Dismiss
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card" aria-label="Your tools">
        <div className="section-header" style={{ alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem", marginBottom: "0.75rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.05rem" }}>Your tools</h2>
          <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
            {(tilePrefs.hidden || []).length > 0 && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  const next = { ...tilePrefs, hidden: [] };
                  setTilePrefs(next);
                  saveTilePrefs(userKey, next);
                }}
              >
                Show hidden ({tilePrefs.hidden.length})
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setEditingTiles((e) => !e)}
            >
              {editingTiles ? "Done" : "Customize"}
            </button>
          </div>
        </div>

        {loading && !summary ? (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(min(230px, 100%), 1fr))", gap: "0.75rem" }}>
            {Array.from({ length: 4 }).map((_, i) => <SkeletonCard key={i} lines={2} />)}
          </div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(min(230px, 100%), 1fr))", gap: "0.75rem" }}>
            {computeOrderedVisibleTiles(tilePrefs, acctType, buysCredit).map((tile) => {
              const isPinned = (tilePrefs.pinned || []).includes(tile.id);
              const attCount = attentionData?.total ?? needsReviewCount ?? 0;
              const apHandled = autopilotMeta?.metrics?.handledThisWeek ?? autopilotMeta?.metrics?.autoApprovedCount ?? 0;
              const expWithin = warrantySummary?.expiringWithin30Days ?? 0;
              const warTotal = warrantySummary?.active ?? 0;
              const subUpcoming = subsSummary?.upcoming7DaysCount ?? subsSummary?.activeCount ?? 0;
              const priceChanges = priceItems.filter((p) => Number(p.latestDeltaPct || 0) !== 0).length;
              const budgetTotal = budgetStatus?.items?.length ?? 0;
              const budgetOver = (budgetStatus?.items || []).filter((b) => Number(b.pctUsed || 0) >= 100).length;
              const taxTotal = summary?.currencies?.[0]?.totalTax || "0.00";

              let statusLine = tile.actionLabel;
              if (tile.id === "bills_waiting") {
                statusLine = attCount > 0 ? `${attCount} need you` : "All caught up — 0 waiting";
              } else if (tile.id === "autopilot") {
                statusLine = `${apHandled} bills handled this week`;
              } else if (tile.id === "add_bills") {
                statusLine = "Upload, photo, or batch";
              } else if (tile.id === "due_suppliers") {
                statusLine = "Track supplier credit & due dates";
              } else if (tile.id === "gst") {
                statusLine = `₹${taxTotal} tax this month`;
              } else if (tile.id === "export_pack") {
                statusLine = "Prepare this month's pack";
              } else if (tile.id === "budgets") {
                statusLine = budgetTotal > 0 ? `${budgetTotal - budgetOver} on track, ${budgetOver} over` : "Auto-budget ready";
              } else if (tile.id === "subscriptions") {
                statusLine = subUpcoming > 0 ? `${subUpcoming} active / upcoming` : "No renewals yet. Added automatically.";
              } else if (tile.id === "warranty") {
                statusLine = warTotal > 0 ? `${expWithin} expiring in 30 days` : "No warranties yet. Added from bills.";
              } else if (tile.id === "prices") {
                statusLine = priceChanges > 0 ? `${priceChanges} price changes` : "Watching supplier item prices";
              } else if (tile.id === "insights") {
                statusLine = guidance?.message || "Spot spending spikes and repeats";
              } else if (tile.id === "assistant") {
                statusLine = "Ask about your bills";
              } else if (tile.id === "telegram") {
                statusLine = "Connect or manage your bot";
              }

              return (
                <div
                  key={tile.id}
                  className="subcard"
                  style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: "0.5rem", minWidth: 0 }}
                >
                  <div>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "0.4rem" }}>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: "0.45rem", fontWeight: 600 }}>
                        <Icon name={tile.icon} size={16} />
                        <span>{tile.label}</span>
                      </span>
                      {isPinned && <span className="muted" style={{ fontSize: "0.75rem" }}>Pinned</span>}
                    </div>
                    <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.85rem" }}>
                      {error && !summary ? (
                        <button type="button" className="link-btn" onClick={loadSummary}>Retry</button>
                      ) : (
                        statusLine
                      )}
                    </p>
                  </div>

                  {tile.id === "assistant" && !editingTiles ? (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        setQuickAsk("");
                        onNavigate?.("assistant");
                      }}
                      style={{ display: "flex", gap: "4px" }}
                    >
                      <input
                        type="text"
                        placeholder="Ask..."
                        aria-label="Quick question for Assistant"
                        value={quickAsk}
                        onChange={(e) => setQuickAsk(e.target.value)}
                        style={{ minWidth: 0, flex: 1, fontSize: "0.82rem", padding: "4px 8px" }}
                      />
                      <button type="submit" className="btn btn-primary btn-sm">Ask</button>
                    </form>
                  ) : editingTiles ? (
                    <div style={{ display: "flex", gap: "4px", flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => {
                          const curPinned = tilePrefs.pinned || [];
                          const nextPinned = isPinned ? curPinned.filter((id) => id !== tile.id) : [...curPinned, tile.id];
                          const next = { ...tilePrefs, pinned: nextPinned };
                          setTilePrefs(next);
                          saveTilePrefs(userKey, next);
                        }}
                      >
                        {isPinned ? "Unpin" : "Pin"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        aria-label={`Move ${tile.label} up`}
                        onClick={() => {
                          const next = { ...tilePrefs, order: moveTileInOrder(tilePrefs.order, tile.id, "up") };
                          setTilePrefs(next);
                          saveTilePrefs(userKey, next);
                        }}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        aria-label={`Move ${tile.label} down`}
                        onClick={() => {
                          const next = { ...tilePrefs, order: moveTileInOrder(tilePrefs.order, tile.id, "down") };
                          setTilePrefs(next);
                          saveTilePrefs(userKey, next);
                        }}
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => {
                          const next = { ...tilePrefs, hidden: [...(tilePrefs.hidden || []), tile.id] };
                          setTilePrefs(next);
                          saveTilePrefs(userKey, next);
                        }}
                      >
                        Hide
                      </button>
                    </div>
                  ) : (
                    <div>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => onNavigate?.(...tile.target)}
                      >
                        {tile.actionLabel}
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {guidance && guidance.enabled !== false && (
        <section className="card" aria-label="This week spending guidance">
          <div className="section-header" style={{ alignItems: "center", marginBottom: "0.5rem" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap" }}>
              <span className="kpi-icon-chip kpi-icon-primary" aria-hidden="true">
                <Icon name="sparkle" size={16} />
              </span>
              <h2 style={{ margin: 0, fontSize: "1.05rem" }}>This week</h2>
              <StatusBadge
                status={
                  guidance.facts?.headline_status === "NORMAL"
                    ? "CONFIRMED"
                    : guidance.facts?.headline_status === "WATCH"
                      ? "NEEDS_REVIEW"
                      : guidance.facts?.headline_status === "UNUSUAL"
                        ? "FAILED"
                        : "PENDING"
                }
                label={guidance.facts?.headline_status || "LEARNING"}
              />
            </div>

            <div className="button-row" style={{ flexWrap: "wrap" }}>
              {(guidance.facts?.why_bills || []).length > 0 && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  aria-expanded={guidanceWhyOpen}
                  onClick={() => setGuidanceWhyOpen((v) => !v)}
                >
                  {guidanceWhyOpen ? "Hide Why?" : "Why?"}
                </button>
              )}
              {(guidance.facts?.items || [])[0]?.category && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={snoozeBusy}
                  onClick={() => handleSnoozeCategory(guidance.facts.items[0].category)}
                >
                  Snooze {guidance.facts.items[0].category}
                </button>
              )}
            </div>
          </div>

          <p style={{ margin: 0, fontSize: "0.98rem", fontWeight: 500 }}>
            {guidance.message}
          </p>

          {guidanceWhyOpen && (guidance.facts?.why_bills || []).length > 0 && (
            <ul className="issue-list" style={{ marginTop: "0.75rem", marginBottom: 0 }}>
              {guidance.facts.why_bills.map((b) => (
                <li key={b.expenseId || `${b.vendorName}-${b.invoiceDate}`}>
                  <strong>{b.vendorName}</strong>: {b.amountFormatted} ({b.category}, {b.invoiceDate})
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <section className="card">
        <div className="section-header" style={{ alignItems: "center", marginBottom: "1rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.05rem" }}>Period &amp; Filters</h2>

          <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
          <label htmlFor="dash-preset" className="sr-only">
            Date range preset
          </label>
          <select
            id="dash-preset"
            className="select-input"
            value={preset}
            onChange={(e) => handlePresetChange(e.target.value)}
          >
            <option value="this_month">This Month</option>
            <option value="last_month">Last Month</option>
            <option value="this_fy">This FY (Apr-Mar)</option>
            <option value="custom">Custom Range</option>
          </select>

          <label htmlFor="dash-from" className="muted" style={{ margin: 0 }}>
            From
          </label>
          <input
            id="dash-from"
            type="date"
            className="select-input"
            value={fromDate}
            onChange={(e) => {
              setPreset("custom");
              setFromDate(e.target.value);
            }}
          />

          <label htmlFor="dash-to" className="muted" style={{ margin: 0 }}>
            To
          </label>
          <input
            id="dash-to"
            type="date"
            className="select-input"
            value={toDate}
            onChange={(e) => {
              setPreset("custom");
              setToDate(e.target.value);
            }}
          />

          <label className="checkbox-inline">
            <input
              type="checkbox"
              checked={includeUnreviewed}
              onChange={(e) => setIncludeUnreviewed(e.target.checked)}
            />
            <span>Include NEEDS_REVIEW</span>
          </label>
        </div>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      {summary?.excludedNeedsReviewCount > 0 && (
        <div className="alert alert-info banner-row" role="status">
          <span>
            <strong>Review Notice:</strong> {summary.reviewNotice}.
          </span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onOpenReviewQueue}>
            Open Review Queue
          </button>
        </div>
      )}

      {loading && !summary ? (
        <p className="muted">Loading dashboard metrics...</p>
      ) : !summary ? (
        <p className="muted">No analytics data available.</p>
      ) : (
        <>
          {currencies.map((curStats) => {
            const delta = getDeltaMeta(curStats);
            const curMonthly = (summary?.byMonth || [])
              .filter((r) => r.currency === curStats.currency)
              .map((r) => r.totalSpend);
            return (
            <div key={curStats.currency} style={{ marginBottom: "1.25rem" }}>
              {currencies.length > 1 && (
                <h3 style={{ marginBottom: "0.5rem" }}>Currency: {curStats.currency}</h3>
              )}
              <div className="kpi-grid">
                <div className="kpi-card">
                  <div className="kpi-card-top">
                    <span className="kpi-icon-chip kpi-icon-primary">
                      <Icon name="expenses" size={16} />
                    </span>
                    <div className="kpi-label">Net Spend ({curStats.currency})</div>
                  </div>
                  <div className="kpi-value-row">
                    <div className="kpi-value">
                      {curStats.currency} {curStats.netSpend ?? curStats.totalSpend}
                    </div>
                    <MiniSparkline values={curMonthly} />
                  </div>
                  <div className="kpi-sub">
                    {Number(curStats.creditNotesTotal || 0) > 0
                      ? `Gross ${curStats.currency} ${curStats.grossSpend} − Credits ${curStats.currency} ${curStats.creditNotesTotal} · `
                      : ""}
                    <span className={`delta-chip delta-chip-${delta.tone}`}>{delta.text}</span>
                  </div>
                </div>

                <div className="kpi-card">
                  <div className="kpi-card-top">
                    <span className="kpi-icon-chip kpi-icon-info">
                      <Icon name="receipts" size={16} />
                    </span>
                    <div className="kpi-label">Receipts Included</div>
                  </div>
                  <div className="kpi-value">{curStats.expenseCount}</div>
                  <div className="kpi-sub">
                    Prev period: {curStats.previousExpenseCount}
                  </div>
                </div>

                <div className="kpi-card">
                  <div className="kpi-card-top">
                    <span className="kpi-icon-chip kpi-icon-teal">
                      <Icon name="prices" size={16} />
                    </span>
                    <div className="kpi-label">Average Bill</div>
                  </div>
                  <div className="kpi-value">
                    {curStats.currency} {curStats.averageBill}
                  </div>
                  <div className="kpi-sub">
                    Uncategorised in period: {summary.uncategorisedCount}
                  </div>
                </div>

                <div className="kpi-card">
                  <div className="kpi-card-top">
                    <span className="kpi-icon-chip kpi-icon-warning">
                      <Icon name="review" size={16} />
                    </span>
                    <div className="kpi-label">Needs Review Backlog</div>
                  </div>
                  <div className="kpi-value">{summary.reviewBacklogCount}</div>
                  <div className="kpi-sub">
                    <button
                      type="button"
                      className="link-btn"
                      onClick={onOpenReviewQueue}
                    >
                      Go to Review Queue &rarr;
                    </button>
                  </div>
                </div>

                <div className="kpi-card">
                  <div className="kpi-card-top">
                    <span className="kpi-icon-chip kpi-icon-primary">
                      <Icon name="gst" size={16} />
                    </span>
                    <div className="kpi-label">Extracted Tax / GST ({curStats.currency})</div>
                  </div>
                  <div className="kpi-value">
                    {curStats.currency} {curStats.totalTax}
                  </div>
                  <div className="kpi-sub">
                    <button type="button" className="link-btn" onClick={onOpenGstReport}>
                      Open GST Report &rarr;
                    </button>
                  </div>
                </div>

                {reimbursableByCur.get(curStats.currency) && (
                  <div className="kpi-card">
                    <div className="kpi-card-top">
                      <span className="kpi-icon-chip kpi-icon-teal">
                        <Icon name="tag" size={16} />
                      </span>
                      <div className="kpi-label">Reimbursable ({curStats.currency})</div>
                    </div>
                    <div className="kpi-value">
                      {curStats.currency} {reimbursableByCur.get(curStats.currency).totalSpend}
                    </div>
                    <div className="kpi-sub">
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => onFilterExpenses({ reimbursable: "true" })}
                      >
                        {reimbursableByCur.get(curStats.currency).count} item(s) &rarr;
                      </button>
                    </div>
                  </div>
                )}

                {summary.refunds && (
                  <div className="kpi-card">
                    <div className="kpi-card-top">
                      <span className="kpi-icon-chip kpi-icon-warning">
                        <Icon name="refund" size={16} />
                      </span>
                      <div className="kpi-label">Pending Refunds ({summary.refunds.currency})</div>
                    </div>
                    <div className="kpi-value">
                      {summary.refunds.currency} {summary.refunds.pendingAmount}
                    </div>
                    <div className="kpi-sub">
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => onFilterExpenses({ refundStatus: "PENDING" })}
                      >
                        {summary.refunds.pendingCount} pending ({summary.refunds.overdueCount} overdue) &rarr;
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </div>
            );
          })}

          <div className="dashboard-two-col">
            <div className="subcard">
              <div className="section-header" style={{ marginBottom: "0.75rem" }}>
                <h3 style={{ margin: 0, fontSize: "1rem" }}>Recent receipts</h3>
                <button
                  type="button"
                  className="link-btn"
                  onClick={() => onFilterExpenses({})}
                >
                  View all &rarr;
                </button>
              </div>
              {recentExpenses.length === 0 ? (
                <p className="muted" style={{ margin: 0 }}>
                  No recent receipts yet. Upload a bill to see it here.
                </p>
              ) : (
                <ul className="recent-list">
                  {recentExpenses.map((exp) => (
                    <li key={exp.expenseId} className="recent-item">
                      <div className="recent-item-left">
                        <ShopAvatar name={exp.vendorName || "Unknown"} size="sm" />
                        <div className="recent-item-meta">
                          <button
                            type="button"
                            className="recent-vendor-btn"
                            onClick={() => onOpenExpense && onOpenExpense(exp.expenseId)}
                          >
                            {exp.vendorName || "Unknown vendor"}
                          </button>
                          <span className="recent-item-date">
                            {exp.invoiceDate || exp.createdAt?.slice(0, 10) || "—"}
                          </span>
                        </div>
                      </div>
                      <div className="recent-item-right">
                        <span className="recent-item-amount money">
                          {exp.currency || "INR"} {exp.total ?? "0.00"}
                        </span>
                        <StatusBadge status={exp.status} />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="subcard">
              <div className="section-header" style={{ marginBottom: "0.75rem" }}>
                <h3 style={{ margin: 0, fontSize: "1rem" }}>Needs attention</h3>
              </div>
              {attentionItems.length === 0 ? (
                <div className="all-caught-up">
                  <span className="kpi-icon-chip kpi-icon-teal">
                    <Icon name="check" size={16} />
                  </span>
                  <div>
                    <strong>All caught up</strong>
                    <p className="muted" style={{ margin: "2px 0 0" }}>
                      No overdue refunds, expiring warranties, or review items right now.
                    </p>
                  </div>
                </div>
              ) : (
                <ul className="attention-list">
                  {attentionItems.map((item) => (
                    <li key={item.id} className="attention-item">
                      <span className={`kpi-icon-chip kpi-icon-${item.tone}`}>
                        <Icon name={item.icon} size={15} />
                      </span>
                      <span className="attention-label">{item.label}</span>
                      <button type="button" className="link-btn" onClick={item.onClick}>
                        {item.cta} &rarr;
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          {topBudgets.length > 0 && (
            <div className="card" style={{ background: "#f9fafb", marginBottom: "1.25rem" }}>
              <div className="section-header" style={{ marginBottom: "0.65rem" }}>
                <h3 style={{ margin: 0, fontSize: "1rem" }}>
                  Top Budgets ({budgetStatus.month})
                </h3>
                {typeof onOpenBudgets === "function" && (
                  <button
                    type="button"
                    className="link-btn"
                    onClick={onOpenBudgets}
                  >
                    Manage Budgets &rarr;
                  </button>
                )}
              </div>
              <div className="insights-list">
                {topBudgets.map((b) => {
                  const pctCapped = Math.min(100, Math.max(0, Number(b.percent || 0)));
                  const fillClass =
                    b.status === "EXCEEDED"
                      ? "budget-fill-exceeded"
                      : b.status === "NEAR"
                        ? "budget-fill-near"
                        : "budget-fill-ok";
                  return (
                    <div key={b.budgetKey}>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          fontSize: "0.85rem",
                          marginBottom: "0.25rem",
                        }}
                      >
                        <span>
                          <strong>{b.label}</strong> ({b.status})
                        </span>
                        <span>
                          {b.percent}% used, {b.currency} {b.spent} of {b.limit}
                        </span>
                      </div>
                      <div
                        className="budget-progress-track"
                        role="progressbar"
                        aria-label={`${b.label} budget`}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={Math.min(100, Math.round(Number(b.percent || 0)))}
                      >
                        <div
                          className={`budget-progress-fill ${fillClass}`}
                          style={{ width: `${pctCapped}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {warrantySummary && (warrantySummary.active > 0 || warrantySummary.expiringWithin30Days > 0) && (
            <div className="insight-card" style={{ marginBottom: "1rem" }}>
              <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                <h3 style={{ margin: 0, fontSize: "1rem" }}>
                  Warranty Vault — Expiring Soon ({warrantySummary.expiringWithin30Days} in 30d / {warrantySummary.active} active)
                </h3>
                {typeof onOpenWarranty === "function" && (
                  <button type="button" className="link-btn" onClick={onOpenWarranty}>
                    Open Warranty Vault &rarr;
                  </button>
                )}
              </div>
              {(warrantySummary.expiringSoon || []).length === 0 ? (
                <p className="muted" style={{ margin: 0 }}>
                  {warrantySummary.active} active warrant{warrantySummary.active === 1 ? "y" : "ies"} — none expiring in the next 30 days.
                </p>
              ) : (
                <ul className="issue-list">
                  {warrantySummary.expiringSoon.map((w) => (
                    <li key={w.warrantyId}>
                      <strong>{w.itemDescription}</strong> ({w.vendorName || "Unknown"}) — expires{" "}
                      <strong>{w.expiresOn}</strong> ({w.daysLeft} day{w.daysLeft === 1 ? "" : "s"} left)
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {(() => {
            const currentMonthPrefix = fromDate.slice(0, 7);
            const changedThisMonth = priceItems.filter(
              (it) =>
                !it.ignored &&
                String(it.lastDate || "").startsWith(currentMonthPrefix) &&
                it.changePercent !== null &&
                it.changePercent !== undefined &&
                Math.abs(Number(it.changePercent)) >= 5
            );
            if (changedThisMonth.length === 0) return null;
            return (
              <div className="insight-card" style={{ marginBottom: "1rem" }}>
                <div className="section-header" style={{ marginBottom: "0.5rem" }}>
                  <h3 style={{ margin: 0, fontSize: "1rem" }}>
                    Price changes this month ({changedThisMonth.length})
                  </h3>
                  {typeof onOpenPrices === "function" && (
                    <button type="button" className="link-btn" onClick={onOpenPrices}>
                      Open Price Watch &rarr;
                    </button>
                  )}
                </div>
                <ul className="issue-list">
                  {changedThisMonth.slice(0, 5).map((it) => (
                    <li key={it.itemKey}>
                      <strong>{it.displayName}</strong> at {it.lastVendorKey || "vendor"}:{" "}
                      {it.currency || "INR"} {it.latestUnitPrice} ({it.baseUnitLabel},{" "}
                      {Number(it.changePercent) > 0 ? "+" : ""}
                      {it.changePercent}%)
                    </li>
                  ))}
                </ul>
              </div>
            );
          })()}

          {subsSummary && subsSummary.activeCount > 0 && (
            <div className="insight-card" style={{ marginBottom: "1rem" }}>
              <div className="section-header" style={{ marginBottom: "0.45rem" }}>
                <h3 style={{ margin: 0, fontSize: "1rem" }}>
                  Recurring spend ({subsSummary.activeCount} active subscription{subsSummary.activeCount === 1 ? "" : "s"})
                </h3>
                {typeof onOpenSubscriptions === "function" && (
                  <button type="button" className="link-btn" onClick={onOpenSubscriptions}>
                    Manage Subscriptions &rarr;
                  </button>
                )}
              </div>
              <div className="button-row" style={{ flexWrap: "wrap", gap: "1rem" }}>
                {(subsSummary.currencies || []).map((c) => (
                  <span key={c.currency}>
                    <strong>
                      {c.currency} {c.monthlyCommittedTotal}/mo
                    </strong>{" "}
                    ({c.currency} {c.yearlyTotal}/yr)
                  </span>
                ))}
                {subsSummary.upcomingCount > 0 && (
                  <span className="muted" style={{ margin: 0 }}>
                    · {subsSummary.upcomingCount} renewing in next 30 days
                  </span>
                )}
              </div>
            </div>
          )}

          {summary.expenseCount === 0 ? (
            <div className="alert alert-info">
              No VALIDATED or CONFIRMED expenses matched {summary.period.from} to{" "}
              {summary.period.to}.
            </div>
          ) : (
            <>
              <div
                className="section-header"
                style={{ marginBottom: "0.75rem", alignItems: "center" }}
              >
                <div className="button-row" role="group" aria-label="Group primary chart by">
                  {[
                    { id: "category", label: "By Category" },
                    { id: "tag", label: "By Tag" },
                    { id: "type", label: "By Type" },
                  ].map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={`btn btn-sm ${
                        groupBy === opt.id ? "btn-primary" : "btn-secondary"
                      }`}
                      aria-pressed={groupBy === opt.id}
                      onClick={() => setGroupBy(opt.id)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>

              {groupBy === "tag" && summary.tagOverlapNote && (
                <div className="alert alert-info" role="note" style={{ marginBottom: "0.85rem" }}>
                  {summary.byTagOverlapMessage ||
                    "Expenses with multiple tags are counted in each tag total, so tag totals can exceed overall spend."}
                </div>
              )}

              <div className="charts-grid">
                {groupBy === "category" &&
                  (categoryByCurrency.length > 0
                    ? categoryByCurrency
                    : [[primaryCurrency, []]]
                  ).map(([cur, rows]) => (
                    <AccessibleChart
                      key={`cat-${cur}`}
                      title={`Spend by Category (${cur}) — click slice to view expenses`}
                      type="donut"
                      data={rows}
                      labelKey="category"
                      valueKey="totalSpend"
                      currency={cur}
                      valueLabel="Spend"
                      onItemClick={(catLabel) =>
                        onFilterExpenses({
                          category:
                            catLabel === "Uncategorised" ? "__UNCATEGORISED__" : catLabel,
                        })
                      }
                    />
                  ))}

                {groupBy === "tag" &&
                  (tagByCurrency.length > 0 ? tagByCurrency : [[primaryCurrency, []]]).map(
                    ([cur, rows]) => (
                      <AccessibleChart
                        key={`tag-${cur}`}
                        title={`Top 10 Tags (${cur}) — click bar to filter`}
                        type="bar"
                        data={rows}
                        labelKey="tag"
                        valueKey="totalSpend"
                        currency={cur}
                        valueLabel="Spend"
                        onItemClick={(tagLabel) =>
                          onFilterExpenses({ tags: [tagLabel] })
                        }
                      />
                    )
                  )}

                {groupBy === "type" &&
                  (typeByCurrency.length > 0 ? typeByCurrency : [[primaryCurrency, []]]).map(
                    ([cur, rows]) => (
                      <AccessibleChart
                        key={`type-${cur}`}
                        title={`Spend by Type (${cur}) — click bar to filter`}
                        type="bar"
                        data={rows}
                        labelKey="type"
                        valueKey="totalSpend"
                        currency={cur}
                        valueLabel="Spend"
                        onItemClick={(tpLabel) =>
                          onFilterExpenses({ type: tpLabel })
                        }
                      />
                    )
                  )}

              {(monthlyByCurrency.length > 0 ? monthlyByCurrency : [[primaryCurrency, []]]).map(
                ([cur, rows]) => (
                  <AccessibleChart
                    key={`month-${cur}`}
                    title={`Monthly Spend Trend (${cur})`}
                    type="area"
                    data={rows}
                    labelKey="month"
                    valueKey="totalSpend"
                    currency={cur}
                    valueLabel="Monthly Spend"
                  />
                )
              )}

              {(topVendorsByCurrency.length > 0 ? topVendorsByCurrency : [[primaryCurrency, []]]).map(
                ([cur, rows]) => (
                  <AccessibleChart
                    key={`vendor-${cur}`}
                    title={`Top 10 Vendors (${cur}) — click bar to filter`}
                    type="bar"
                    data={rows}
                    labelKey="vendorName"
                    valueKey="totalSpend"
                    currency={cur}
                    valueLabel="Vendor Spend"
                    onItemClick={(_name, row) =>
                      onFilterExpenses({ vendor: row.vendorName || row.vendorKey })
                    }
                  />
                )
              )}

              {(paymentMethodByCurrency.length > 0 ? paymentMethodByCurrency : [[primaryCurrency, []]]).map(
                ([cur, rows]) => (
                  <AccessibleChart
                    key={`pm-${cur}`}
                    title={`Spend by Payment Method (${cur}) — click bar to filter`}
                    type="bar"
                    data={rows}
                    labelKey="paymentMethod"
                    valueKey="totalSpend"
                    currency={cur}
                    valueLabel="Spend"
                    onItemClick={(pmLabel) =>
                      onFilterExpenses({ paymentMethod: pmLabel })
                    }
                  />
                )
              )}
            </div>
          </>
          )}
        </>
      )}
      </section>
    </div>
  );
}
