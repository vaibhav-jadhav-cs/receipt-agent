import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  buildLocalSetupSummary,
  getMySetupSections,
  getWizardScreens,
  isNavItemHidden,
  shouldShowDashboardSetupCard,
  shouldShowWizardOnLogin,
} from "./setupUi.js";

test("wizard shows ONLY the chosen account type screens", () => {
  const biz = getWizardScreens("BUSINESS");
  assert.ok(biz.includes("businessBasics"));
  assert.ok(biz.includes("howYouBuy"));
  assert.ok(!biz.includes("personalBasics"));
  assert.ok(!biz.includes("helpLevel"));

  const pers = getWizardScreens("PERSONAL");
  assert.ok(pers.includes("personalBasics"));
  assert.ok(pers.includes("helpLevel"));
  assert.ok(!pers.includes("businessBasics"));
  assert.ok(!pers.includes("howYouBuy"));
});

test("wizard login vs legacy dashboard card visibility rules", () => {
  // New user with no setupCompletedAt -> show wizard
  assert.equal(shouldShowWizardOnLogin({ setupCompleted: false, isLegacyUser: false }), true);
  assert.equal(shouldShowDashboardSetupCard({ setupCompleted: false, isLegacyUser: false }), false);

  // Legacy user -> never force wizard; show dismissible card until dismissed 3 times
  assert.equal(shouldShowWizardOnLogin({ setupCompleted: false, isLegacyUser: true }), false);
  assert.equal(shouldShowDashboardSetupCard({ setupCompleted: false, isLegacyUser: true, setupDismissCount: 0 }), true);
  assert.equal(shouldShowDashboardSetupCard({ setupCompleted: false, isLegacyUser: true, setupDismissCount: 2 }), true);
  assert.equal(shouldShowDashboardSetupCard({ setupCompleted: false, isLegacyUser: true, setupDismissCount: 3 }), false);

  // Completed user -> neither shown
  assert.equal(shouldShowWizardOnLogin({ setupCompleted: true, isLegacyUser: false }), false);
  assert.equal(shouldShowDashboardSetupCard({ setupCompleted: true, isLegacyUser: true, setupDismissCount: 0 }), false);
});

test("summary text reflects BUSINESS and PERSONAL answers accurately", () => {
  const bizList = buildLocalSetupSummary({
    accountType: "BUSINESS",
    billSizeBand: "MEDIUM",
    buysOnCredit: "YES",
    hasAccountant: true,
    autopilotEnabled: true,
    channels: ["IN_APP", "TELEGRAM"],
  });
  assert.ok(bizList.some((l) => l.includes("₹1,00,000")));
  assert.ok(bizList.some((l) => l.includes("supplier credit")));
  assert.ok(bizList.some((l) => l.includes("monthly GST pack")));

  const persPaused = buildLocalSetupSummary({
    accountType: "PERSONAL",
    trackGoals: ["WARRANTIES"],
    autopilotEnabled: false,
  });
  assert.ok(persPaused.some((l) => l.includes("Autopilot paused")));
  assert.ok(persPaused.some((l) => l.includes("warranties expire")));
});

test("adaptive navigation hides disabled features unless showAllFeatures is true", () => {
  const features = { gst: true, budgets: false, warranty: false, subscriptions: false };
  assert.equal(isNavItemHidden("gst", features, false), false);
  assert.equal(isNavItemHidden("budgets", features, false), true);
  assert.equal(isNavItemHidden("warranty", features, false), true);
  assert.equal(isNavItemHidden("budgets", features, true), false);
});

test("My setup sections match accountType and Welcome/Settings include accessible labels", () => {
  const sections = getMySetupSections("BUSINESS");
  assert.equal(sections.length, 5);
  assert.equal(sections[0].title, "About you");

  const welcomeSrc = fs.readFileSync(path.resolve("src/pages/Welcome.jsx"), "utf8");
  assert.ok(welcomeSrc.includes('aria-label="Setup wizard"'));
  assert.ok(welcomeSrc.includes("Skip for now"));
  assert.ok(welcomeSrc.includes("Back"));

  const settingsSrc = fs.readFileSync(path.resolve("src/pages/Settings.jsx"), "utf8");
  assert.ok(settingsSrc.includes('aria-label="My setup sections"'));
  assert.ok(settingsSrc.includes("Run setup again"));
  assert.ok(settingsSrc.includes("Change account type"));
});
