import { useCallback, useEffect, useState } from "react";
import { fetchAuthSession, getCurrentUser, signOut } from "aws-amplify/auth";
import { getMissingEnvVars } from "./aws-config";
import { getInsights, getMyPrefs, listExpenses } from "./api/client";
import AppShell from "./components/AppShell";
import Login from "./pages/Login";
import Upload from "./pages/Upload";
import Receipts from "./pages/Receipts";
import ReceiptDetail from "./pages/ReceiptDetail";
import Expenses from "./pages/Expenses";
import ReviewQueue from "./pages/ReviewQueue";
import ExpenseReview from "./pages/ExpenseReview";
import Settings from "./pages/Settings";
import Dashboard from "./pages/Dashboard";
import GstReport from "./pages/GstReport";
import Chat from "./pages/Chat";
import Insights from "./pages/Insights";
import Export from "./pages/Export";
import Budgets from "./pages/Budgets";
import Warranty from "./pages/Warranty";
import PriceWatch from "./pages/PriceWatch";
import Reports from "./pages/Reports";
import Subscriptions from "./pages/Subscriptions";

const PAGE_TITLES = {
  dashboard: "Dashboard",
  insights: "Insights",
  upload: "Upload",
  receipts: "Receipts",
  receiptDetail: "Receipt Detail",
  reviewQueue: "Review Queue",
  expenseReview: "Expense Review",
  expenses: "Expenses",
  budgets: "Budgets",
  subscriptions: "Subscriptions",
  prices: "Price Watch",
  gst: "GST Summary",
  warranty: "Warranty Vault",
  reports: "Monthly Reports",
  export: "Export",
  chat: "Chat Assistant",
  settings: "Settings",
};

function resolveInitialPage() {
  if (typeof window === "undefined") return "dashboard";
  const params = new URLSearchParams(window.location.search);
  const explicitPage = params.get("page");
  if (explicitPage === "settings" || explicitPage === "reports" || explicitPage === "prices") {
    return explicitPage;
  }
  if (
    explicitPage === "expenses" ||
    params.has("q") ||
    params.has("tag") ||
    params.has("type") ||
    params.has("reimbursable") ||
    params.has("missingTaxBreakup") ||
    params.has("documentType") ||
    params.has("paymentMethod") ||
    params.has("refundStatus")
  ) {
    return "expenses";
  }
  return "dashboard";
}

export default function App() {
  const [user, setUser] = useState(null);
  const [checkingAuth, setCheckingAuth] = useState(true);
  const [activePage, setActivePage] = useState(resolveInitialPage);
  const [selectedReceiptId, setSelectedReceiptId] = useState("");
  const [selectedExpenseId, setSelectedExpenseId] = useState("");
  const [reviewQueueIds, setReviewQueueIds] = useState([]);
  const [needsReviewCount, setNeedsReviewCount] = useState(0);
  const [activeInsightsCount, setActiveInsightsCount] = useState(0);
  const [expensesFilter, setExpensesFilter] = useState(null);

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
      await refreshCounts();
    } catch {
      setUser(null);
    } finally {
      setCheckingAuth(false);
    }
  }, [missingEnv.length, refreshCounts]);

  useEffect(() => {
    checkAuth();
  }, [checkAuth]);

  useEffect(() => {
    if (typeof window !== "undefined" && activePage !== "expenses" && window.location.search) {
      window.history.replaceState(null, "", window.location.pathname);
    }
    if (typeof document !== "undefined") {
      if (!user) {
        document.title = "Receipt Agent — Sign In";
      } else {
        const label = PAGE_TITLES[activePage] || "Expenses";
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
    setActivePage("dashboard");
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
    setActivePage("expenses");
  }

  function handleNavigate(targetPage) {
    if (targetPage === "receipts") {
      refreshCounts();
    } else if (targetPage === "expenses") {
      setExpensesFilter(null);
    }
    setActivePage(targetPage);
  }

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

  return (
    <AppShell
      user={user}
      activePage={activePage}
      pageTitle={PAGE_TITLES[activePage] || "Expenses"}
      onNavigate={handleNavigate}
      onSearchExpenses={(q) => openFilteredExpenses(q ? { q } : {})}
      onSignOut={handleSignOut}
      needsReviewCount={needsReviewCount}
      activeInsightsCount={activeInsightsCount}
    >
      {checkingAuth ? (
        <div className="card">
          <p className="muted">Checking session...</p>
        </div>
      ) : !user ? (
        <Login onAuthSuccess={checkAuth} />
      ) : activePage === "dashboard" ? (
        <Dashboard
          user={user}
          onFilterExpenses={openFilteredExpenses}
          onOpenUpload={() => setActivePage("upload")}
          onOpenExpense={openExpenseReview}
          onOpenReviewQueue={() => setActivePage("reviewQueue")}
          onOpenGstReport={() => setActivePage("gst")}
          onOpenBudgets={() => setActivePage("budgets")}
          onOpenWarranty={() => setActivePage("warranty")}
          onOpenPrices={() => setActivePage("prices")}
          onOpenSubscriptions={() => setActivePage("subscriptions")}
        />
      ) : activePage === "budgets" ? (
        <Budgets onOpenReviewQueue={() => setActivePage("reviewQueue")} />
      ) : activePage === "warranty" ? (
        <Warranty onOpenExpense={openExpenseReview} />
      ) : activePage === "prices" ? (
        <PriceWatch onOpenExpense={openExpenseReview} />
      ) : activePage === "subscriptions" ? (
        <Subscriptions onOpenExpense={openExpenseReview} />
      ) : activePage === "reports" ? (
        <Reports onOpenExport={() => setActivePage("export")} />
      ) : activePage === "gst" ? (
        <GstReport
          onOpenReview={openExpenseReview}
          onSelectReceipt={openReceiptDetail}
        />
      ) : activePage === "export" ? (
        <Export
          onOpenMissingBreakup={() =>
            openFilteredExpenses({ missingTaxBreakup: true })
          }
        />
      ) : activePage === "chat" ? (
        <Chat onOpenReceipt={openReceiptDetail} />
      ) : activePage === "insights" ? (
        <Insights
          onOpenExpense={openExpenseReview}
          onActiveCountChange={setActiveInsightsCount}
        />
      ) : activePage === "upload" ? (
        <Upload
          onUploadComplete={() => setActivePage("receipts")}
          onOpenReceipt={openReceiptDetail}
          onOpenExpense={openExpenseReview}
        />
      ) : activePage === "receipts" ? (
        <Receipts onSelectReceipt={openReceiptDetail} />
      ) : activePage === "receiptDetail" && selectedReceiptId ? (
        <ReceiptDetail
          receiptId={selectedReceiptId}
          onBack={() => setActivePage("receipts")}
        />
      ) : activePage === "reviewQueue" ? (
        <ReviewQueue
          onOpenReview={openExpenseReview}
          onCountsChange={handleCountsChange}
        />
      ) : activePage === "expenseReview" && selectedExpenseId ? (
        <ExpenseReview
          expenseId={selectedExpenseId}
          queueIds={reviewQueueIds}
          onSelectExpense={(nextId) => openExpenseReview(nextId)}
          onBack={() => setActivePage("reviewQueue")}
          onRefreshCounts={refreshCounts}
        />
      ) : activePage === "settings" ? (
        <Settings onAccountDeleted={handleSignOut} />
      ) : (
        <Expenses
          onSelectReceipt={openReceiptDetail}
          onOpenReview={openExpenseReview}
          onCountsChange={handleCountsChange}
          initialFilter={expensesFilter}
        />
      )}
    </AppShell>
  );
}
