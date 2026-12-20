import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  MOBILE_BOTTOM_TABS,
  SIDEBAR_GROUPS,
  getHiddenSidebarItems,
  isSidebarItemVisible,
  resolveLegacyNavigation,
} from "./navigation.js";
import {
  computeOrderedVisibleTiles,
  getDefaultTileOrder,
  moveTileInOrder,
} from "./toolsGrid.js";
import { getCached, invalidateCache, swrFetch } from "./swrCache.js";

test("sidebar has 4 labelled groups showing all main features for PERSONAL and BUSINESS", () => {
  assert.deepEqual(
    SIDEBAR_GROUPS.map((g) => g.label),
    ["OVERVIEW", "BILLS", "MONEY", "ASSISTANT AND MORE"]
  );

  // PERSONAL hides only Due to suppliers (payables) by default
  const hiddenPersonal = getHiddenSidebarItems({ accountType: "PERSONAL", buysOnCredit: "NO" });
  assert.deepEqual(hiddenPersonal.map((i) => i.id), ["payables"]);

  // Credit BUSINESS shows Due to suppliers
  const hiddenBizCredit = getHiddenSidebarItems({ accountType: "BUSINESS", buysOnCredit: "YES" });
  assert.equal(hiddenBizCredit.length, 0);

  // Manually showing hidden feature via "Add feature" makes it visible
  const payablesItem = SIDEBAR_GROUPS.flatMap((g) => g.items).find((i) => i.id === "payables");
  assert.equal(
    isSidebarItemVisible(payablesItem, { accountType: "PERSONAL", buysOnCredit: "NO", shownExtraFeatures: ["payables"] }),
    true
  );
});

test("mobile bottom bar has 5 tabs with Add in the center and AppShell renders full More grid", () => {
  assert.equal(MOBILE_BOTTOM_TABS.length, 5);
  assert.equal(MOBILE_BOTTOM_TABS[2].id, "add");
  assert.equal(MOBILE_BOTTOM_TABS[2].isCenter, true);

  const shellSrc = fs.readFileSync(path.resolve("src/components/AppShell.jsx"), "utf8");
  assert.ok(shellSrc.includes("All features"));
  assert.ok(shellSrc.includes("+ Add feature"));
});

test("toolsGrid orders tiles by accountType and supports pin, move, and hide", () => {
  const bizOrder = getDefaultTileOrder("BUSINESS", "YES");
  assert.equal(bizOrder[0], "due_suppliers");
  assert.equal(bizOrder[1], "gst");

  const persOrder = getDefaultTileOrder("PERSONAL", "NO");
  assert.equal(persOrder[0], "bills_waiting");
  assert.ok(!persOrder.includes("due_suppliers"));

  const moved = moveTileInOrder(["a", "b", "c"], "b", "up");
  assert.deepEqual(moved, ["b", "a", "c"]);

  const visible = computeOrderedVisibleTiles(
    { order: persOrder, pinned: ["warranty"], hidden: ["telegram"] },
    "PERSONAL",
    "NO"
  );
  assert.equal(visible[0].id, "warranty");
  assert.ok(!visible.some((t) => t.id === "telegram"));
});

test("legacy URLs and old page IDs redirect cleanly to new hubs and tabs", () => {
  assert.deepEqual(resolveLegacyNavigation("receipts"), { page: "bills", tab: "all" });
  assert.deepEqual(resolveLegacyNavigation("reviewQueue"), { page: "bills", tab: "attention" });
  assert.deepEqual(resolveLegacyNavigation("payables"), { page: "bills", tab: "unpaid" });
  assert.deepEqual(resolveLegacyNavigation("gst"), { page: "reports", tab: "gst" });
  assert.deepEqual(resolveLegacyNavigation("export"), { page: "reports", tab: "export" });
  assert.deepEqual(resolveLegacyNavigation("prices"), { page: "reports", tab: "prices" });
  assert.deepEqual(resolveLegacyNavigation("budgets"), { page: "reports", tab: "summary", subSection: "budgets" });
  assert.deepEqual(resolveLegacyNavigation("batches"), { page: "add", tab: "batches" });
  assert.deepEqual(resolveLegacyNavigation("telegram"), { page: "settings", tab: "reach" });
  assert.deepEqual(resolveLegacyNavigation(null, "?page=reports"), { page: "reports", tab: "summary", subSection: "monthly" });
  assert.deepEqual(resolveLegacyNavigation(null, "?q=dmart"), { page: "bills", tab: "all" });
});

test("swrFetch deduplicates inflight calls and caches results", async () => {
  invalidateCache();
  let calls = 0;
  const fetcher = async () => {
    calls += 1;
    return { ok: true };
  };
  const [a, b] = await Promise.all([swrFetch("k1", fetcher), swrFetch("k1", fetcher)]);
  assert.equal(calls, 1);
  assert.deepEqual(a, { ok: true });
  assert.deepEqual(b, { ok: true });
  assert.deepEqual(getCached("k1"), { ok: true });
});

test("App.jsx wires CommandPalette with all features, keyboard shortcuts, and React.lazy", () => {
  const appSrc = fs.readFileSync(path.resolve("src/App.jsx"), "utf8");
  assert.ok(appSrc.includes("CommandPalette"));
  assert.ok(appSrc.includes("nav-due"));
  assert.ok(appSrc.includes("nav-warranty"));
  assert.ok(appSrc.includes("nav-telegram"));
  assert.ok(appSrc.includes("lazy("));
  assert.ok(appSrc.includes('e.key.toLowerCase() === "k"'));
  assert.ok(appSrc.includes('e.key === "/"'));
  assert.ok(appSrc.includes('e.key === "?"'));
});
