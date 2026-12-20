#!/usr/bin/env node
/**
 * Repeatable Release-Candidate E2E & Contract Verification Script.
 * Verifies:
 *  1. Frontend dev server responds on http://localhost:5173
 *  2. All frontend navigation tests pass
 *  3. Production dist/ initial JS bundle < 250 KB gzipped
 *  4. Live API protected routes reject unauthenticated requests with 401
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { execSync } from "node:child_process";

const ROOT = path.resolve(import.meta.dirname, "..", "..");
const FRONTEND_DIR = path.join(ROOT, "frontend");
const BASE_URL = process.env.E2E_BASE_URL || "http://localhost:5173";
const API_URL = process.env.VITE_API_URL || "https://f0la30j7r1.execute-api.us-east-1.amazonaws.com";

async function main() {
  const results = [];

  // 1. Frontend dev server reachability
  const t0 = Date.now();
  const homeRes = await fetch(BASE_URL);
  assert.equal(homeRes.status, 200, `Expected 200 from ${BASE_URL}`);
  const html = await homeRes.text();
  assert.ok(html.includes("Receipt Agent") || html.includes("root"), "HTML shell missing app root");
  results.push({ step: "frontend_shell", status: "PASS", ms: Date.now() - t0 });

  // 2. Frontend unit tests (navigation, lobby, autopilot, drafts, uploadQueue, XSS guard)
  const t1 = Date.now();
  execSync("node --test src/utils/*.test.mjs", { cwd: FRONTEND_DIR, stdio: "pipe" });
  results.push({ step: "frontend_unit_tests", status: "PASS", ms: Date.now() - t1 });

  // 3. Initial bundle size check (< 250 KB gzipped)
  const assetsDir = path.join(FRONTEND_DIR, "dist", "assets");
  if (fs.existsSync(assetsDir)) {
    const files = fs.readdirSync(assetsDir);
    const initialChunks = files.filter((f) => /^(index|vendor-react|vendor-amplify)-.*\.js$/.test(f));
    let totalGz = 0;
    for (const f of initialChunks) {
      const buf = fs.readFileSync(path.join(assetsDir, f));
      totalGz += zlib.gzipSync(buf).length;
    }
    const kb = +(totalGz / 1024).toFixed(2);
    assert.ok(kb < 250, `Initial JS gzipped ${kb} KB exceeds 250 KB`);
    results.push({ step: "bundle_size_kb_gz", status: "PASS", value: kb });
  }

  // 4. Protected API routes enforce 401 without JWT
  for (const route of ["/expenses", "/receipts", "/analytics/summary", "/me/setup", "/autopilot/activity"]) {
    const r = await fetch(`${API_URL}${route}`);
    assert.equal(r.status, 401, `Expected 401 for unauthenticated GET ${route}, got ${r.status}`);
  }
  results.push({ step: "api_unauth_401", status: "PASS", count: 5 });

  console.log(JSON.stringify({ ok: true, results }, null, 2));
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
