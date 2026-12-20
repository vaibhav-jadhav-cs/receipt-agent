/**
 * Pure helpers for the Home "Your tools" lobby grid:
 * - Tile definitions, accountType ordering, pin/reorder/hide persistence
 */

import { readUiPref, writeUiPref } from "./navigation.js";

export const ALL_TOOL_TILES = [
  { id: "bills_waiting", label: "Bills waiting", icon: "review", actionLabel: "Review", target: ["bills", "attention"] },
  { id: "autopilot", label: "Autopilot", icon: "insights", actionLabel: "Open", target: ["autopilot"] },
  { id: "add_bills", label: "Add bills", icon: "upload", actionLabel: "Upload", target: ["add", "single"] },
  { id: "due_suppliers", label: "Due to suppliers", icon: "receipts", actionLabel: "View due", target: ["bills", "unpaid"], creditOnly: true },
  { id: "gst", label: "GST", icon: "gst", actionLabel: "GST report", target: ["reports", "gst"] },
  { id: "export_pack", label: "Export and CA pack", icon: "export", actionLabel: "Prepare", target: ["reports", "export"] },
  { id: "budgets", label: "Budgets", icon: "budgets", actionLabel: "View", target: ["budgets"] },
  { id: "subscriptions", label: "Subscriptions", icon: "subscriptions", actionLabel: "View", target: ["subscriptions"] },
  { id: "warranty", label: "Warranty vault", icon: "warranty", actionLabel: "View", target: ["warranty"] },
  { id: "prices", label: "Price watch", icon: "prices", actionLabel: "Check", target: ["prices"] },
  { id: "insights", label: "Insights", icon: "insights", actionLabel: "Explore", target: ["insights"] },
  { id: "assistant", label: "Assistant", icon: "chat", actionLabel: "Ask", target: ["assistant"] },
  { id: "telegram", label: "Telegram", icon: "chat", actionLabel: "Manage", target: ["telegram"] },
];

const VENDOR_PRIORITY = [
  "due_suppliers",
  "gst",
  "export_pack",
  "bills_waiting",
  "autopilot",
  "add_bills",
  "prices",
  "insights",
  "assistant",
  "telegram",
  "budgets",
  "subscriptions",
  "warranty",
];

const PERSONAL_PRIORITY = [
  "bills_waiting",
  "autopilot",
  "add_bills",
  "budgets",
  "warranty",
  "subscriptions",
  "insights",
  "assistant",
  "prices",
  "gst",
  "export_pack",
  "telegram",
];

export function getDefaultTileOrder(accountType = "PERSONAL", buysOnCredit = "NO") {
  const isBiz = String(accountType).toUpperCase() === "BUSINESS";
  const showDue = isBiz && String(buysOnCredit || "NO").toUpperCase() !== "NO";
  const baseOrder = isBiz ? VENDOR_PRIORITY : PERSONAL_PRIORITY;
  return baseOrder.filter((id) => id !== "due_suppliers" || showDue);
}

export function loadTilePrefs(userId = "anon", accountType = "PERSONAL", buysOnCredit = "NO") {
  const key = `ra_home_tiles_${userId || "anon"}`;
  const saved = readUiPref(key, null);
  const fallbackOrder = getDefaultTileOrder(accountType, buysOnCredit);
  if (!saved || typeof saved !== "object") {
    return { order: fallbackOrder, pinned: [], hidden: [] };
  }
  const known = new Set(ALL_TOOL_TILES.map((t) => t.id));
  const savedOrder = Array.isArray(saved.order) ? saved.order.filter((id) => known.has(id)) : [];
  const missing = fallbackOrder.filter((id) => !savedOrder.includes(id));
  return {
    order: [...savedOrder, ...missing],
    pinned: Array.isArray(saved.pinned) ? saved.pinned.filter((id) => known.has(id)) : [],
    hidden: Array.isArray(saved.hidden) ? saved.hidden.filter((id) => known.has(id)) : [],
  };
}

export function saveTilePrefs(userId = "anon", prefs) {
  writeUiPref(`ra_home_tiles_${userId || "anon"}`, prefs);
}

export function computeOrderedVisibleTiles(tilePrefs, accountType = "PERSONAL", buysOnCredit = "NO") {
  const showDue = String(accountType).toUpperCase() === "BUSINESS" && String(buysOnCredit || "NO").toUpperCase() !== "NO";
  const hiddenSet = new Set(tilePrefs?.hidden || []);
  const pinnedSet = new Set(tilePrefs?.pinned || []);
  const order = tilePrefs?.order || getDefaultTileOrder(accountType, buysOnCredit);
  const map = new Map(ALL_TOOL_TILES.map((t) => [t.id, t]));

  const visible = order
    .map((id) => map.get(id))
    .filter((t) => t && !hiddenSet.has(t.id) && (!t.creditOnly || showDue));

  const pinned = visible.filter((t) => pinnedSet.has(t.id));
  const unpinned = visible.filter((t) => !pinnedSet.has(t.id));
  return [...pinned, ...unpinned];
}

export function moveTileInOrder(order, tileId, direction) {
  const idx = order.indexOf(tileId);
  if (idx < 0) return order;
  const swapIdx = direction === "up" ? idx - 1 : idx + 1;
  if (swapIdx < 0 || swapIdx >= order.length) return order;
  const next = [...order];
  [next[idx], next[swapIdx]] = [next[swapIdx], next[idx]];
  return next;
}
