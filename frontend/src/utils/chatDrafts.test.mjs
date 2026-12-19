import assert from "node:assert/strict";
import test from "node:test";
import {
  buildDraftPatchPayload,
  formatChatErrorBanner,
  formatDraftExpiryCountdown,
  normalizeDraftEditForm,
  updateDraftCardInMessages,
} from "./chatDrafts.js";

test("formatChatErrorBanner maps all standardized error codes with retryable flags", () => {
  const cases = [
    { code: "PROVIDER_AUTH", retryable: false },
    { code: "QUOTA_EXCEEDED", retryable: true },
    { code: "MODEL_NOT_FOUND", retryable: false },
    { code: "CONFIG_ERROR", retryable: false },
    { code: "TIMEOUT", retryable: true },
    { code: "DAILY_LIMIT", retryable: false },
    { code: "INVALID_INPUT", retryable: false },
    { code: "PROVIDER_UNAVAILABLE", retryable: true },
  ];
  for (const c of cases) {
    const out = formatChatErrorBanner({ code: c.code, message: "boom" });
    assert.equal(out.code, c.code);
    assert.equal(out.retryable, c.retryable);
    assert.ok(out.actionHint.length > 5);
  }
});

test("formatDraftExpiryCountdown computes hours/minutes and Expired cleanly", () => {
  const base = Date.parse("2026-12-19T10:00:00Z");
  assert.equal(formatDraftExpiryCountdown("2026-12-19T12:30:00Z", base), "Expires in 2h 30m");
  assert.equal(formatDraftExpiryCountdown("2026-12-19T10:15:00Z", base), "Expires in 15m");
  assert.equal(formatDraftExpiryCountdown("2026-12-19T09:59:00Z", base), "Expired");
});

test("normalizeDraftEditForm & buildDraftPatchPayload round-trip fields accurately", () => {
  const draft = {
    draftId: "d1",
    fields: {
      vendorName: "Uber India",
      total: "250.00",
      currency: "INR",
      invoiceDate: "2026-12-19",
      category: "Transport",
      paymentMethod: "UPI",
      expenseType: "BUSINESS",
      tags: ["cab", "airport"],
      notes: "Client visit",
    },
  };
  const form = normalizeDraftEditForm(draft);
  assert.equal(form.vendorName, "Uber India");
  assert.equal(form.tagsText, "cab, airport");
  const patch = buildDraftPatchPayload({ ...form, total: " 310.50 ", tagsText: "cab, travel" });
  assert.equal(patch.total, "310.50");
  assert.deepEqual(patch.tags, ["cab", "travel"]);
});

test("updateDraftCardInMessages marks confirmed and discarded states without mutating siblings", () => {
  const msgs = [
    {
      role: "assistant",
      content: "Created draft.",
      artifacts: [
        { type: "draftCard", draft: { draftId: "d1", fields: { vendorName: "Uber" } } },
        { type: "draftCard", draft: { draftId: "d2", fields: { vendorName: "Swiggy" } } },
      ],
    },
  ];
  const afterConfirm = updateDraftCardInMessages(msgs, "d1", {
    confirmedExpense: { expenseId: "d1", status: "CONFIRMED" },
  });
  assert.equal(afterConfirm[0].artifacts[0].draftState, "CONFIRMED");
  assert.equal(afterConfirm[0].artifacts[1].draftState, undefined);

  const afterDiscard = updateDraftCardInMessages(afterConfirm, "d2", { discarded: true });
  assert.equal(afterDiscard[0].artifacts[1].draftState, "DISCARDED");
});
