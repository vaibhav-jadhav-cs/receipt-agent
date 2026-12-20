import { useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import Logo from "./Logo";
import {
  MOBILE_BOTTOM_TABS,
  SIDEBAR_GROUPS,
  getHiddenSidebarItems,
  isSidebarItemVisible,
  readUiPref,
  writeUiPref,
} from "../utils/navigation";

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
  accountType = "PERSONAL",
  buysOnCredit = "NO",
  onOpenPalette = null,
  onGlobalFilesDropped = null,
  onPrefetchPage = null,
  searchInputRef = null,
  children,
}) {
  const userKey = user?.username || user?.userId || "anon";
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [howItWorksOpen, setHowItWorksOpen] = useState(false);
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const [addFeatureOpen, setAddFeatureOpen] = useState(false);
  const [collapsedGroups, setCollapsedGroups] = useState(() =>
    readUiPref(`ra_sidebar_collapsed_${userKey}`, {}) || {}
  );
  const [shownExtras, setShownExtras] = useState(() =>
    readUiPref(`ra_sidebar_extras_${userKey}`, []) || []
  );
  const [dragActive, setDragActive] = useState(false);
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
              {SIDEBAR_GROUPS.map((group) => {
                const isCollapsed = Boolean(collapsedGroups[group.id]);
                const visibleItems = group.items.filter((item) =>
                  isSidebarItemVisible(item, { accountType, buysOnCredit, shownExtraFeatures: shownExtras })
                );
                const hiddenInApp = group.allowAddFeature
                  ? getHiddenSidebarItems({ accountType, buysOnCredit, shownExtraFeatures: shownExtras })
                  : [];

                return (
                  <div key={group.id} className="sidebar-group">
                    <button
                      type="button"
                      className="sidebar-group-label"
                      aria-expanded={!isCollapsed}
                      onClick={() => {
                        const next = { ...collapsedGroups, [group.id]: !isCollapsed };
                        setCollapsedGroups(next);
                        writeUiPref(`ra_sidebar_collapsed_${userKey}`, next);
                      }}
                      style={{
                        width: "100%",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        background: "transparent",
                        border: "none",
                        cursor: "pointer",
                        color: "inherit",
                      }}
                    >
                      <span>{group.label}</span>
                      <span style={{ fontSize: "0.7rem", opacity: 0.7 }}>{isCollapsed ? "▶" : "▼"}</span>
                    </button>

                    {!isCollapsed &&
                      visibleItems.map((item) => {
                        const isActive =
                          activePage === item.id ||
                          (item.id === "bills" && ["expenseReview", "receiptDetail"].includes(activePage));
                        return (
                          <button
                            key={item.id}
                            type="button"
                            className={`nav-btn ${isActive ? "nav-btn-active" : ""}`}
                            aria-current={isActive ? "page" : undefined}
                            onMouseEnter={() => onPrefetchPage?.(item.id)}
                            onFocus={() => onPrefetchPage?.(item.id)}
                            onClick={() => {
                              onNavigate(item.id);
                              setDrawerOpen(false);
                            }}
                          >
                            <span className="nav-btn-left">
                              <Icon name={item.icon} size={17} className="nav-btn-icon" />
                              <span style={{ whiteSpace: "nowrap" }}>{item.label}</span>
                            </span>
                            {item.badgeKey === "needsReview" && needsReviewCount > 0 && (
                              <span
                                className="nav-count"
                                aria-label={`${needsReviewCount} bills needing attention`}
                              >
                                {needsReviewCount}
                              </span>
                            )}
                          </button>
                        );
                      })}

                    {!isCollapsed && hiddenInApp.length > 0 && (
                      <div style={{ marginTop: "2px", paddingLeft: "8px" }}>
                        <button
                          type="button"
                          className="link-btn"
                          style={{ fontSize: "0.78rem", color: "var(--sidebar-muted)" }}
                          onClick={() => setAddFeatureOpen((p) => !p)}
                        >
                          + Add feature
                        </button>
                        {addFeatureOpen && (
                          <div style={{ display: "grid", gap: "4px", marginTop: "4px" }}>
                            {hiddenInApp.map((hi) => (
                              <div key={hi.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "0.8rem", color: "var(--sidebar-text)" }}>
                                <span>{hi.label}</span>
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-sm"
                                  style={{ padding: "2px 8px", minHeight: "26px", fontSize: "0.75rem" }}
                                  onClick={() => {
                                    const next = [...shownExtras, hi.id];
                                    setShownExtras(next);
                                    writeUiPref(`ra_sidebar_extras_${userKey}`, next);
                                    setAddFeatureOpen(false);
                                  }}
                                >
                                  Show
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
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
                  ref={searchInputRef}
                  type="search"
                  className="topbar-search-input"
                  aria-label="Search expenses"
                  placeholder="Search bills, suppliers... (/)"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
              </form>

              {onOpenPalette && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={onOpenPalette}
                  aria-label="Open command palette (Ctrl+K)"
                  title="Quick jump (Ctrl/Cmd+K)"
                >
                  ⌘K
                </button>
              )}

              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => onNavigate("add")}
              >
                + Add bill
              </button>

              <button
                type="button"
                className="topbar-icon-btn"
                aria-label={`Needs attention notifications${needsReviewCount > 0 ? ` (${needsReviewCount})` : ""}`}
                onClick={() => onNavigate("bills", "attention")}
                title="Needs attention"
              >
                <Icon name="bell" size={18} />
                {(needsReviewCount > 0 || activeInsightsCount > 0) && (
                  <span className="topbar-bell-badge" aria-hidden="true">
                    {needsReviewCount > 0 ? (needsReviewCount > 9 ? "9+" : needsReviewCount) : activeInsightsCount}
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

          <main
            id="main-content"
            className="container"
            style={{ paddingBottom: "calc(72px + env(safe-area-inset-bottom, 0px))" }}
            onDragOver={(e) => {
              if (e.dataTransfer?.types?.includes("Files")) {
                e.preventDefault();
                setDragActive(true);
              }
            }}
            onDragLeave={(e) => {
              if (e.currentTarget === e.target) setDragActive(false);
            }}
            onDrop={(e) => {
              if (e.dataTransfer?.files?.length) {
                e.preventDefault();
                setDragActive(false);
                onGlobalFilesDropped?.(Array.from(e.dataTransfer.files));
                onNavigate("add");
              }
            }}
          >
            {dragActive && (
              <div className="alert alert-info" role="status" style={{ marginBottom: "0.75rem" }}>
                Drop bill image or PDF anywhere to upload.
              </div>
            )}
            <div key={activePage} className="page-transition">
              {children}
            </div>
          </main>

          <nav
            className="mobile-bottom-nav"
            aria-label="Mobile navigation"
            style={{
              position: "fixed",
              bottom: 0,
              left: 0,
              right: 0,
              zIndex: "var(--z-drawer, 120)",
              background: "var(--surface)",
              borderTop: "1px solid var(--border)",
              padding: "6px 8px calc(6px + env(safe-area-inset-bottom, 0px))",
              display: "grid",
              gridTemplateColumns: "repeat(5, 1fr)",
              gap: "4px",
            }}
          >
            {MOBILE_BOTTOM_TABS.map((tab) => {
              const isActive = activePage === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  className={`btn btn-sm ${tab.isCenter ? "btn-primary" : isActive ? "btn-secondary" : "btn-ghost"}`}
                  style={{ minHeight: "var(--touch-min, 44px)", fontSize: "0.75rem", padding: "4px" }}
                  onClick={() => {
                    if (tab.id === "more") {
                      setMobileMoreOpen(true);
                    } else {
                      setMobileMoreOpen(false);
                      onNavigate(tab.id);
                    }
                  }}
                >
                  {tab.label}
                </button>
              );
            })}
          </nav>

          {mobileMoreOpen && (
            <div
              className="modal-backdrop"
              role="dialog"
              aria-modal="true"
              aria-label="All features"
              onClick={() => setMobileMoreOpen(false)}
            >
              <div
                className="modal-card"
                onClick={(e) => e.stopPropagation()}
                style={{
                  width: "min(480px, 95vw)",
                  maxHeight: "82vh",
                  overflowY: "auto",
                  background: "var(--surface, #ffffff)",
                  border: "1px solid var(--border)",
                  borderRadius: "var(--radius-md, 12px)",
                  padding: "var(--sp-4, 16px)",
                  boxShadow: "var(--shadow-modal)",
                }}
              >
                <div className="modal-header">
                  <h3 style={{ margin: 0 }}>All features</h3>
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMobileMoreOpen(false)}>
                    Close
                  </button>
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: "8px" }}>
                  {SIDEBAR_GROUPS.flatMap((g) => g.items)
                    .filter((it) => isSidebarItemVisible(it, { accountType, buysOnCredit, shownExtraFeatures: shownExtras }))
                    .map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        className="card"
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: "8px",
                          padding: "12px",
                          textAlign: "left",
                          cursor: "pointer",
                          minHeight: "var(--touch-min, 44px)",
                        }}
                        onClick={() => {
                          setMobileMoreOpen(false);
                          onNavigate(item.id);
                        }}
                      >
                        <Icon name={item.icon} size={18} />
                        <span style={{ fontWeight: 500, fontSize: "0.9rem" }}>{item.label}</span>
                      </button>
                    ))}
                </div>
              </div>
            </div>
          )}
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
