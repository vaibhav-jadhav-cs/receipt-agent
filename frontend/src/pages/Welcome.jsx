import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createTelegramLinkCode,
  getMySetup,
  getTelegramStatus,
  updateMySetup,
} from "../api/client";
import {
  BILL_SIZE_LABELS,
  BUSINESS_TYPE_OPTIONS,
  PERSONAL_GOAL_OPTIONS,
  buildLocalSetupSummary,
  getWizardScreens,
} from "../utils/setupUi";

export default function Welcome({ onComplete, onSkip }) {
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [stepIdx, setStepIdx] = useState(0);
  const [setup, setSetup] = useState({
    accountType: "PERSONAL",
    businessType: "KIRANA",
    shopName: "",
    gstin: "",
    buysOnCredit: "SOMETIMES",
    billSizeBand: "MEDIUM",
    hasAccountant: true,
    accountantEmail: "",
    trackGoals: ["HOUSEHOLD", "WARRANTIES", "SUBSCRIPTIONS"],
    budgetMode: "AUTO",
    channels: ["IN_APP"],
    language: "en",
    quietHours: { start: "21:00", end: "08:00", timezone: "Asia/Kolkata" },
    digestFrequency: "WEEKLY",
    digestDay: "sun",
    digestHour: 9,
    autopilotEnabled: true,
  });
  const [emailConfigured, setEmailConfigured] = useState(false);
  const [enableTelegram, setEnableTelegram] = useState(false);
  const [gstinHint, setGstinHint] = useState(null);
  const [tgStatus, setTgStatus] = useState(null);
  const [tgLink, setTgLink] = useState(null);

  const loadSetup = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [res, tgRes] = await Promise.all([
        getMySetup(),
        getTelegramStatus().catch(() => null),
      ]);
      if (res?.setup) {
        setSetup((prev) => ({
          ...prev,
          ...res.setup,
          shopName: res.setup.shopName || "",
          gstin: res.setup.gstin || "",
          accountantEmail: res.setup.accountantEmail || "",
        }));
      }
      setEmailConfigured(Boolean(res?.emailConfig?.configured));
      setEnableTelegram(Boolean(res?.enableTelegram));
      if (res?.gstinCheck?.provided) setGstinHint(res.gstinCheck);
      if (tgRes) setTgStatus(tgRes);
      const savedStep = Number(res?.setupWizardStep || 1);
      if (!res?.setupCompleted && savedStep > 1) {
        setStepIdx(Math.max(0, savedStep - 1));
      } else {
        setStepIdx(0);
      }
    } catch (err) {
      setError(err.message || "Could not load setup.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadSetup();
  }, [loadSetup]);

  const screens = useMemo(() => getWizardScreens(setup.accountType), [setup.accountType]);
  const safeIdx = Math.min(stepIdx, screens.length - 1);
  const currentScreen = screens[safeIdx];

  async function savePatch(patch) {
    setSaving(true);
    setError("");
    try {
      const res = await updateMySetup(patch);
      if (res?.gstinCheck?.provided) {
        setGstinHint(res.gstinCheck);
      } else if ("gstin" in patch) {
        setGstinHint(null);
      }
      return res;
    } catch (err) {
      setError(err.message || "Could not save your choice.");
      return null;
    } finally {
      setSaving(false);
    }
  }

  function buildPayloadForScreen(screenName, nextStepNum) {
    const base = { setupWizardStep: nextStepNum };
    if (screenName === "accountType") {
      return { ...base, accountType: setup.accountType };
    }
    if (screenName === "businessBasics") {
      return {
        ...base,
        accountType: "BUSINESS",
        shopName: setup.shopName || null,
        businessType: setup.businessType || "KIRANA",
        gstin: setup.gstin || null,
      };
    }
    if (screenName === "howYouBuy") {
      return {
        ...base,
        buysOnCredit: setup.buysOnCredit || "SOMETIMES",
        billSizeBand: setup.billSizeBand || "MEDIUM",
      };
    }
    if (screenName === "reports") {
      return {
        ...base,
        hasAccountant: Boolean(setup.hasAccountant),
        accountantEmail: setup.hasAccountant && setup.accountantEmail ? setup.accountantEmail : null,
      };
    }
    if (screenName === "personalBasics") {
      return {
        ...base,
        accountType: "PERSONAL",
        trackGoals: setup.trackGoals || [],
      };
    }
    if (screenName === "helpLevel") {
      return { ...base, budgetMode: setup.budgetMode || "AUTO" };
    }
    if (screenName === "reminders") {
      return { ...base, trackGoals: setup.trackGoals || [] };
    }
    if (screenName === "channels") {
      return {
        ...base,
        channels: setup.channels?.length ? setup.channels : ["IN_APP"],
        language: setup.language || "en",
        quietHours: setup.quietHours || { start: "21:00", end: "08:00", timezone: "Asia/Kolkata" },
        digestFrequency: setup.digestFrequency || "WEEKLY",
        digestHour: Number(setup.digestHour ?? 9),
      };
    }
    if (screenName === "autopilot") {
      return { ...base, autopilotEnabled: Boolean(setup.autopilotEnabled) };
    }
    return base;
  }

  async function handleNext() {
    const nextIdx = Math.min(screens.length - 1, safeIdx + 1);
    const payload = buildPayloadForScreen(currentScreen, nextIdx + 1);
    const res = await savePatch(payload);
    if (res) {
      setStepIdx(nextIdx);
    }
  }

  function handleBack() {
    if (safeIdx > 0) {
      setStepIdx(safeIdx - 1);
    }
  }

  async function handleSkip() {
    const res = await savePatch({ accountType: setup.accountType || "PERSONAL", skip: true });
    if (res) {
      onSkip?.(res);
    }
  }

  async function handleFinish() {
    const res = await savePatch({
      ...buildPayloadForScreen(currentScreen, screens.length),
      accountType: setup.accountType,
      autopilotEnabled: Boolean(setup.autopilotEnabled),
      complete: true,
    });
    if (res) {
      onComplete?.(res);
    }
  }

  function toggleGoal(goalId) {
    setSetup((prev) => {
      const cur = Array.isArray(prev.trackGoals) ? prev.trackGoals : [];
      const next = cur.includes(goalId) ? cur.filter((g) => g !== goalId) : [...cur, goalId];
      return { ...prev, trackGoals: next };
    });
  }

  function toggleChannel(chId) {
    setSetup((prev) => {
      const cur = Array.isArray(prev.channels) ? prev.channels : ["IN_APP"];
      let next = cur.includes(chId) ? cur.filter((c) => c !== chId) : [...cur, chId];
      if (next.length === 0) next = ["IN_APP"];
      return { ...prev, channels: next };
    });
  }

  async function handleConnectTelegram() {
    try {
      const res = await createTelegramLinkCode();
      setTgLink(res);
    } catch (err) {
      setError(err.message || "Could not generate Telegram link.");
    }
  }

  if (loading) {
    return (
      <main className="page-container" style={{ maxWidth: 640, margin: "2rem auto" }}>
        <div className="card">
          <p className="muted">Preparing your setup...</p>
        </div>
      </main>
    );
  }

  const checklist = buildLocalSetupSummary(setup);

  return (
    <main className="page-container" style={{ maxWidth: 640, margin: "1.5rem auto", padding: "0 1rem" }}>
      <section className="card" aria-label="Setup wizard">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "1rem" }}>
          <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }} aria-label={`Step ${safeIdx + 1} of ${screens.length}`}>
            {screens.map((s, idx) => (
              <span
                key={s}
                style={{
                  width: idx === safeIdx ? 20 : 8,
                  height: 8,
                  borderRadius: 999,
                  background: idx <= safeIdx ? "var(--primary, #4f46e5)" : "var(--border, #e5e7eb)",
                  transition: "width 150ms ease",
                }}
              />
            ))}
          </div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={handleSkip} disabled={saving}>
            Skip for now
          </button>
        </div>

        {error && <div className="alert alert-error" role="alert" style={{ marginBottom: "1rem" }}>{error}</div>}

        {currentScreen === "accountType" && (
          <div>
            <h1 style={{ marginTop: 0 }}>How will you use Receipt Agent?</h1>
            <p className="muted">We'll hide everything you don't need. You can change this anytime.</p>
            <div style={{ display: "grid", gap: "0.75rem", marginTop: "1rem" }}>
              <button
                type="button"
                className={`card ${setup.accountType === "PERSONAL" ? "card-selected" : ""}`}
                style={{
                  textAlign: "left",
                  cursor: "pointer",
                  border: setup.accountType === "PERSONAL" ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                }}
                onClick={() => setSetup((p) => ({ ...p, accountType: "PERSONAL" }))}
              >
                <strong>For myself (personal)</strong>
                <div className="muted" style={{ fontSize: "0.9rem" }}>Household spending, warranties, subscriptions, and work claims</div>
              </button>
              <button
                type="button"
                className={`card ${setup.accountType === "BUSINESS" ? "card-selected" : ""}`}
                style={{
                  textAlign: "left",
                  cursor: "pointer",
                  border: setup.accountType === "BUSINESS" ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                }}
                onClick={() => setSetup((p) => ({ ...p, accountType: "BUSINESS" }))}
              >
                <strong>For my shop / business (vendor)</strong>
                <div className="muted" style={{ fontSize: "0.9rem" }}>Supplier bills, GST packs, udhaar credit, and CA-ready reports</div>
              </button>
            </div>
          </div>
        )}

        {currentScreen === "businessBasics" && (
          <div>
            <h1 style={{ marginTop: 0 }}>Tell us about your business</h1>
            <div style={{ display: "grid", gap: "1rem" }}>
              <label>
                <span>Shop or business name (optional)</span>
                <input
                  type="text"
                  maxLength={100}
                  value={setup.shopName}
                  onChange={(e) => setSetup((p) => ({ ...p, shopName: e.target.value }))}
                  placeholder="e.g. Sharma Kirana"
                />
              </label>
              <div>
                <div style={{ marginBottom: "0.4rem", fontWeight: 500 }}>Business type</div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}>
                  {BUSINESS_TYPE_OPTIONS.map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={`btn ${setup.businessType === opt.id ? "btn-primary" : "btn-secondary"}`}
                      onClick={() => setSetup((p) => ({ ...p, businessType: opt.id }))}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
              <label>
                <span>GSTIN (optional — or add it later)</span>
                <input
                  type="text"
                  maxLength={15}
                  value={setup.gstin}
                  onChange={(e) => setSetup((p) => ({ ...p, gstin: e.target.value.toUpperCase() }))}
                  placeholder="I'll add it later"
                />
                {gstinHint?.provided && gstinHint.status !== "VALID" && (
                  <small className="muted">{gstinHint.message}</small>
                )}
              </label>
            </div>
          </div>
        )}

        {currentScreen === "howYouBuy" && (
          <div>
            <h1 style={{ marginTop: 0 }}>How do you buy from suppliers?</h1>
            <div style={{ display: "grid", gap: "1.25rem" }}>
              <div>
                <div style={{ marginBottom: "0.5rem", fontWeight: 500 }}>Do you buy on credit (udhaar) from suppliers?</div>
                <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
                  {[
                    { id: "YES", label: "Yes" },
                    { id: "SOMETIMES", label: "Sometimes" },
                    { id: "NO", label: "No (cash / UPI only)" },
                  ].map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={`btn ${setup.buysOnCredit === opt.id ? "btn-primary" : "btn-secondary"}`}
                      onClick={() => setSetup((p) => ({ ...p, buysOnCredit: opt.id }))}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
              <div>
                <div style={{ marginBottom: "0.5rem", fontWeight: 500 }}>Typical supplier bill size</div>
                <div style={{ display: "grid", gap: "0.5rem" }}>
                  {Object.entries(BILL_SIZE_LABELS).map(([band, info]) => (
                    <button
                      key={band}
                      type="button"
                      className="card"
                      style={{
                        textAlign: "left",
                        cursor: "pointer",
                        border: setup.billSizeBand === band ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                      }}
                      onClick={() => setSetup((p) => ({ ...p, billSizeBand: band }))}
                    >
                      <strong>{info.label}</strong>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>
        )}

        {currentScreen === "reports" && (
          <div>
            <h1 style={{ marginTop: 0 }}>Do you share bills with a CA or accountant?</h1>
            <div style={{ display: "grid", gap: "1rem" }}>
              <div style={{ display: "flex", gap: "0.5rem" }}>
                <button
                  type="button"
                  className={`btn ${setup.hasAccountant ? "btn-primary" : "btn-secondary"}`}
                  onClick={() => setSetup((p) => ({ ...p, hasAccountant: true }))}
                >
                  Yes
                </button>
                <button
                  type="button"
                  className={`btn ${!setup.hasAccountant ? "btn-primary" : "btn-secondary"}`}
                  onClick={() => setSetup((p) => ({ ...p, hasAccountant: false, accountantEmail: "" }))}
                >
                  No
                </button>
              </div>
              {setup.hasAccountant && (
                <label>
                  <span>Accountant email (optional, for your pack reference only)</span>
                  <input
                    type="email"
                    maxLength={120}
                    value={setup.accountantEmail}
                    onChange={(e) => setSetup((p) => ({ ...p, accountantEmail: e.target.value }))}
                    placeholder="ca@example.com"
                  />
                  <small className="muted">We never email your accountant automatically — we only remind you.</small>
                </label>
              )}
            </div>
          </div>
        )}

        {currentScreen === "personalBasics" && (
          <div>
            <h1 style={{ marginTop: 0 }}>What do you want to track?</h1>
            <p className="muted">Pick all that apply. We'll turn on only those features.</p>
            <div style={{ display: "grid", gap: "0.6rem" }}>
              {PERSONAL_GOAL_OPTIONS.map((opt) => {
                const active = (setup.trackGoals || []).includes(opt.id);
                return (
                  <button
                    key={opt.id}
                    type="button"
                    className="card"
                    style={{
                      textAlign: "left",
                      cursor: "pointer",
                      border: active ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                    }}
                    onClick={() => toggleGoal(opt.id)}
                  >
                    <strong>{active ? "✓ " : ""}{opt.label}</strong>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {currentScreen === "helpLevel" && (
          <div>
            <h1 style={{ marginTop: 0 }}>How should budgets work?</h1>
            <div style={{ display: "grid", gap: "0.75rem" }}>
              <button
                type="button"
                className="card"
                style={{
                  textAlign: "left",
                  cursor: "pointer",
                  border: setup.budgetMode === "AUTO" ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                }}
                onClick={() => setSetup((p) => ({ ...p, budgetMode: "AUTO" }))}
              >
                <strong>Set them up automatically from my history (recommended)</strong>
                <div className="muted" style={{ fontSize: "0.9rem" }}>Zero setup — we learn your usual spending over 3 weeks.</div>
              </button>
              <button
                type="button"
                className="card"
                style={{
                  textAlign: "left",
                  cursor: "pointer",
                  border: setup.budgetMode === "MANUAL" ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                }}
                onClick={() => setSetup((p) => ({ ...p, budgetMode: "MANUAL" }))}
              >
                <strong>I'll set my own</strong>
                <div className="muted" style={{ fontSize: "0.9rem" }}>Create custom monthly category budgets on the Budgets page.</div>
              </button>
            </div>
          </div>
        )}

        {currentScreen === "reminders" && (
          <div>
            <h1 style={{ marginTop: 0 }}>Which reminders are helpful?</h1>
            <div style={{ display: "grid", gap: "0.6rem" }}>
              {[
                { id: "WARRANTIES", label: "Warranty expiry alerts" },
                { id: "SUBSCRIPTIONS", label: "Subscription renewal alerts" },
                { id: "HOUSEHOLD", label: "Weekly spending note" },
              ].map((opt) => {
                const active = (setup.trackGoals || []).includes(opt.id);
                return (
                  <button
                    key={opt.id}
                    type="button"
                    className="card"
                    style={{
                      textAlign: "left",
                      cursor: "pointer",
                      border: active ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                    }}
                    onClick={() => toggleGoal(opt.id)}
                  >
                    <strong>{active ? "✓ " : ""}{opt.label}</strong>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {currentScreen === "channels" && (
          <div>
            <h1 style={{ marginTop: 0 }}>How should I reach you?</h1>
            <div style={{ display: "grid", gap: "1rem" }}>
              <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className={`btn ${(setup.channels || []).includes("IN_APP") ? "btn-primary" : "btn-secondary"}`}
                  onClick={() => toggleChannel("IN_APP")}
                >
                  In-app only
                </button>
                {enableTelegram && (
                  <button
                    type="button"
                    className={`btn ${(setup.channels || []).includes("TELEGRAM") ? "btn-primary" : "btn-secondary"}`}
                    onClick={() => toggleChannel("TELEGRAM")}
                  >
                    Telegram
                  </button>
                )}
                {emailConfigured && (
                  <button
                    type="button"
                    className={`btn ${(setup.channels || []).includes("EMAIL") ? "btn-primary" : "btn-secondary"}`}
                    onClick={() => toggleChannel("EMAIL")}
                  >
                    Email
                  </button>
                )}
              </div>

              {enableTelegram && (setup.channels || []).includes("TELEGRAM") && (
                <div className="card" style={{ padding: "0.75rem" }}>
                  {tgStatus?.connected ? (
                    <span>Telegram is connected (@{tgStatus.botUsername}).</span>
                  ) : (
                    <div>
                      <button type="button" className="btn btn-secondary btn-sm" onClick={handleConnectTelegram}>
                        Get Telegram link code
                      </button>
                      {tgLink?.deepLink && (
                        <div style={{ marginTop: "0.5rem", fontSize: "0.9rem" }}>
                          Open <a href={tgLink.deepLink} target="_blank" rel="noreferrer">{tgLink.deepLink}</a> (code: <code>{tgLink.code}</code>)
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}

              <div>
                <div style={{ marginBottom: "0.4rem", fontWeight: 500 }}>Language</div>
                <div style={{ display: "flex", gap: "0.5rem" }}>
                  <button
                    type="button"
                    className={`btn ${setup.language === "en" ? "btn-primary" : "btn-secondary"}`}
                    onClick={() => setSetup((p) => ({ ...p, language: "en" }))}
                  >
                    English
                  </button>
                  <button
                    type="button"
                    className={`btn ${setup.language === "hinglish" ? "btn-primary" : "btn-secondary"}`}
                    onClick={() => setSetup((p) => ({ ...p, language: "hinglish" }))}
                  >
                    Hinglish
                  </button>
                </div>
              </div>

              <div className="muted" style={{ fontSize: "0.88rem" }}>
                Quiet hours: {setup.quietHours?.start || "21:00"} to {setup.quietHours?.end || "08:00"} IST ·{" "}
                Digest: {setup.digestFrequency === "DAILY" ? "Daily" : "Weekly"} at {setup.digestHour ?? 9}:00 AM
              </div>
            </div>
          </div>
        )}

        {currentScreen === "autopilot" && (
          <div>
            <h1 style={{ marginTop: 0 }}>Autopilot</h1>
            <p className="muted">
              Receipt Agent can approve clean, routine bills automatically and only ask you when something looks unusual.
            </p>
            <div style={{ display: "grid", gap: "0.75rem", marginTop: "1rem" }}>
              <button
                type="button"
                className="card"
                style={{
                  textAlign: "left",
                  cursor: "pointer",
                  border: setup.autopilotEnabled ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                }}
                onClick={() => setSetup((p) => ({ ...p, autopilotEnabled: true }))}
              >
                <strong>Handle routine bills for me (recommended)</strong>
              </button>
              <button
                type="button"
                className="card"
                style={{
                  textAlign: "left",
                  cursor: "pointer",
                  border: !setup.autopilotEnabled ? "2px solid var(--primary, #4f46e5)" : "1px solid var(--border, #e5e7eb)",
                }}
                onClick={() => setSetup((p) => ({ ...p, autopilotEnabled: false }))}
              >
                <strong>Ask me every time</strong>
              </button>
            </div>
          </div>
        )}

        {currentScreen === "summary" && (
          <div>
            <h1 style={{ marginTop: 0 }}>Here is what I'll do for you automatically</h1>
            <ul style={{ display: "grid", gap: "0.5rem", paddingLeft: "1.25rem", marginTop: "1rem" }}>
              {checklist.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
            <p className="muted" style={{ fontSize: "0.9rem", marginTop: "1rem" }}>
              You can change any of these anytime in Settings (My setup).
            </p>
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "space-between", marginTop: "1.5rem", gap: "0.75rem" }}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={handleBack}
            disabled={safeIdx === 0 || saving}
          >
            Back
          </button>
          {currentScreen === "summary" ? (
            <button type="button" className="btn btn-primary" onClick={handleFinish} disabled={saving}>
              {saving ? "Saving..." : "Start"}
            </button>
          ) : (
            <button type="button" className="btn btn-primary" onClick={handleNext} disabled={saving}>
              {saving ? "Saving..." : "Next"}
            </button>
          )}
        </div>
      </section>
    </main>
  );
}
