import assert from "node:assert/strict";
import test from "node:test";
import {
  buildAutopilotPlainSummary,
  buildTestBillPreview,
  buildWeeklyResultsLine,
  formatInrIndian,
  HUMAN_RULES,
  normalizeAutopilotViewSettings,
} from "./autopilotUi.js";

test("legacy user with no stored Autopilot settings defaults to ON at SAFE with collapsed Advanced", () => {
  const sNull = normalizeAutopilotViewSettings(null);
  assert.equal(sNull.autopilotEnabled, true);
  assert.equal(sNull.level, "SAFE");
  assert.equal(sNull.advancedOpen, false);
  assert.equal(sNull.accountTypeSet, false);

  const sEmpty = normalizeAutopilotViewSettings({});
  assert.equal(sEmpty.autopilotEnabled, true);
  assert.equal(sEmpty.level, "SAFE");
});

test("stored level OFF is treated as paused", () => {
  const paused = normalizeAutopilotViewSettings({ level: "OFF", accountType: "BUSINESS", accountTypeSet: true });
  assert.equal(paused.autopilotEnabled, false);
  assert.equal(paused.accountTypeSet, true);
  assert.match(buildAutopilotPlainSummary(paused), /Autopilot is paused/);
});

test("plain-language summary and weekly results line use Indian grouping", () => {
  const biz = normalizeAutopilotViewSettings({
    autopilotEnabled: true,
    accountType: "BUSINESS",
    accountTypeSet: true,
    safetyLimitInr: "100000.00",
  });
  assert.equal(
    buildAutopilotPlainSummary(biz),
    "Bills under ₹1,00,000 from suppliers you already use are approved automatically. Anything unusual comes to you."
  );
  assert.equal(formatInrIndian("240000"), "₹2,40,000");
  assert.equal(
    buildWeeklyResultsLine({ handledBills: 23, flaggedForYou: 2 }),
    "This week: 23 bills handled automatically, 2 need you"
  );
});

test("human-friendly rules and test-a-bill preview", () => {
  assert.ok(HUMAN_RULES.some((r) => r.label === "Approve normal bills automatically"));
  assert.ok(HUMAN_RULES.some((r) => r.label === "Remove repeated copies of the same bill"));
  const biz = normalizeAutopilotViewSettings({ accountType: "BUSINESS", safetyLimitInr: "100000" });
  const msg = buildTestBillPreview(biz, { vendor: "Patel", amount: 80000, usual: 70000, confirmedCount: 5 });
  assert.match(msg, /approved automatically/);
});
