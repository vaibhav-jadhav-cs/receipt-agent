import { useCallback, useEffect, useState } from "react";
import { fetchAuthSession, getCurrentUser, signOut } from "aws-amplify/auth";
import { getMissingEnvVars } from "./aws-config";
import { getInsights, getMyPrefs, listExpenses } from "./api/client";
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
  }, [activePage]);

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
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <span className="brand">Receipt Agent</span>
          {user && (
            <nav className="nav-actions" aria-label="Primary navigation">
              <button
                type="button"
                className={`nav-btn ${activePage === "dashboard" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("dashboard")}
              >
                Dashboard
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "gst" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("gst")}
              >
                GST
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "budgets" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("budgets")}
              >
                Budgets
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "warranty" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("warranty")}
              >
                Warranty
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "prices" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("prices")}
              >
                Prices
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "subscriptions" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("subscriptions")}
              >
                Subscriptions
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "reports" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("reports")}
              >
                Reports
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "export" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("export")}
              >
                Export
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "chat" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("chat")}
              >
                Chat
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "insights" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("insights")}
              >
                Insights{" "}
                {activeInsightsCount > 0 && (
                  <span
                    className="nav-count nav-count-amber"
                    aria-label={`${activeInsightsCount} active insights`}
                  >
                    {activeInsightsCount}
                  </span>
                )}
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "upload" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("upload")}
              >
                Upload
              </button>
              <button
                type="button"
                className={`nav-btn ${
                  activePage === "receipts" || activePage === "receiptDetail"
                    ? "nav-btn-active"
                    : ""
                }`}
                onClick={() => {
                  refreshCounts();
                  setActivePage("receipts");
                }}
              >
                Receipts
              </button>
              <button
                type="button"
                className={`nav-btn ${
                  activePage === "reviewQueue" || activePage === "expenseReview"
                    ? "nav-btn-active"
                    : ""
                }`}
                onClick={() => setActivePage("reviewQueue")}
              >
                Review{" "}
                <span className="nav-count" aria-label={`${needsReviewCount} items needing review`}>
                  {needsReviewCount}
                </span>
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "expenses" ? "nav-btn-active" : ""}`}
                onClick={() => {
                  setExpensesFilter(null);
                  setActivePage("expenses");
                }}
              >
                Expenses
              </button>
              <button
                type="button"
                className={`nav-btn ${activePage === "settings" ? "nav-btn-active" : ""}`}
                onClick={() => setActivePage("settings")}
              >
                Settings
              </button>
              <span className="user-pill">{user.email}</span>
              <button type="button" className="btn btn-secondary btn-sm" onClick={handleSignOut}>
                Sign Out
              </button>
            </nav>
          )}
        </div>
      </header>

      <main className="container">
        {checkingAuth ? (
          <div className="card">
            <p className="muted">Checking session...</p>
          </div>
        ) : !user ? (
          <Login onAuthSuccess={checkAuth} />
        ) : activePage === "dashboard" ? (
          <Dashboard
            onFilterExpenses={openFilteredExpenses}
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
      </main>
    </div>
  );
}
