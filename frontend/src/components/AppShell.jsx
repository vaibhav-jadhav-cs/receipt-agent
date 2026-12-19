import { useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import Logo from "./Logo";

const NAV_GROUPS = [
  {
    label: "Overview",
    items: [
      { id: "dashboard", label: "Dashboard", icon: "dashboard" },
      { id: "insights", label: "Insights", icon: "insights" },
    ],
  },
  {
    label: "Expenses",
    items: [
      { id: "upload", label: "Upload", icon: "upload" },
      { id: "receipts", label: "Receipts", icon: "receipts", activeMatch: ["receipts", "receiptDetail"] },
      { id: "reviewQueue", label: "Review", icon: "review", activeMatch: ["reviewQueue", "expenseReview"] },
      { id: "expenses", label: "Expenses", icon: "expenses" },
    ],
  },
  {
    label: "Money",
    items: [
      { id: "budgets", label: "Budgets", icon: "budgets" },
      { id: "subscriptions", label: "Subscriptions", icon: "subscriptions" },
      { id: "prices", label: "Prices", icon: "prices" },
      { id: "gst", label: "GST", icon: "gst" },
    ],
  },
  {
    label: "Records",
    items: [
      { id: "warranty", label: "Warranty", icon: "warranty" },
      { id: "reports", label: "Reports", icon: "reports" },
      { id: "export", label: "Export", icon: "export" },
    ],
  },
  {
    label: "Assistant",
    items: [{ id: "chat", label: "Chat", icon: "chat" }],
  },
];

const THEME_STORAGE_KEY = "ra_theme";

function readStoredTheme() {
  try {
    const val = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (val === "light" || val === "dark" || val === "system") return val;
  } catch {
    // Ignore storage errors (private browsing, sandbox)
  }
  return "system";
}

function applyTheme(theme) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (theme === "light" || theme === "dark") {
    root.setAttribute("data-theme", theme);
  } else {
    root.removeAttribute("data-theme");
  }
}

function getUserInitial(email) {
  const str = String(email || "").trim();
  if (!str) return "U";
  return Array.from(str)[0].toUpperCase();
}

export default function AppShell({
  user,
  activePage,
  pageTitle = "Dashboard",
  onNavigate,
  onSearchExpenses,
  onSignOut,
  needsReviewCount = 0,
  activeInsightsCount = 0,
  children,
}) {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [howItWorksOpen, setHowItWorksOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [theme, setTheme] = useState(readStoredTheme);
  const menuRef = useRef(null);

  useEffect(() => {
    applyTheme(theme);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore storage errors
    }
  }, [theme]);

  useEffect(() => {
    setDrawerOpen(false);
    setMenuOpen(false);
  }, [activePage]);

  useEffect(() => {
    if (!drawerOpen && !menuOpen && !howItWorksOpen) return undefined;
    function handleKeyDown(event) {
      if (event.key === "Escape") {
        setDrawerOpen(false);
        setMenuOpen(false);
        setHowItWorksOpen(false);
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [drawerOpen, menuOpen, howItWorksOpen]);

  useEffect(() => {
    if (!menuOpen) return undefined;
    function handleClickOutside(event) {
      if (menuRef.current && !menuRef.current.contains(event.target)) {
        setMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, [menuOpen]);

  function handleSearchSubmit(event) {
    event.preventDefault();
    const trimmed = searchQuery.trim();
    if (onSearchExpenses) {
      onSearchExpenses(trimmed);
    } else {
      onNavigate("expenses");
    }
  }

  if (!user) {
    return (
      <div className="app-shell">
        <a href="#main-content" className="skip-link">
          Skip to content
        </a>
        <main id="main-content" className="auth-main">
          {children}
        </main>
      </div>
    );
  }

  const userInitial = getUserInitial(user.email);

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>

      <div
        className={`sidebar-backdrop ${drawerOpen ? "sidebar-backdrop-open" : ""}`}
        onClick={() => setDrawerOpen(false)}
        aria-hidden="true"
      />

      <div className="app-layout">
        <aside className={`sidebar ${drawerOpen ? "sidebar-open" : ""}`} aria-label="Sidebar">
          <div className="sidebar-top">
            <div className="sidebar-brand-wrap">
              <Logo variant="sidebar" showTagline />
            </div>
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
                        <span className="nav-btn-left">
                          <Icon name={item.icon} size={17} className="nav-btn-icon" />
                          <span>{item.label}</span>
                        </span>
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
              <span className="nav-btn-left">
                <Icon name="settings" size={17} className="nav-btn-icon" />
                <span>Settings</span>
              </span>
            </button>
            <span className="user-pill" title={user.email}>
              {user.email}
            </span>
            <button type="button" className="btn btn-sidebar-signout btn-sm" onClick={onSignOut}>
              Sign Out
            </button>
          </div>
        </aside>

        <div className="main-area">
          <header className="topbar">
            <div className="topbar-left">
              <button
                type="button"
                className="mobile-menu-btn"
                aria-label={drawerOpen ? "Close navigation menu" : "Open navigation menu"}
                aria-expanded={drawerOpen}
                onClick={() => setDrawerOpen((prev) => !prev)}
              >
                <Icon name="menu" size={20} />
              </button>
              <span className="topbar-title">{pageTitle}</span>
            </div>

            <div className="topbar-right">
              <form className="topbar-search" onSubmit={handleSearchSubmit} role="search">
                <Icon name="search" size={16} className="topbar-search-icon" />
                <input
                  type="search"
                  className="topbar-search-input"
                  aria-label="Search expenses"
                  placeholder="Search bills, vendors, tags..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
              </form>

              <button
                type="button"
                className="topbar-icon-btn"
                aria-label={`Insights notifications${activeInsightsCount > 0 ? ` (${activeInsightsCount})` : ""}`}
                onClick={() => onNavigate("insights")}
                title="Insights"
              >
                <Icon name="bell" size={18} />
                {activeInsightsCount > 0 && (
                  <span className="topbar-bell-badge" aria-hidden="true">
                    {activeInsightsCount > 9 ? "9+" : activeInsightsCount}
                  </span>
                )}
              </button>

              <div className="account-menu-wrap" ref={menuRef}>
                <button
                  type="button"
                  className="topbar-avatar-btn"
                  aria-label="Account menu"
                  aria-haspopup="menu"
                  aria-expanded={menuOpen}
                  onClick={() => setMenuOpen((prev) => !prev)}
                >
                  {userInitial}
                </button>

                {menuOpen && (
                  <div className="account-dropdown" role="menu">
                    <div className="account-dropdown-header">
                      <span className="account-dropdown-email" title={user.email}>
                        {user.email}
                      </span>
                    </div>

                    <button
                      type="button"
                      role="menuitem"
                      className="account-dropdown-item"
                      onClick={() => {
                        setMenuOpen(false);
                        onNavigate("settings");
                      }}
                    >
                      <Icon name="settings" size={16} />
                      <span>Settings</span>
                    </button>

                    <button
                      type="button"
                      role="menuitem"
                      className="account-dropdown-item"
                      onClick={() => {
                        setMenuOpen(false);
                        setHowItWorksOpen(true);
                      }}
                    >
                      <Icon name="info" size={16} />
                      <span>How it works</span>
                    </button>

                    <div className="account-dropdown-section">
                      <span className="account-dropdown-label">Appearance</span>
                      <div className="theme-toggle-group" role="group" aria-label="Appearance">
                        {["light", "dark", "system"].map((opt) => (
                          <button
                            key={opt}
                            type="button"
                            className={`theme-toggle-btn ${theme === opt ? "theme-toggle-btn-active" : ""}`}
                            aria-pressed={theme === opt}
                            onClick={() => setTheme(opt)}
                          >
                            {opt.charAt(0).toUpperCase() + opt.slice(1)}
                          </button>
                        ))}
                      </div>
                    </div>

                    <div className="account-dropdown-divider" />

                    <button
                      type="button"
                      role="menuitem"
                      className="account-dropdown-item account-dropdown-danger"
                      onClick={() => {
                        setMenuOpen(false);
                        onSignOut();
                      }}
                    >
                      <span>Sign Out</span>
                    </button>
                  </div>
                )}
              </div>
            </div>
          </header>

          <main id="main-content" className="container">
            <div key={activePage} className="page-transition">
              {children}
            </div>
          </main>
        </div>
      </div>

      {howItWorksOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="how-it-works-title"
          onClick={() => setHowItWorksOpen(false)}
        >
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h2 id="how-it-works-title" style={{ margin: 0 }}>
                How Receipt Agent Works
              </h2>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setHowItWorksOpen(false)}
              >
                Close
              </button>
            </div>
            <div className="how-steps-list">
              <div className="how-step">
                <span className="how-step-num">1</span>
                <div>
                  <strong>Snap a bill</strong>
                  <p className="muted" style={{ margin: "2px 0 0" }}>
                    Drop photos or PDFs of receipts. Client-side compression keeps uploads fast.
                  </p>
                </div>
              </div>
              <div className="how-step">
                <span className="how-step-num">2</span>
                <div>
                  <strong>AI extracts and checks it</strong>
                  <p className="muted" style={{ margin: "2px 0 0" }}>
                    Textract, vision fallback, deterministic GST checks, and category rules run automatically.
                  </p>
                </div>
              </div>
              <div className="how-step">
                <span className="how-step-num">3</span>
                <div>
                  <strong>You stay in control</strong>
                  <p className="muted" style={{ margin: "2px 0 0" }}>
                    Low-confidence or flagged items land in Review; track budgets, warranties, and export anytime.
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
