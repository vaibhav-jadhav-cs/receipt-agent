/**
 * Pure view-model helpers for the simplified Autopilot UI.
 * Kept framework-free so they can be unit-tested with node --test.
 */

export const HUMAN_RULES = [
  {
    key: "autoApprove",
    label: "Approve normal bills automatically",
    tooltip: "Routine bills that match your supplier's usual amount and pass all checks are approved without bothering you.",
  },
  {
    key: "autoCategorise",
    label: "Learn supplier categories",
    tooltip: "Applies categories you've used before and creates a rule after 2 matching confirmations.",
  },
  {
    key: "duplicateMerge",
    label: "Remove repeated copies of the same bill",
    tooltip: "Automatically hides exact duplicate uploads so your totals never get double-counted.",
  },
  {
    key: "refundMatch",
    label: "Match refunds to original bills",
    tooltip: "Links credit notes to the original purchase when supplier and amount match.",
  },
  {
    key: "warrantyAuto",
    label: "Save warranties & send expiry reminders",
    tooltip: "Tracks eligible product warranties and reminds you 30 and 7 days before expiry.",
  },
  {
    key: "subscriptionTrack",
    label: "Track recurring subscriptions",
    tooltip: "Spots repeat charges after 3 bills and gives a heads-up 1 day before renewal.",
  },
  {
    key: "dueDateDraft",
    label: "Draft credit due dates from bills",
    tooltip: "Reads terms like Net 15 and saves a draft reminder. Never pays anything automatically.",
  },
  {
    key: "budgetAlert",
    label: "Warn when weekly spend is running high",
    tooltip: "Compares this week's pace against your normal 8-week pattern without needing setup.",
  },
  {
    key: "blurryReminder",
    label: "Ask once if a photo is blurry",
    tooltip: "Requests a clearer photo once in the same channel if a bill cannot be read.",
  },
  {
    key: "autoTag",
    label: "Tag trips and repeat bills",
    tooltip: "Adds helpful tags automatically and suggests Business or Personal.",
  },
  {
    key: "monthlyClose",
    label: "Prepare monthly GST pack on the 1st",
    tooltip: "Builds your monthly pack and notifies you with one link. Never emails anyone else.",
  },
];

export function formatInrIndian(val) {
  const num = Number(val);
  if (!Number.isFinite(num)) return `₹${val ?? 0}`;
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(num);
}

export function normalizeAutopilotViewSettings(raw) {
  const obj = raw && typeof raw === "object" ? raw : {};
  const hasExplicitEnabled = "autopilotEnabled" in obj;
  const hasExplicitLevel = "level" in obj;
  let enabled = true;
  if (hasExplicitEnabled) {
    enabled = Boolean(obj.autopilotEnabled);
  } else if ("optedIn" in obj) {
    enabled = Boolean(obj.optedIn) && String(obj.level || "SAFE").toUpperCase() !== "OFF";
  } else if (hasExplicitLevel) {
    enabled = String(obj.level).toUpperCase() !== "OFF";
  }

  const accountType = String(obj.accountType || "PERSONAL").toUpperCase() === "BUSINESS" ? "BUSINESS" : "PERSONAL";
  const defaults = accountType === "BUSINESS"
    ? { safety: "100000.00", firstTime: "25000.00" }
    : { safety: "10000.00", firstTime: "3000.00" };

  return {
    autopilotEnabled: enabled,
    optedIn: enabled,
    level: enabled ? (String(obj.level || "SAFE").toUpperCase() === "FULL" ? "FULL" : "SAFE") : "OFF",
    accountType,
    accountTypeSet: Boolean(obj.accountTypeSet ?? ("accountType" in obj)),
    safetyLimitInr: String(obj.safetyLimitInr || defaults.safety),
    firstTimeVendorLimitInr: String(obj.firstTimeVendorLimitInr || defaults.firstTime),
    advancedOpen: Boolean(obj.advancedOpen ?? false),
    rules: obj.rules && typeof obj.rules === "object" ? obj.rules : {},
    fallbackReason: obj.fallbackReason || null,
  };
}

export function buildAutopilotPlainSummary(settings) {
  const cfg = normalizeAutopilotViewSettings(settings);
  if (!cfg.autopilotEnabled || cfg.level === "OFF") {
    return "Autopilot is paused. Every new bill will wait in your review list until you turn it back on.";
  }
  const safety = formatInrIndian(cfg.safetyLimitInr);
  return `Bills under ${safety} from suppliers you already use are approved automatically. Anything unusual comes to you.`;
}

export function buildWeeklyResultsLine(metrics) {
  const handled = Number(metrics?.handledBills ?? 0);
  const flagged = Number(metrics?.flaggedForYou ?? 0);
  return `This week: ${handled} ${handled === 1 ? "bill" : "bills"} handled automatically, ${flagged} need you`;
}

export function buildTestBillPreview(settings, { vendor, amount, usual, confirmedCount }) {
  const cfg = normalizeAutopilotViewSettings(settings);
  const amt = Number(amount) || 0;
  const usualNum = Number(usual) || 0;
  const confirmed = Number(confirmedCount) || 0;
  const safety = Number(cfg.safetyLimitInr) || 10000;
  const firstLimit = Number(cfg.firstTimeVendorLimitInr) || 3000;
  const vendorLabel = String(vendor || "").trim() || "this supplier";

  if (!cfg.autopilotEnabled || cfg.level === "OFF") {
    return `A ${formatInrIndian(amt)} bill from ${vendorLabel} (usual ${formatInrIndian(usualNum)}) would wait for you because Autopilot is paused.`;
  }
  if (amt > safety) {
    return `A ${formatInrIndian(amt)} bill from ${vendorLabel} would come to you (above your ${formatInrIndian(safety)} limit).`;
  }
  if (confirmed < 3 && amt > firstLimit) {
    return `A ${formatInrIndian(amt)} bill from ${vendorLabel} would come to you (first-time supplier limit is ${formatInrIndian(firstLimit)}).`;
  }
  if (usualNum > 0 && amt > usualNum * 3) {
    const ratio = (amt / usualNum).toFixed(1);
    return `A ${formatInrIndian(amt)} bill from ${vendorLabel} (usual ${formatInrIndian(usualNum)}) would come to you (${ratio}x usual).`;
  }
  return `A ${formatInrIndian(amt)} bill from ${vendorLabel} (usual ${formatInrIndian(usualNum)}) would be approved automatically.`;
}
