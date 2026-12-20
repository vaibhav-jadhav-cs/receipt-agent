import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchAuthSession, getCurrentUser, signOut } from "aws-amplify/auth";
import { getMissingEnvVars } from "./aws-config";
import {
  getAnalyticsSummary,
  getInsights,
  getMyPrefs,
  getMySetup,
  listExpenses,
  reEvaluateAutopilot,
  updateMySetup,
} from "./api/client";
import AppShell from "./components/AppShell";
import CommandPalette from "./components/CommandPalette";
import { SkeletonCard } from "./components/Skeleton";
import Login from "./pages/Login";
import { shouldShowWizardOnLogin } from "./utils/setupUi";
import { readUiPref, resolveLegacyNavigation, writeUiPref } from "./utils/navigation";
import { swrFetch } from "./utils/swrCache";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const AddBillsHub = lazy(() => import("./pages/AddBillsHub"));
const BillsHub = lazy(() => import("./pages/BillsHub"));
const ReportsHub = lazy(() => import("./pages/ReportsHub"));
const Chat = lazy(() => import("./pages/Chat"));
const Settings = lazy(() => import("./pages/Settings"));
const Warranty = lazy(() => import("./pages/Warranty"));
const Autopilot = lazy(() => import("./pages/Autopilot"));
const Welcome = lazy(() => import("./pages/Welcome"));
const ReceiptDetail = lazy(() => import("./pages/ReceiptDetail"));
const ExpenseReview = lazy(() => import("./pages/ExpenseReview"));

const PAGE_TITLES = {
  home: "Home",
  add: "Add bills",
  bills: "Bills",
  reports: "Reports",
  assistant: "Assistant",
  settings: "Settings",
  warranty: "Warranty Vault",
  autopilot: "Autopilot Activity",
  welcome: "Welcome Setup",
  receiptDetail: "Receipt Detail",
  expenseReview: "Expense Review",
};

function resolveInitialNav() {
  if (typeof window === "undefined") return { page: "home", tab: null };
  if (window.location.pathname === "/welcome") return { page: "welcome", tab: null };
  return resolveLegacyNavigation(null, window.location.search);
}

export default function App() {
  const initialNav = useMemo(() => resolveInitialNav(), []);
  const [user, setUser] = useState(null);
  const [checkingAuth, setCheckingAuth] = useState(true);
  const [activePage, setActivePage] = useState(initialNav.page);
  const [addTab, setAddTab] = useState(() => initialNav.tab || readUiPref("ra_tab_add", "single"));
  const [billsTab, setBillsTab] = useState(() => initialNav.tab || readUiPref("ra_tab_bills", "all"));
  const [reportsTab, setReportsTab] = useState(() => initialNav.tab || readUiPref("ra_tab_reports", "summary"));
  const [reportsSubSection, setReportsSubSection] = useState(initialNav.subSection || "monthly");
  const [selectedReceiptId, setSelectedReceiptId] = useState("");
  const [selectedExpenseId, setSelectedExpenseId] = useState("");
  const [reviewQueueIds, setReviewQueueIds] = useState([]);
  const [needsReviewCount, setNeedsReviewCount] = useState(0);
  const [activeInsightsCount, setActiveInsightsCount] = useState(0);
  const [expensesFilter, setExpensesFilter] = useState(null);
  const [setupInfo, setSetupInfo] = useState(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [paletteExpenses, setPaletteExpenses] = useState([]);
  const searchInputRef = useRef(null);
  const gPendingRef = useRef(false);

  const missingEnv = getMissingEnvVars();

  const refreshCounts = useCallback(async () => {
    try {
      const [expRes, insRes] = await Promise.allSettled([
        listExpenses({ status: "NEEDS_REVIEW", limit: 1 }),
        getInsights(),
      ]);
      if (expRes.status === "fulfilled") {
        setNeedsReviewCount(expRes.value.counts?.NEEDS_REVIEW || 0);
      }
      if (insRes.status === "fulfilled") {
        setActiveInsightsCount(insRes.value.activeCount ?? (insRes.value.insights || []).length);
      }
    } catch {
      // Non-fatal; badge updates on next load.
    }
  }, []);

  const handleCountsChange = useCallback((counts) => {
    if (counts && typeof counts.NEEDS_REVIEW === "number") {
      setNeedsReviewCount(counts.NEEDS_REVIEW);
    }
  }, []);

  const checkAuth = useCallback(async () => {
    if (missingEnv.length > 0) {
      setCheckingAuth(false);
      return;
    }
    setCheckingAuth(true);
    try {
      const current = await getCurrentUser();
      const session = await fetchAuthSession();
      const email = session.tokens?.idToken?.payload?.email || current.username;
      setUser({ ...current, email });
      getMyPrefs().catch(() => {});
      const [setupRes] = await Promise.all([
        getMySetup().catch(() => null),
        refreshCounts(),
      ]);
      if (setupRes) {
        setSetupInfo(setupRes);
        if (shouldShowWizardOnLogin(setupRes)) {
          setActivePage("welcome");
        }
      }
    } catch {
      setUser(null);
    } finally {
      setCheckingAuth(false);
    }
  }, [missingEnv.length, refreshCounts]);

  useEffect(() => {
    checkAuth();
  }, [checkAuth]);

  const handleNavigate = useCallback((targetPage, explicitTab = null) => {
    const resolved = resolveLegacyNavigation(targetPage, "");
    const page = resolved.page;
    const tab = explicitTab || resolved.tab;
    if (page === "add" && tab) {
      setAddTab(tab);
      writeUiPref("ra_tab_add", tab);
    } else if (page === "bills") {
      if (tab) {
        setBillsTab(tab);
        writeUiPref("ra_tab_bills", tab);
      }
      if (targetPage === "bills" || targetPage === "expenses") {
        setExpensesFilter(null);
      }
    } else if (page === "reports" && tab) {
      setReportsTab(tab);
      writeUiPref("ra_tab_reports", tab);
      if (resolved.subSection) {
        setReportsSubSection(resolved.subSection);
      }
    }
    setActivePage(page);
  }, []);

  const handlePrefetchPage = useCallback((pageId) => {
    if (pageId === "home") {
      swrFetch("analytics:this_month", () => getAnalyticsSummary({}), { maxAgeMs: 20000 }).catch(() => {});
    } else if (pageId === "bills") {
      swrFetch("bills:recent", () => listExpenses({ limit: 20 }), { maxAgeMs: 20000 }).catch(() => {});
    }
  }, []);

  // Global keyboard shortcuts: Ctrl/Cmd+K, /, ?, g+h/b/r
  useEffect(() => {
    if (!user) return undefined;
    function onKeyDown(e) {
      const tag = String(e.target?.tagName || "").toLowerCase();
      const inInput = tag === "input" || tag === "textarea" || tag === "select" || e.target?.isContentEditable;

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((p) => !p);
        listExpenses({ limit: 25 })
          .then((r) => setPaletteExpenses(r?.expenses || r?.items || []))
          .catch(() => {});
        return;
      }
      if (inInput) return;

      if (e.key === "/") {
        e.preventDefault();
        searchInputRef.current?.focus();
      } else if (e.key === "?") {
        e.preventDefault();
        setShortcutsOpen((p) => !p);
      } else if (e.key.toLowerCase() === "g") {
        gPendingRef.current = true;
        setTimeout(() => {
          gPendingRef.current = false;
        }, 800);
      } else if (gPendingRef.current) {
        const k = e.key.toLowerCase();
        gPendingRef.current = false;
        if (k === "h") handleNavigate("home");
        else if (k === "b") handleNavigate("bills");
        else if (k === "r") handleNavigate("reports");
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [user, handleNavigate]);

  useEffect(() => {
    if (typeof window !== "undefined" && activePage !== "bills" && window.location.search) {
      window.history.replaceState(null, "", window.location.pathname);
    }
    if (typeof document !== "undefined") {
      if (!user) {
        document.title = "Receipt Agent — Sign In";
      } else {
        const label = PAGE_TITLES[activePage] || "Bills";
        document.title = `Receipt Agent — ${label}`;
      }
    }
  }, [activePage, user]);

  async function handleSignOut() {
    await signOut();
    setUser(null);
    setSelectedReceiptId("");
    setSelectedExpenseId("");
    setReviewQueueIds([]);
    setNeedsReviewCount(0);
    setActiveInsightsCount(0);
    setExpensesFilter(null);
    setActivePage("home");
  }

  function openReceiptDetail(receiptId) {
    setSelectedReceiptId(receiptId);
    setActivePage("receiptDetail");
  }

  function openExpenseReview(expenseId, queueIds = []) {
    setSelectedExpenseId(expenseId);
    if (queueIds.length > 0) {
      setReviewQueueIds(queueIds);
    }
    setActivePage("expenseReview");
  }

  function openFilteredExpenses(filter) {
    setExpensesFilter({ ...filter, _ts: Date.now() });
    setBillsTab("all");
    setActivePage("bills");
  }

  const paletteItems = useMemo(() => {
    const base = [
      { id: "act-add", label: "Add bill", subtitle: "Action", action: () => handleNavigate("add", "single") },
      { id: "act-check", label: "Check my waiting bills", subtitle: "Action", action: () => reEvaluateAutopilot(true).then(() => handleNavigate("autopilot")).catch(() => handleNavigate("autopilot")) },
      { id: "act-ca", label: "Download CA pack", subtitle: "Action", action: () => handleNavigate("reports", "export") },
      { id: "nav-home", label: "Home", subtitle: "Overview (g h)", action: () => handleNavigate("home") },
      { id: "nav-autopilot", label: "Autopilot", subtitle: "Overview", action: () => handleNavigate("autopilot") },
      { id: "nav-insights", label: "Insights", subtitle: "Overview", action: () => handleNavigate("insights") },
      { id: "nav-batches", label: "Batches", subtitle: "Bills > Batches", action: () => handleNavigate("batches") },
      { id: "nav-bills", label: "Bills", subtitle: "All bills (g b)", action: () => handleNavigate("bills", "all") },
      { id: "nav-attn", label: "Bills — Needs attention", subtitle: `${needsReviewCount} waiting`, action: () => handleNavigate("bills", "attention") },
      { id: "nav-due", label: "Due to suppliers", subtitle: "Money > Waiting for payment", action: () => handleNavigate("payables") },
      { id: "nav-reports", label: "Reports", subtitle: "Money (g r)", action: () => handleNavigate("reports", "summary") },
      { id: "nav-gst", label: "GST", subtitle: "Reports > GST", action: () => handleNavigate("gst") },
      { id: "nav-export", label: "Export and CA pack", subtitle: "Reports > Export", action: () => handleNavigate("export") },
      { id: "nav-budgets", label: "Budgets", subtitle: "Money > Budgets", action: () => handleNavigate("budgets") },
      { id: "nav-subs", label: "Subscriptions", subtitle: "Money > Subscriptions", action: () => handleNavigate("subscriptions") },
      { id: "nav-prices", label: "Price watch", subtitle: "Reports > Price watch", action: () => handleNavigate("prices") },
      { id: "nav-chat", label: "Assistant (Chat)", subtitle: "Ask about bills", action: () => handleNavigate("assistant") },
      { id: "nav-warranty", label: "Warranty vault", subtitle: "Assistant & More", action: () => handleNavigate("warranty") },
      { id: "nav-telegram", label: "Telegram and channels", subtitle: "Settings > Contact", action: () => handleNavigate("telegram") },
      { id: "nav-settings", label: "Settings (My setup)", subtitle: "Preferences", action: () => handleNavigate("settings") },
    ];
    const billItems = paletteExpenses.map((e) => ({
      id: `exp-${e.expenseId}`,
      label: `${e.vendorName || "Unknown supplier"} — ₹${e.total || "0"}`,
      subtitle: e.invoiceDate || "",
      keywords: `${e.category || ""} ${e.invoiceNumber || ""}`,
      action: () => openExpenseReview(e.expenseId),
    }));
    return [...base, ...billItems];
  }, [handleNavigate, needsReviewCount, paletteExpenses]);

  if (missingEnv.length > 0) {
    return (
      <main className="container">
        <div className="card">
          <h1>Receipt Agent</h1>
          <div className="alert alert-error">
            Missing frontend environment configuration:{" "}
            <code>{missingEnv.join(", ")}</code>. Copy <code>.env.example</code> to{" "}
            <code>frontend/.env</code> and populate values from your deployed SAM stack
            outputs.
          </div>
        </div>
      </main>
    );
  }

  const buysOnCredit = setupInfo?.setup?.buysOnCredit;
  const showPayablesTab = Boolean(
    setupInfo?.setup?.showAllFeatures ||
      (setupInfo?.setup?.accountType === "BUSINESS" && buysOnCredit !== "NO")
  );

  return (
    <AppShell
      user={user}
      activePage={activePage}
      pageTitle={PAGE_TITLES[activePage] || "Bills"}
      onNavigate={handleNavigate}
      onSearchExpenses={(q) => openFilteredExpenses(q ? { q } : {})}
      onSignOut={handleSignOut}
      needsReviewCount={needsReviewCount}
      activeInsightsCount={activeInsightsCount}
      accountType={setupInfo?.setup?.accountType || "PERSONAL"}
      buysOnCredit={buysOnCredit || "NO"}
      onOpenPalette={() => {
        setPaletteOpen(true);
        listExpenses({ limit: 25 })
          .then((r) => setPaletteExpenses(r?.expenses || r?.items || []))
          .catch(() => {});
      }}
      onPrefetchPage={handlePrefetchPage}
      searchInputRef={searchInputRef}
    >
      <Suspense fallback={<SkeletonCard lines={5} />}>
        {checkingAuth ? (
          <SkeletonCard lines={3} />
        ) : !user ? (
          <Login onAuthSuccess={checkAuth} />
        ) : activePage === "welcome" ? (
          <Welcome
            onComplete={async () => {
              const fresh = await getMySetup().catch(() => null);
              if (fresh) setSetupInfo(fresh);
              setActivePage("home");
            }}
            onSkip={async () => {
              const fresh = await getMySetup().catch(() => null);
              if (fresh) setSetupInfo(fresh);
              setActivePage("home");
            }}
          />
        ) : activePage === "home" ? (
          <Dashboard
            user={user}
            setupInfo={setupInfo}
            needsReviewCount={needsReviewCount}
            onNavigate={handleNavigate}
            onOpenWizard={() => setActivePage("welcome")}
            onSetupUpdated={async () => {
              const fresh = await getMySetup().catch(() => null);
              if (fresh) setSetupInfo(fresh);
            }}
            onFilterExpenses={openFilteredExpenses}
            onOpenUpload={() => handleNavigate("add", "single")}
            onOpenExpense={openExpenseReview}
            onOpenReviewQueue={() => handleNavigate("bills", "attention")}
            onOpenGstReport={() => handleNavigate("reports", "gst")}
            onOpenBudgets={() => handleNavigate("reports", "summary")}
            onOpenWarranty={() => setActivePage("warranty")}
            onOpenPrices={() => handleNavigate("reports", "prices")}
            onOpenSubscriptions={() => handleNavigate("reports", "summary")}
          />
        ) : activePage === "add" ? (
          <AddBillsHub
            activeTab={addTab}
            onTabChange={(t) => {
              setAddTab(t);
              writeUiPref("ra_tab_add", t);
            }}
            onUploadComplete={() => handleNavigate("bills", "all")}
            onOpenReceipt={openReceiptDetail}
            onOpenExpense={openExpenseReview}
            onOpenReviewQueue={() => handleNavigate("bills", "attention")}
          />
        ) : activePage === "bills" ? (
          <BillsHub
            activeTab={billsTab}
            onTabChange={(t) => {
              setBillsTab(t);
              writeUiPref("ra_tab_bills", t);
            }}
            needsReviewCount={needsReviewCount}
            showPayablesTab={showPayablesTab}
            onOpenAdd={() => handleNavigate("add", "single")}
            onSelectReceipt={openReceiptDetail}
            onOpenReview={openExpenseReview}
            onCountsChange={handleCountsChange}
            initialFilter={expensesFilter}
          />
        ) : activePage === "reports" ? (
          <ReportsHub
            activeTab={reportsTab}
            summarySection={reportsSubSection}
            onSummarySectionChange={setReportsSubSection}
            onTabChange={(t) => {
              setReportsTab(t);
              writeUiPref("ra_tab_reports", t);
            }}
            onOpenReview={openExpenseReview}
            onSelectReceipt={openReceiptDetail}
            onOpenMissingBreakup={() => openFilteredExpenses({ missingTaxBreakup: true })}
            onActiveInsightsCountChange={setActiveInsightsCount}
          />
        ) : activePage === "assistant" ? (
          <Chat onOpenReceipt={openReceiptDetail} />
        ) : activePage === "warranty" ? (
          <Warranty onOpenExpense={openExpenseReview} />
        ) : activePage === "autopilot" ? (
          <Autopilot onOpenReviewQueue={() => handleNavigate("bills", "attention")} />
        ) : activePage === "receiptDetail" && selectedReceiptId ? (
          <ReceiptDetail
            receiptId={selectedReceiptId}
            onBack={() => handleNavigate("bills", "files")}
          />
        ) : activePage === "expenseReview" && selectedExpenseId ? (
          <ExpenseReview
            expenseId={selectedExpenseId}
            queueIds={reviewQueueIds}
            onSelectExpense={(nextId) => openExpenseReview(nextId)}
            onBack={() => handleNavigate("bills", "attention")}
            onRefreshCounts={refreshCounts}
          />
        ) : activePage === "settings" ? (
          <Settings
            onAccountDeleted={handleSignOut}
            onRunSetupAgain={() => setActivePage("welcome")}
            onSetupUpdated={async () => {
              const fresh = await getMySetup().catch(() => null);
              if (fresh) setSetupInfo(fresh);
            }}
          />
        ) : (
          <BillsHub
            activeTab={billsTab}
            onTabChange={(t) => setBillsTab(t)}
            needsReviewCount={needsReviewCount}
            showPayablesTab={showPayablesTab}
            onOpenAdd={() => handleNavigate("add", "single")}
            onSelectReceipt={openReceiptDetail}
            onOpenReview={openExpenseReview}
            onCountsChange={handleCountsChange}
            initialFilter={expensesFilter}
          />
        )}
      </Suspense>

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        items={paletteItems}
        onSelect={(item) => item?.action?.()}
      />

      {shortcutsOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Keyboard shortcuts"
          onClick={() => setShortcutsOpen(false)}
        >
          <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 420 }}>
            <div className="modal-header">
              <h3 style={{ margin: 0 }}>Keyboard shortcuts</h3>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setShortcutsOpen(false)}>
                Close
              </button>
            </div>
            <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: "8px" }}>
              <li><code>Ctrl/Cmd + K</code> — Open quick command palette</li>
              <li><code>/</code> — Focus search</li>
              <li><code>g</code> then <code>h</code> — Go to Home</li>
              <li><code>g</code> then <code>b</code> — Go to Bills</li>
              <li><code>g</code> then <code>r</code> — Go to Reports</li>
              <li><code>?</code> — Toggle this cheat sheet</li>
            </ul>
          </div>
        </div>
      )}
    </AppShell>
  );
}
