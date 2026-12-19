import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import {
  buildApplyPatchPayload,
  buildInitialDiffSelection,
  buildUndoPatchPayload,
  getSpeechRecognitionCtor,
} from "./voiceEdit.js";

test("buildInitialDiffSelection unchecks check-flagged fields by default", () => {
  const selection = buildInitialDiffSelection({
    total: { old: "100.00", new: "2500.00", confidence: 0.9, flag: "check" },
    category: { old: "Other", new: "Groceries", confidence: 0.95 },
  });
  assert.deepEqual(selection, { total: false, category: true });
});

test("buildApplyPatchPayload includes only checked fields with baseVersion and undo data", () => {
  const patch = {
    total: { old: "100.00", new: "2500.00", confidence: 0.9, flag: "check" },
    category: { old: "Other", new: "Groceries", confidence: 0.95 },
    tags: { old: ["trip"], new: ["trip", "office"], confidence: 0.9 },
  };
  const built = buildApplyPatchPayload({
    patch,
    selectedFields: { total: false, category: true, tags: true },
    baseVersion: 4,
  });
  assert.deepEqual(built.payload, {
    version: 4,
    category: "Groceries",
    tags: ["trip", "office"],
  });
  assert.deepEqual(built.previousValues, {
    category: "Other",
    tags: ["trip"],
  });
  assert.deepEqual(built.appliedFields, ["category", "tags"]);

  const undo = buildUndoPatchPayload({
    previousValues: built.previousValues,
    currentVersion: 5,
  });
  assert.deepEqual(undo, {
    version: 5,
    category: "Other",
    tags: ["trip"],
  });
});

test("buildApplyPatchPayload returns null when zero fields selected", () => {
  assert.equal(
    buildApplyPatchPayload({
      patch: { total: { old: "10", new: "20", confidence: 0.9 } },
      selectedFields: { total: false },
      baseVersion: 1,
    }),
    null
  );
});

test("getSpeechRecognitionCtor returns null on unsupported browsers (e.g. Firefox)", () => {
  assert.equal(getSpeechRecognitionCtor({}), null);
  assert.equal(getSpeechRecognitionCtor(null), null);
  const FakeCtor = function FakeSpeech() {};
  assert.equal(getSpeechRecognitionCtor({ webkitSpeechRecognition: FakeCtor }), FakeCtor);
});

test("frontend src never uses dangerouslySetInnerHTML", () => {
  const srcDir = path.resolve("src");
  const stack = [srcDir];
  while (stack.length > 0) {
    const dir = stack.pop();
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        stack.push(full);
      } else if (/\.(js|jsx|mjs)$/.test(entry.name) && !entry.name.endsWith(".test.mjs")) {
        const text = fs.readFileSync(full, "utf8");
        assert.equal(
          text.includes("dangerouslySetInnerHTML"),
          false,
          `Found forbidden dangerouslySetInnerHTML in ${full}`
        );
      }
    }
  }
});
