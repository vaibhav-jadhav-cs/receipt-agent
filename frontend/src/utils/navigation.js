/**
 * Full-visibility Information Architecture:
 * - 4 labelled, collapsible sidebar groups (expanded by default, state remembered per user)
 * - Every main feature has a direct 1-click sidebar entry
 * - Inapplicable features hidden with an "Add feature" picker under MONEY
 * - Backward-compatible redirects for all legacy routes & query params
 */

export const SIDEBAR_GROUPS = [
  {
    id: "overview",
    label: "OVERVIEW",
    items: [
      { id: "home", label: "Home", icon: "dashboard" },
      { id: "autopilot", label: "Autopilot", icon: "insights", badgeKey: "needsReview" },
      { id: "insights", label: "Insights", icon: "insights" },
    ],
  },
  {
    id: "bills",
    label: "BILLS",
    items: [
      { id: "add", label: "Add bills", icon: "upload" },
      { id: "bills", label: "Bills", icon: "expenses", badgeKey: "needsReview" },
      { id: "batches", label: "Batches", icon: "receipts" },
    ],
  },
  {
    id: "money",
    label: "MONEY",
    allowAddFeature: true,
    items: [
      { id: "reports", label: "Reports", icon: "reports" },
      { id: "gst", label: "GST", icon: "gst" },
      { id: "budgets", label: "Budgets", icon: "budgets" },
      { id: "subscriptions", label: "Subscriptions", icon: "subscriptions" },
      { id: "prices", label: "Price watch", icon: "prices" },
      { id: "payables", label: "Due to suppliers", icon: "receipts", optionalKey: "payables" },
    ],
  },
  {
    id: "assistant",
    label: "ASSISTANT AND MORE",
    items: [
      { id: "assistant", label: "Chat", icon: "chat" },
      { id: "warranty", label: "Warranty vault", icon: "warranty" },
      { id: "telegram", label: "Telegram and channels", icon: "chat" },
      { id: "settings", label: "Settings", icon: "settings" },
    ],
  },
];

// Kept for backward-compatible test/API imports
export const MAIN_NAV_ITEMS = SIDEBAR_GROUPS.flatMap((g) => g.items);

export const MOBILE_BOTTOM_TABS = [
  { id: "home", label: "Home", icon: "dashboard" },
  { id: "bills", label: "Bills", icon: "expenses" },
  { id: "add", label: "Add", icon: "upload", isCenter: true },
  { id: "reports", label: "Reports", icon: "reports" },
  { id: "more", label: "More", icon: "menu" },
];

const LEGACY_MAP = {
  dashboard: { page: "home", tab: null },
  home: { page: "home", tab: null },
  upload: { page: "add", tab: "single" },
  add: { page: "add", tab: "single" },
  batches: { page: "add", tab: "batches" },
  expenses: { page: "bills", tab: "all" },
  bills: { page: "bills", tab: "all" },
  receipts: { page: "bills", tab: "all" },
  reviewQueue: { page: "bills", tab: "attention" },
  review: { page: "bills", tab: "attention" },
  payables: { page: "bills", tab: "unpaid" },
  reports: { page: "reports", tab: "summary", subSection: "monthly" },
  insights: { page: "reports", tab: "summary", subSection: "insights" },
  budgets: { page: "reports", tab: "summary", subSection: "budgets" },
  subscriptions: { page: "reports", tab: "summary", subSection: "subscriptions" },
  gst: { page: "reports", tab: "gst" },
  export: { page: "reports", tab: "export" },
  prices: { page: "reports", tab: "prices" },
  chat: { page: "assistant", tab: null },
  assistant: { page: "assistant", tab: null },
  settings: { page: "settings", tab: "about" },
  telegram: { page: "settings", tab: "reach" },
  warranty: { page: "warranty", tab: null },
  autopilot: { page: "autopilot", tab: null },
  welcome: { page: "welcome", tab: null },
};

export function isSidebarItemVisible(item, { accountType = "PERSONAL", buysOnCredit = "NO", shownExtraFeatures = [] } = {}) {
  if (!item.optionalKey) return true;
  if (Array.isArray(shownExtraFeatures) && shownExtraFeatures.includes(item.id)) {
    return true;
  }
  if (item.optionalKey === "payables") {
    return String(accountType).toUpperCase() === "BUSINESS" && String(buysOnCredit || "NO").toUpperCase() !== "NO";
  }
  return true;
}

export function getHiddenSidebarItems(opts = {}) {
  return SIDEBAR_GROUPS.flatMap((g) => g.items).filter((item) => !isSidebarItemVisible(item, opts));
}

export function resolveLegacyNavigation(pageId, search = "") {
  const params = typeof search === "string" ? new URLSearchParams(search) : search;
  const explicit = params?.get?.("page");
  if (explicit && LEGACY_MAP[explicit]) {
    return LEGACY_MAP[explicit];
  }
  if (
    params?.has?.("q") ||
    params?.has?.("tag") ||
    params?.has?.("type") ||
    params?.has?.("reimbursable") ||
    params?.has?.("missingTaxBreakup") ||
    params?.has?.("documentType") ||
    params?.has?.("paymentMethod") ||
    params?.has?.("refundStatus")
  ) {
    return { page: "bills", tab: "all" };
  }
  if (pageId && LEGACY_MAP[pageId]) {
    return LEGACY_MAP[pageId];
  }
  return { page: "home", tab: null };
}

export function readUiPref(key, fallback = null) {
  try {
    if (typeof window === "undefined") return fallback;
    const raw = window.localStorage.getItem(key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

export function writeUiPref(key, value) {
  try {
    if (typeof window === "undefined") return;
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage errors (private browsing, quota)
  }
}
