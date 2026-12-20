/**
 * Pure helpers for the one-time Setup Wizard (/welcome), My Setup page,
 * adaptive navigation, and Dashboard "Finish your setup" card.
 */

export const BILL_SIZE_LABELS = {
  SMALL: { label: "Small (under ₹10,000)", limitText: "₹10,000" },
  MEDIUM: { label: "Medium (up to ₹1,00,000)", limitText: "₹1,00,000" },
  LARGE: { label: "Large (above ₹1,00,000)", limitText: "₹5,00,000" },
};

export const BUSINESS_TYPE_OPTIONS = [
  { id: "KIRANA", label: "Kirana / Retail" },
  { id: "WHOLESALE", label: "Wholesale" },
  { id: "RESTAURANT", label: "Restaurant / Food" },
  { id: "SERVICES", label: "Services" },
  { id: "OTHER", label: "Other" },
];

export const PERSONAL_GOAL_OPTIONS = [
  { id: "HOUSEHOLD", label: "Household spending" },
  { id: "WORK_CLAIMS", label: "Work expenses to claim" },
  { id: "WARRANTIES", label: "Warranties and big purchases" },
  { id: "SUBSCRIPTIONS", label: "Subscriptions" },
];

export function getWizardScreens(accountType) {
  const acct = String(accountType || "PERSONAL").toUpperCase();
  if (acct === "BUSINESS") {
    return [
      "accountType",
      "businessBasics",
      "howYouBuy",
      "reports",
      "channels",
      "autopilot",
      "summary",
    ];
  }
  return [
    "accountType",
    "personalBasics",
    "helpLevel",
    "reminders",
    "channels",
    "autopilot",
    "summary",
  ];
}

export function shouldShowWizardOnLogin(setupRes) {
  if (!setupRes) return false;
  if (setupRes.setupCompleted) return false;
  if (setupRes.isLegacyUser) return false;
  return true;
}

export function shouldShowDashboardSetupCard(setupRes) {
  if (!setupRes) return false;
  if (setupRes.setupCompleted) return false;
  if (!setupRes.isLegacyUser) return false;
  return Number(setupRes.setupDismissCount || 0) < 3;
}

export function buildLocalSetupSummary(setup) {
  const s = setup || {};
  const acct = String(s.accountType || "PERSONAL").toUpperCase();
  const autopilotOn = s.autopilotEnabled !== false;
  const list = [];

  if (acct === "BUSINESS") {
    const band = BILL_SIZE_LABELS[String(s.billSizeBand || "MEDIUM").toUpperCase()] || BILL_SIZE_LABELS.MEDIUM;
    if (autopilotOn) {
      list.push(`Approve normal bills under ${band.limitText} from suppliers you already use`);
    } else {
      list.push("Ask you before approving any bill (Autopilot paused)");
    }
    if (s.buysOnCredit === "YES" || s.buysOnCredit === "SOMETIMES") {
      list.push("Track supplier credit and payment due dates");
    }
    if (s.hasAccountant) {
      list.push("Prepare your monthly GST pack and remind you before filing");
    } else {
      list.push("Keep GST breakup and reports ready");
    }
  } else {
    if (autopilotOn) {
      list.push("Approve normal bills under ₹10,000 from places you already visit");
    } else {
      list.push("Ask you before approving any bill (Autopilot paused)");
    }
    const goals = Array.isArray(s.trackGoals) ? s.trackGoals : [];
    if (goals.includes("HOUSEHOLD") || s.budgetMode === "AUTO") {
      list.push(
        s.budgetMode === "MANUAL"
          ? "Track spending against your custom budgets"
          : "Set up budgets automatically from your history"
      );
    }
    if (goals.includes("WARRANTIES")) {
      list.push("Remind you before warranties expire");
    }
    if (goals.includes("SUBSCRIPTIONS")) {
      list.push("Watch recurring subscriptions and renewals");
    }
  }

  const chs = Array.isArray(s.channels) && s.channels.length > 0 ? s.channels : ["IN_APP"];
  const qh = s.quietHours || { start: "21:00", end: "08:00" };
  list.push(`Reach you via ${chs.map((c) => c.replace("_", "-")).join(", ")} (quiet ${qh.start}–${qh.end} IST)`);
  return list;
}

export function isNavItemHidden(itemId, enabledFeatures, showAllFeatures) {
  if (showAllFeatures || !enabledFeatures) return false;
  if (itemId === "gst" && enabledFeatures.gst === false) return true;
  if (itemId === "budgets" && enabledFeatures.budgets === false) return true;
  if (itemId === "warranty" && enabledFeatures.warranty === false) return true;
  if (itemId === "subscriptions" && enabledFeatures.subscriptions === false) return true;
  return false;
}

export function getMySetupSections(accountType) {
  const acct = String(accountType || "PERSONAL").toUpperCase();
  return [
    { id: "about", title: "About you", accountType: acct },
    { id: "bills", title: "How I handle your bills", accountType: acct },
    { id: "reminders", title: "Reminders and reports", accountType: acct },
    { id: "reach", title: "How I reach you", accountType: acct },
    { id: "privacy", title: "Privacy and data", accountType: acct },
  ];
}
