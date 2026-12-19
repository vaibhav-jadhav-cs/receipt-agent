import { useEffect, useState } from "react";

const NAV_GROUPS = [
  {
    label: "Overview",
    items: [
      { id: "dashboard", label: "Dashboard" },
      { id: "insights", label: "Insights" },
    ],
  },
  {
    label: "Expenses",
    items: [
      { id: "upload", label: "Upload" },
      { id: "receipts", label: "Receipts", activeMatch: ["receipts", "receiptDetail"] },
      { id: "reviewQueue", label: "Review", activeMatch: ["reviewQueue", "expenseReview"] },
      { id: "expenses", label: "Expenses" },
    ],
  },
  {
    label: "Money",
    items: [
      { id: "budgets", label: "Budgets" },
      { id: "subscriptions", label: "Subscriptions" },
      { id: "prices", label: "Prices" },
      { id: "gst", label: "GST" },
    ],
  },
  {
    label: "Records",
    items: [
      { id: "warranty", label: "Warranty" },
      { id: "reports", label: "Reports" },
      { id: "export", label: "Export" },
    ],
  },
  {
    label: "Assistant",
    items: [{ id: "chat", label: "Chat" }],
  },
];

function BrandWordmark() {
  return (
    <span className="sidebar-brand">
      <svg
        className="sidebar-logo"
        viewBox="0 0 28 28"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <rect x="2" y="2" width="24" height="24" rx="6" fill="currentColor" fillOpacity="0.12" />
        <path
          d="M8 7h12v14l-2-1.5L16 21l-2-1.5L12 21l-2-1.5L8 21V7Z"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinejoin="round"
        />
        <path d="M11 11h6M11 14.5h4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </svg>
      <span>Receipt Agent</span>
    </span>
  );
}

export default function AppShell({
  user,
  activePage,
  onNavigate,
  onSignOut,
  needsReviewCount = 0,
  activeInsightsCount = 0,
  children,
}) {
  const [drawerOpen, setDrawerOpen] = useState(false);

  useEffect(() => {
    setDrawerOpen(false);
  }, [activePage]);

  useEffect(() => {
    if (!drawerOpen) return undefined;
    function handleKeyDown(event) {
      if (event.key === "Escape") {
        setDrawerOpen(false);
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [drawerOpen]);

  if (!user) {
    return (
      <div className="app-shell">
        <a href="#main-content" className="skip-link">
          Skip to content
        </a>
        <header className="mobile-topbar" style={{ display: "flex" }}>
          <BrandWordmark />
        </header>
        <main id="main-content" className="container">
          {children}
        </main>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>

      <header className="mobile-topbar">
        <BrandWordmark />
        <button
          type="button"
          className="mobile-menu-btn"
          aria-label={drawerOpen ? "Close navigation menu" : "Open navigation menu"}
          aria-expanded={drawerOpen}
          onClick={() => setDrawerOpen((prev) => !prev)}
        >
          <svg width="20" height="20" viewBox="0 0 20 20" fill="none" aria-hidden="true">
            <path
              d="M3 5h14M3 10h14M3 15h14"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
            />
          </svg>
        </button>
      </header>

      <div
        className={`sidebar-backdrop ${drawerOpen ? "sidebar-backdrop-open" : ""}`}
        onClick={() => setDrawerOpen(false)}
        aria-hidden="true"
      />

      <div className="app-layout">
        <aside className={`sidebar ${drawerOpen ? "sidebar-open" : ""}`} aria-label="Sidebar">
          <div>
            <BrandWordmark />
            <nav className="sidebar-nav" aria-label="Primary navigation">
              {NAV_GROUPS.map((group) => (
                <div key={group.label} className="sidebar-group">
                  <div className="sidebar-group-label">{group.label}</div>
                  {group.items.map((item) => {
                    const isActive = item.activeMatch
                      ? item.activeMatch.includes(activePage)
                      : activePage === item.id;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className={`nav-btn ${isActive ? "nav-btn-active" : ""}`}
                        aria-current={isActive ? "page" : undefined}
                        onClick={() => {
                          onNavigate(item.id);
                          setDrawerOpen(false);
                        }}
                      >
                        <span>{item.label}</span>
                        {item.id === "insights" && activeInsightsCount > 0 && (
                          <span
                            className="nav-count nav-count-amber"
                            aria-label={`${activeInsightsCount} active insights`}
                          >
                            {activeInsightsCount}
                          </span>
                        )}
                        {item.id === "reviewQueue" && (
                          <span
                            className="nav-count"
                            aria-label={`${needsReviewCount} items needing review`}
                          >
                            {needsReviewCount}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              ))}
            </nav>
          </div>

          <div className="sidebar-footer">
            <button
              type="button"
              className={`nav-btn ${activePage === "settings" ? "nav-btn-active" : ""}`}
              aria-current={activePage === "settings" ? "page" : undefined}
              onClick={() => {
                onNavigate("settings");
                setDrawerOpen(false);
              }}
            >
              Settings
            </button>
            <span className="user-pill" title={user.email}>
              {user.email}
            </span>
            <button type="button" className="btn btn-secondary btn-sm" onClick={onSignOut}>
              Sign Out
            </button>
          </div>
        </aside>

        <div className="main-area">
          <main id="main-content" className="container">
            {children}
          </main>
        </div>
      </div>
    </div>
  );
}
