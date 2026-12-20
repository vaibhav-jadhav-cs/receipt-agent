import { useCallback, useEffect, useState } from "react";
import {
  createCategory,
  createTelegramLinkCode,
  deleteCategory,
  deleteRule,
  disconnectTelegram,
  getAutopilotSettings,
  getCategories,
  getExportJobStatus,
  getMyPrefs,
  getMySetup,
  getTelegramStatus,
  listRules,
  sendTestEmail,
  startDataDeleteJob,
  startDataExportJob,
  switchAccountType,
  undoAutopilotAction,
  updateAutopilotSettings,
  updateMyPrefs,
  updateMySetup,
} from "../api/client";
import Icon from "../components/Icon";
import StatusBadge from "../components/StatusBadge";
import {
  BILL_SIZE_LABELS,
  BUSINESS_TYPE_OPTIONS,
  PERSONAL_GOAL_OPTIONS,
} from "../utils/setupUi";
import { HUMAN_RULES, normalizeAutopilotViewSettings } from "../utils/autopilotUi";

const ALERT_TYPE_LABELS = [
  { key: "WARRANTY_EXPIRING", label: "Warranty expiring within 7 days" },
  { key: "REFUND_OVERDUE", label: "Refund overdue" },
  { key: "BUDGET_EXCEEDED", label: "Budget exceeded (100%+)" },
  { key: "POSSIBLE_DUPLICATE_PAYMENT", label: "Possible duplicate payment" },
  { key: "PRICE_INCREASE", label: "Unit price increase above threshold" },
];

export default function Settings({ onAccountDeleted, onRunSetupAgain, onSetupUpdated }) {
  const [activeTab, setActiveTab] = useState("about");
  const [setup, setSetup] = useState(null);
  const [apSettings, setApSettings] = useState(null);
  const [enableTelegram, setEnableTelegram] = useState(false);
  const [switchPreview, setSwitchPreview] = useState(null);
  const [lastAuditId, setLastAuditId] = useState("");
  const [categories, setCategories] = useState([]);
  const [rules, setRules] = useState([]);
  const [prefs, setPrefs] = useState(null);
  const [emailConfig, setEmailConfig] = useState(null);
  const [newCategoryName, setNewCategoryName] = useState("");
  const [reassignTarget, setReassignTarget] = useState({});
  const [pendingDeleteName, setPendingDeleteName] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [exportJob, setExportJob] = useState(null);
  const [exportStarting, setExportStarting] = useState(false);
  const [deleteConfirmText, setDeleteConfirmText] = useState("");
  const [deleteCognitoAccount, setDeleteCognitoAccount] = useState(true);
  const [deleteJob, setDeleteJob] = useState(null);
  const [deleteStarting, setDeleteStarting] = useState(false);
  const [telegramStatus, setTelegramStatus] = useState(null);
  const [telegramLinkInfo, setTelegramLinkInfo] = useState(null);
  const [telegramBusy, setTelegramBusy] = useState(false);
  const [telegramCopied, setTelegramCopied] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [catRes, ruleRes, prefsRes, tgRes, setupRes, apRes] = await Promise.all([
        getCategories(),
        listRules(),
        getMyPrefs().catch(() => null),
        getTelegramStatus().catch(() => null),
        getMySetup().catch(() => null),
        getAutopilotSettings().catch(() => null),
      ]);
      setCategories(catRes.categories || []);
      setRules(ruleRes.rules || []);
      if (prefsRes?.prefs) setPrefs(prefsRes.prefs);
      if (prefsRes?.emailConfig) setEmailConfig(prefsRes.emailConfig);
      if (tgRes) setTelegramStatus(tgRes);
      if (setupRes?.setup) {
        setSetup({
          ...setupRes.setup,
          shopName: setupRes.setup.shopName || "",
          gstin: setupRes.setup.gstin || "",
          accountantEmail: setupRes.setup.accountantEmail || "",
        });
        setEnableTelegram(Boolean(setupRes.enableTelegram));
      }
      if (apRes?.settings) {
        setApSettings(normalizeAutopilotViewSettings(apRes.settings));
      }
    } catch (err) {
      setError(err.message || "Failed to load settings.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!exportJob?.jobId) return undefined;
    if (exportJob.status === "DONE" || exportJob.status === "FAILED") return undefined;
    let active = true;
    const timer = setTimeout(async () => {
      try {
        const res = await getExportJobStatus(exportJob.jobId);
        if (active && res?.job) {
          setExportJob(res.job);
        }
      } catch (err) {
        if (active) setError(err.message || "Failed to poll data export status.");
      }
    }, 2000);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [exportJob]);

  useEffect(() => {
    if (!deleteJob?.jobId) return undefined;
    if (deleteJob.status === "DONE" || deleteJob.status === "FAILED") return undefined;
    let active = true;
    const timer = setTimeout(async () => {
      try {
        const res = await getExportJobStatus(deleteJob.jobId);
        if (active && res?.job) {
          setDeleteJob(res.job);
          if (res.job.status === "DONE" && typeof onAccountDeleted === "function") {
            setTimeout(() => {
              onAccountDeleted();
            }, 2500);
          }
        }
      } catch (err) {
        if (active) setError(err.message || "Failed to poll account deletion status.");
      }
    }, 2000);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [deleteJob, onAccountDeleted]);

  async function handleConnectTelegram() {
    setTelegramBusy(true);
    setError("");
    setInfo("");
    setTelegramCopied(false);
    try {
      const res = await createTelegramLinkCode();
      setTelegramLinkInfo(res);
    } catch (err) {
      setError(err.message || "Failed to generate Telegram link code.");
    } finally {
      setTelegramBusy(false);
    }
  }

  async function handleCopyTelegramCode() {
    if (!telegramLinkInfo?.code) return;
    try {
      await navigator.clipboard.writeText(telegramLinkInfo.code);
      setTelegramCopied(true);
      setTimeout(() => setTelegramCopied(false), 2000);
    } catch {
      setError("Could not copy code to clipboard. Please copy it manually.");
    }
  }

  async function handleDisconnectTelegram() {
    setTelegramBusy(true);
    setError("");
    setInfo("");
    try {
      const res = await disconnectTelegram();
      setTelegramStatus(res);
      setTelegramLinkInfo(null);
      setInfo("Telegram bot disconnected.");
    } catch (err) {
      setError(err.message || "Failed to disconnect Telegram bot.");
    } finally {
      setTelegramBusy(false);
    }
  }

  async function handleStartDataExport() {
    setExportStarting(true);
    setError("");
    setInfo("");
    try {
      const res = await startDataExportJob();
      if (res?.job) {
        setExportJob(res.job);
        setInfo("Preparing your personal data archive...");
      }
    } catch (err) {
      setError(err.message || "Failed to start data export.");
    } finally {
      setExportStarting(false);
    }
  }

  async function handleStartDataDelete(event) {
    event.preventDefault();
    if (deleteConfirmText.trim() !== "DELETE MY DATA") {
      setError('Please type "DELETE MY DATA" exactly to confirm permanent deletion.');
      return;
    }
    setDeleteStarting(true);
    setError("");
    setInfo("");
    try {
      const res = await startDataDeleteJob({
        confirm: deleteConfirmText.trim(),
        deleteAccount: deleteCognitoAccount,
      });
      if (res?.job) {
        setDeleteJob(res.job);
      }
    } catch (err) {
      setError(err.message || "Failed to start account data deletion.");
    } finally {
      setDeleteStarting(false);
    }
  }

  async function handleAddCategory(event) {
    event.preventDefault();
    const trimmed = newCategoryName.trim();
    if (!trimmed) return;
    setBusy(true);
    setError("");
    setInfo("");
    try {
      await createCategory(trimmed);
      setNewCategoryName("");
      setInfo(`Added category '${trimmed}'.`);
      await loadAll();
    } catch (err) {
      setError(err.message || "Unable to create category.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteCategory(name, reassignTo) {
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const res = await deleteCategory(name, reassignTo);
      setPendingDeleteName("");
      setInfo(
        res.reassignedCount > 0
          ? `Deleted '${name}' and reassigned ${res.reassignedCount} expense(s) to '${reassignTo}'.`
          : `Deleted category '${name}'.`
      );
      await loadAll();
    } catch (err) {
      if (err.code === "CATEGORY_IN_USE") {
        setPendingDeleteName(name);
        setError(err.message);
      } else {
        setError(err.message || "Unable to delete category.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteRule(vendorKey) {
    setBusy(true);
    setError("");
    setInfo("");
    try {
      await deleteRule(vendorKey);
      setInfo(`Deleted learned rule for '${vendorKey}'.`);
      await loadAll();
    } catch (err) {
      setError(err.message || "Unable to delete rule.");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveSetupPatch(patch, message = "Setup saved.") {
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const res = await updateMySetup(patch);
      if (res?.setup) {
        setSetup({
          ...res.setup,
          shopName: res.setup.shopName || "",
          gstin: res.setup.gstin || "",
          accountantEmail: res.setup.accountantEmail || "",
        });
      }
      if (res?.presets?.autopilotSettings) {
        setApSettings(normalizeAutopilotViewSettings(res.presets.autopilotSettings));
      }
      if (res?.auditId) setLastAuditId(res.auditId);
      setInfo(message);
      onSetupUpdated?.(res);
    } catch (err) {
      setError(err.message || "Could not save setup.");
    } finally {
      setBusy(false);
    }
  }

  async function handlePreviewSwitchAccountType() {
    if (!setup) return;
    const target = setup.accountType === "BUSINESS" ? "PERSONAL" : "BUSINESS";
    setBusy(true);
    setError("");
    try {
      const res = await switchAccountType(target, false);
      setSwitchPreview(res?.preview || null);
    } catch (err) {
      setError(err.message || "Could not preview account switch.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmSwitchAccountType() {
    if (!switchPreview) return;
    setBusy(true);
    setError("");
    setInfo("");
    try {
      const res = await switchAccountType(switchPreview.toAccountType, true);
      setSwitchPreview(null);
      if (res?.setup) {
        setSetup({
          ...res.setup,
          shopName: res.setup.shopName || "",
          gstin: res.setup.gstin || "",
          accountantEmail: res.setup.accountantEmail || "",
        });
      }
      if (res?.presets?.autopilotSettings) {
        setApSettings(normalizeAutopilotViewSettings(res.presets.autopilotSettings));
      }
      if (res?.auditId) setLastAuditId(res.auditId);
      setInfo(`Switched to ${res?.setup?.accountType === "BUSINESS" ? "Shop / Business" : "Personal"}.`);
      onSetupUpdated?.(res);
    } catch (err) {
      setError(err.message || "Could not switch account type.");
    } finally {
      setBusy(false);
    }
  }

  async function handleUndoLastSetup() {
    if (!lastAuditId) return;
    setBusy(true);
    setError("");
    try {
      await undoAutopilotAction(lastAuditId);
      setLastAuditId("");
      setInfo("Previous setup restored.");
      await loadAll();
      onSetupUpdated?.();
    } catch (err) {
      setError(err.message || "Could not undo.");
    } finally {
      setBusy(false);
    }
  }

  const acctType = String(setup?.accountType || "PERSONAL").toUpperCase();

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>My setup</h2>
          <p className="muted">
            {acctType === "BUSINESS" ? "Shop / Business profile" : "Personal profile"} — change how Receipt Agent works for you.
          </p>
        </div>
        <div className="button-row">
          {onRunSetupAgain && (
            <button type="button" className="btn btn-secondary" onClick={onRunSetupAgain}>
              Run setup again
            </button>
          )}
          <button type="button" className="btn btn-secondary" onClick={loadAll} disabled={loading}>
            Refresh
          </button>
        </div>
      </div>

      <div className="tab-row" role="tablist" aria-label="My setup sections" style={{ maxWidth: "780px", flexWrap: "wrap" }}>
        <button type="button" role="tab" aria-selected={activeTab === "about"} className={`tab-btn ${activeTab === "about" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("about")}>
          About you
        </button>
        <button type="button" role="tab" aria-selected={activeTab === "bills"} className={`tab-btn ${activeTab === "bills" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("bills")}>
          How I handle your bills
        </button>
        <button type="button" role="tab" aria-selected={activeTab === "notifications"} className={`tab-btn ${activeTab === "notifications" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("notifications")}>
          Reminders &amp; reports
        </button>
        <button type="button" role="tab" aria-selected={activeTab === "reach"} className={`tab-btn ${activeTab === "reach" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("reach")}>
          How I reach you
        </button>
        <button type="button" role="tab" aria-selected={activeTab === "categories"} className={`tab-btn ${activeTab === "categories" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("categories")}>
          Categories ({categories.length})
        </button>
        <button type="button" role="tab" aria-selected={activeTab === "rules"} className={`tab-btn ${activeTab === "rules" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("rules")}>
          Learned Rules ({rules.length})
        </button>
        <button type="button" role="tab" aria-selected={activeTab === "privacy"} className={`tab-btn ${activeTab === "privacy" ? "tab-btn-active" : ""}`} onClick={() => setActiveTab("privacy")}>
          Privacy &amp; data
        </button>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {info && (
        <div className="alert alert-success" role="status" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem" }}>
          <span>{info}</span>
          {lastAuditId && (
            <button type="button" className="btn btn-secondary btn-sm" onClick={handleUndoLastSetup} disabled={busy}>
              Undo
            </button>
          )}
        </div>
      )}

      {loading ? (
        <p className="muted">Loading...</p>
      ) : activeTab === "about" && setup ? (
        <div style={{ display: "grid", gap: "1rem", maxWidth: 640 }}>
          {acctType === "BUSINESS" ? (
            <>
              <label>
                <span>Shop or business name</span>
                <input type="text" maxLength={100} value={setup.shopName} onChange={(e) => setSetup((p) => ({ ...p, shopName: e.target.value }))} />
              </label>
              <label>
                <span>Business type</span>
                <select value={setup.businessType || "KIRANA"} onChange={(e) => setSetup((p) => ({ ...p, businessType: e.target.value }))}>
                  {BUSINESS_TYPE_OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                </select>
              </label>
              <label>
                <span>GSTIN (optional)</span>
                <input type="text" maxLength={15} value={setup.gstin} onChange={(e) => setSetup((p) => ({ ...p, gstin: e.target.value.toUpperCase() }))} />
              </label>
              <label>
                <span>Do you buy on credit from suppliers?</span>
                <select value={setup.buysOnCredit || "SOMETIMES"} onChange={(e) => setSetup((p) => ({ ...p, buysOnCredit: e.target.value }))}>
                  <option value="YES">Yes</option>
                  <option value="SOMETIMES">Sometimes</option>
                  <option value="NO">No (cash / UPI only)</option>
                </select>
              </label>
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy}
                onClick={() => handleSaveSetupPatch({
                  shopName: setup.shopName || null,
                  businessType: setup.businessType || "KIRANA",
                  gstin: setup.gstin || null,
                  buysOnCredit: setup.buysOnCredit || "SOMETIMES",
                }, "Business profile saved.")}
              >
                Save profile
              </button>
            </>
          ) : (
            <>
              <div>
                <div style={{ fontWeight: 500, marginBottom: "0.4rem" }}>What you track</div>
                <div style={{ display: "grid", gap: "0.4rem" }}>
                  {PERSONAL_GOAL_OPTIONS.map((g) => {
                    const checked = (setup.trackGoals || []).includes(g.id);
                    return (
                      <label key={g.id} style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => {
                            const cur = setup.trackGoals || [];
                            const next = checked ? cur.filter((x) => x !== g.id) : [...cur, g.id];
                            setSetup((p) => ({ ...p, trackGoals: next }));
                          }}
                        />
                        <span>{g.label}</span>
                      </label>
                    );
                  })}
                </div>
              </div>
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy}
                onClick={() => handleSaveSetupPatch({ trackGoals: setup.trackGoals || [] }, "Personal preferences saved.")}
              >
                Save preferences
              </button>
            </>
          )}

          <div className="card" style={{ marginTop: "0.5rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
              <div>
                <strong>Change account type</strong>
                <div className="muted" style={{ fontSize: "0.88rem" }}>
                  Switch between Personal and Shop / Business. Your previous choices are kept safely if you switch back.
                </div>
              </div>
              <button type="button" className="btn btn-secondary" onClick={handlePreviewSwitchAccountType} disabled={busy}>
                Switch to {acctType === "BUSINESS" ? "Personal" : "Shop / Business"}
              </button>
            </div>
            {switchPreview && (
              <div className="alert alert-warning" style={{ marginTop: "0.75rem" }}>
                <strong>Confirm switch to {switchPreview.toAccountType === "BUSINESS" ? "Shop / Business" : "Personal"}:</strong>
                <ul style={{ margin: "0.4rem 0 0.6rem 1.25rem", padding: 0 }}>
                  {switchPreview.changes.map((c) => <li key={c}>{c}</li>)}
                </ul>
                <div className="button-row">
                  <button type="button" className="btn btn-primary btn-sm" onClick={handleConfirmSwitchAccountType} disabled={busy}>
                    Confirm switch
                  </button>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => setSwitchPreview(null)}>
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      ) : activeTab === "bills" && setup ? (
        <div style={{ display: "grid", gap: "1rem", maxWidth: 640 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem" }}>
            <div>
              <strong>{setup.autopilotEnabled ? "Autopilot is ON" : "Autopilot is paused"}</strong>
              <div className="muted" style={{ fontSize: "0.9rem" }}>
                Routine, clean bills are approved automatically; unusual bills come to you.
              </div>
            </div>
            <button
              type="button"
              className={`btn ${setup.autopilotEnabled ? "btn-primary" : "btn-secondary"}`}
              disabled={busy}
              onClick={() => handleSaveSetupPatch({ autopilotEnabled: !setup.autopilotEnabled }, !setup.autopilotEnabled ? "Autopilot turned ON." : "Autopilot paused.")}
            >
              {setup.autopilotEnabled ? "Turn OFF" : "Turn ON"}
            </button>
          </div>

          {acctType === "BUSINESS" ? (
            <label>
              <span>Typical supplier bill size</span>
              <select
                value={setup.billSizeBand || "MEDIUM"}
                onChange={(e) => handleSaveSetupPatch({ billSizeBand: e.target.value }, "Bill size preset updated.")}
                disabled={busy}
              >
                {Object.entries(BILL_SIZE_LABELS).map(([k, v]) => (
                  <option key={k} value={k}>{v.label}</option>
                ))}
              </select>
            </label>
          ) : (
            <label>
              <span>Budgets mode</span>
              <select
                value={setup.budgetMode || "AUTO"}
                onChange={(e) => handleSaveSetupPatch({ budgetMode: e.target.value }, "Budget mode updated.")}
                disabled={busy}
              >
                <option value="AUTO">Set up automatically from my history</option>
                <option value="MANUAL">I'll set my own</option>
              </select>
            </label>
          )}

          {apSettings && (
            <details>
              <summary style={{ cursor: "pointer", fontWeight: 500 }}>Advanced</summary>
              <div className="card" style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
                <label>
                  <span>Safety limit (₹)</span>
                  <input
                    type="number"
                    min="1"
                    max="5000000"
                    value={apSettings.safetyLimitInr}
                    onChange={(e) => setApSettings((p) => ({ ...p, safetyLimitInr: e.target.value }))}
                  />
                </label>
                <label>
                  <span>New supplier limit (₹)</span>
                  <input
                    type="number"
                    min="1"
                    max="5000000"
                    value={apSettings.firstTimeVendorLimitInr}
                    onChange={(e) => setApSettings((p) => ({ ...p, firstTimeVendorLimitInr: e.target.value }))}
                  />
                </label>
                <div style={{ display: "grid", gap: "0.35rem" }}>
                  {HUMAN_RULES.map((r) => (
                    <label key={r.key} style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                      <input
                        type="checkbox"
                        checked={Boolean(apSettings.rules?.[r.key])}
                        onChange={() => setApSettings((p) => ({
                          ...p,
                          rules: { ...p.rules, [r.key]: !p.rules?.[r.key] },
                        }))}
                      />
                      <span>{r.label}</span>
                    </label>
                  ))}
                </div>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setError("");
                    try {
                      const res = await updateAutopilotSettings(apSettings);
                      setApSettings(normalizeAutopilotViewSettings(res?.settings || apSettings));
                      setInfo("Advanced Autopilot limits saved.");
                    } catch (err) {
                      setError(err.message || "Could not save advanced limits.");
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  Save advanced settings
                </button>
              </div>
            </details>
          )}
        </div>
      ) : activeTab === "reach" && setup ? (
        <div style={{ display: "grid", gap: "1rem", maxWidth: 640 }}>
          <div>
            <div style={{ fontWeight: 500, marginBottom: "0.4rem" }}>Notification channels</div>
            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
              <button
                type="button"
                className={`btn ${(setup.channels || []).includes("IN_APP") ? "btn-primary" : "btn-secondary"}`}
                onClick={() => {
                  const cur = setup.channels || ["IN_APP"];
                  const next = cur.includes("IN_APP") ? cur.filter((c) => c !== "IN_APP") : [...cur, "IN_APP"];
                  handleSaveSetupPatch({ channels: next.length ? next : ["IN_APP"] });
                }}
              >
                In-app
              </button>
              {enableTelegram && (
                <button
                  type="button"
                  className={`btn ${(setup.channels || []).includes("TELEGRAM") ? "btn-primary" : "btn-secondary"}`}
                  onClick={() => {
                    const cur = setup.channels || ["IN_APP"];
                    const next = cur.includes("TELEGRAM") ? cur.filter((c) => c !== "TELEGRAM") : [...cur, "TELEGRAM"];
                    handleSaveSetupPatch({ channels: next.length ? next : ["IN_APP"] });
                  }}
                >
                  Telegram
                </button>
              )}
              {emailConfig?.configured && (
                <button
                  type="button"
                  className={`btn ${(setup.channels || []).includes("EMAIL") ? "btn-primary" : "btn-secondary"}`}
                  onClick={() => {
                    const cur = setup.channels || ["IN_APP"];
                    const next = cur.includes("EMAIL") ? cur.filter((c) => c !== "EMAIL") : [...cur, "EMAIL"];
                    handleSaveSetupPatch({ channels: next.length ? next : ["IN_APP"] });
                  }}
                >
                  Email
                </button>
              )}
            </div>
          </div>
          <label>
            <span>Language</span>
            <select
              value={setup.language || "en"}
              onChange={(e) => handleSaveSetupPatch({ language: e.target.value }, "Language updated.")}
            >
              <option value="en">English</option>
              <option value="hinglish">Hinglish</option>
            </select>
          </label>
          <div className="muted" style={{ fontSize: "0.9rem" }}>
            Quiet hours: {setup.quietHours?.start || "21:00"} to {setup.quietHours?.end || "08:00"} ({setup.quietHours?.timezone || "Asia/Kolkata"})
          </div>
          <label>
            <span>Show all features in navigation</span>
            <input
              type="checkbox"
              checked={Boolean(setup.showAllFeatures)}
              onChange={(e) => handleSaveSetupPatch({ showAllFeatures: e.target.checked }, "Navigation preference updated.")}
              style={{ marginLeft: "0.5rem" }}
            />
          </label>

          <div className="insight-card" style={{ marginTop: "0.5rem" }}>
            <div className="section-header" style={{ marginBottom: "0.5rem", alignItems: "center" }}>
              <div>
                <strong>Telegram Bot</strong>
                <div className="muted" style={{ fontSize: "0.85rem" }}>
                  Snap bills and check summaries via <code>@{telegramStatus?.botUsername || "Receipt_AgentBot"}</code>
                </div>
              </div>
              <StatusBadge
                status={telegramStatus?.connected ? "CONFIRMED" : "PENDING"}
                label={telegramStatus?.connected ? "Connected" : "Not connected"}
              />
            </div>
            {telegramStatus?.connected ? (
              <div className="button-row" style={{ flexWrap: "wrap" }}>
                <a
                  href={`https://t.me/${telegramStatus.botUsername || "Receipt_AgentBot"}`}
                  target="_blank"
                  rel="noreferrer"
                  className="btn btn-primary btn-sm"
                >
                  Open @{telegramStatus.botUsername || "Receipt_AgentBot"}
                </a>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={telegramBusy}
                  onClick={handleDisconnectTelegram}
                >
                  {telegramBusy ? "Disconnecting..." : "Disconnect"}
                </button>
              </div>
            ) : (
              <div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={telegramBusy}
                  onClick={handleConnectTelegram}
                >
                  {telegramBusy ? "Generating..." : "Connect Telegram Bot"}
                </button>
                {telegramLinkInfo && (
                  <div className="alert alert-info" role="status" style={{ marginTop: "0.65rem" }}>
                    <span>Code: <code>{telegramLinkInfo.code}</code>{" "}</span>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={handleCopyTelegramCode}>
                      {telegramCopied ? "Copied" : "Copy"}
                    </button>{" "}
                    <a href={telegramLinkInfo.deepLink} target="_blank" rel="noreferrer" className="btn btn-primary btn-sm">
                      Open @{telegramLinkInfo.botUsername || "Receipt_AgentBot"}
                    </a>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      ) : activeTab === "categories" ? (
        <div>
          <form onSubmit={handleAddCategory} className="button-row" style={{ marginBottom: "1rem", flexWrap: "wrap" }}>
            <label htmlFor="new-category-input" className="sr-only">
              New custom category name
            </label>
            <input
              id="new-category-input"
              type="text"
              className="table-input"
              style={{ maxWidth: "280px" }}
              placeholder="New custom category..."
              value={newCategoryName}
              onChange={(e) => setNewCategoryName(e.target.value)}
              maxLength={60}
            />
            <button type="submit" className="btn btn-primary" disabled={busy || !newCategoryName.trim()}>
              Add Category
            </button>
          </form>

          <div className="table-wrap">
            <table className="receipts-table">
              <thead>
                <tr>
                  <th>Category</th>
                  <th>Type</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {categories.map((cat) => {
                  const name = cat.categoryName;
                  const needsReassign = pendingDeleteName === name;
                  const otherCats = categories.filter((c) => c.categoryName !== name);
                  const chosenReassign =
                    reassignTarget[name] || (otherCats[0]?.categoryName ?? "Other");

                  return (
                    <tr key={name}>
                      <td><strong>{name}</strong></td>
                      <td>
                        <span className={`badge ${cat.isDefault ? "badge-uploaded" : "badge-validated"}`}>
                          {cat.isDefault ? "Default" : "Custom"}
                        </span>
                      </td>
                      <td>
                        {cat.isDefault ? (
                          <span className="muted">Protected default</span>
                        ) : needsReassign ? (
                          <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
                            <label htmlFor={`reassign-${name}`} className="muted" style={{ margin: 0 }}>
                              Reassign to:
                            </label>
                            <select
                              id={`reassign-${name}`}
                              className="select-input"
                              value={chosenReassign}
                              onChange={(e) =>
                                setReassignTarget((prev) => ({ ...prev, [name]: e.target.value }))
                              }
                            >
                              {otherCats.map((opt) => (
                                <option key={opt.categoryName} value={opt.categoryName}>
                                  {opt.categoryName}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={busy}
                              onClick={() => handleDeleteCategory(name, chosenReassign)}
                            >
                              Reassign &amp; Delete
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            disabled={busy}
                            onClick={() => handleDeleteCategory(name)}
                          >
                            Delete
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      ) : activeTab === "rules" ? (
        rules.length === 0 ? (
          <p className="muted">
            No learned rules yet. Change an expense&apos;s category to teach Receipt Agent a rule.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="receipts-table">
              <thead>
                <tr>
                  <th>Vendor Key</th>
                  <th>Category</th>
                  <th>Uses</th>
                  <th>Last Used</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {rules.map((rule) => (
                  <tr key={rule.vendorKey}>
                    <td><code>{rule.vendorKey}</code></td>
                    <td><strong>{rule.category}</strong></td>
                    <td>{rule.count ?? 1}</td>
                    <td>{rule.lastUsedAt ? new Date(rule.lastUsedAt).toLocaleString() : "—"}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={busy}
                        onClick={() => handleDeleteRule(rule.vendorKey)}
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      ) : null}

      {!loading && activeTab === "notifications" && (
        <div className="insight-card">
          <h3 style={{ marginTop: 0 }}>Monthly Summary &amp; Daily Alert Digest</h3>
          <p className="muted">
            In-app insights and monthly reports are always saved in Receipt Agent. When Amazon SES
            is enabled, emails go strictly to your Cognito-verified address (
            <strong>{prefs?.email || "not set"}</strong>).
          </p>

          <div className="alert alert-info" role="status" style={{ marginBottom: "1rem" }}>
            <div>
              <strong>SES Status:</strong>{" "}
              {emailConfig?.configured
                ? `Configured (${emailConfig.sesRegion || "us-east-1"})`
                : "Not configured (SenderEmail is empty — emails disabled, in-app active)"}
            </div>
            {prefs?.lastEmailStatus && (
              <div style={{ marginTop: "0.25rem", fontSize: "0.85rem" }}>
                <strong>Last delivery status:</strong> {prefs.lastEmailStatus}
                {prefs.lastEmailAt ? ` at ${new Date(prefs.lastEmailAt).toLocaleString()}` : ""}
              </div>
            )}
            <div style={{ marginTop: "0.25rem", fontSize: "0.82rem" }}>
              Sandbox hint: in AWS SES Sandbox accounts, both sender and recipient emails must be
              verified in the Amazon SES console before emails can be delivered.
            </div>
          </div>

          <div style={{ display: "grid", gap: "0.75rem", marginBottom: "1rem" }}>
            <label className="checkbox-inline" htmlFor="prefs-monthly-optin">
              <input
                id="prefs-monthly-optin"
                type="checkbox"
                checked={prefs ? Boolean(prefs.monthlySummaryOptIn ?? true) : true}
                disabled={busy}
                onChange={async (e) => {
                  const nextVal = e.target.checked;
                  setBusy(true);
                  setError("");
                  setInfo("");
                  try {
                    const res = await updateMyPrefs({ monthlySummaryOptIn: nextVal });
                    setPrefs(res.prefs);
                    if (res.emailConfig) setEmailConfig(res.emailConfig);
                    setInfo(`Monthly summary emails ${nextVal ? "enabled" : "disabled"}.`);
                  } catch (err) {
                    setError(err.message || "Failed to update notification preferences.");
                  } finally {
                    setBusy(false);
                  }
                }}
              />
              <span>Monthly summary email (1st of each month, 09:00 IST)</span>
            </label>

            <div className="subcard" style={{ marginTop: "0.5rem" }}>
              <h4 style={{ margin: "0 0 0.5rem" }}>Adaptive Guidance (Weekly Digest)</h4>
              <div style={{ display: "grid", gap: "0.65rem" }}>
                <label className="checkbox-inline" htmlFor="prefs-guidance-enabled">
                  <input
                    id="prefs-guidance-enabled"
                    type="checkbox"
                    checked={prefs ? Boolean(prefs.guidanceEnabled ?? true) : true}
                    disabled={busy}
                    onChange={async (e) => {
                      const nextVal = e.target.checked;
                      setBusy(true);
                      try {
                        const res = await updateMyPrefs({ guidanceEnabled: nextVal });
                        setPrefs(res.prefs);
                        setInfo(`Adaptive guidance ${nextVal ? "enabled" : "disabled"}.`);
                      } catch (err) {
                        setError(err.message || "Failed to update guidance setting.");
                      } finally {
                        setBusy(false);
                      }
                    }}
                  />
                  <span>Enable weekly Adaptive Guidance (no budgets required)</span>
                </label>

                <div className="button-row" style={{ flexWrap: "wrap", gap: "0.75rem" }}>
                  <label className="field" style={{ minWidth: "130px" }}>
                    <span>Delivery Day</span>
                    <select
                      className="select-input"
                      value={prefs?.guidanceDay || "sun"}
                      disabled={busy}
                      onChange={async (e) => {
                        setBusy(true);
                        try {
                          const res = await updateMyPrefs({ guidanceDay: e.target.value });
                          setPrefs(res.prefs);
                          setInfo("Updated guidance delivery day.");
                        } catch (err) {
                          setError(err.message || "Failed to update delivery day.");
                        } finally {
                          setBusy(false);
                        }
                      }}
                    >
                      <option value="sun">Sunday</option>
                      <option value="mon">Monday</option>
                      <option value="tue">Tuesday</option>
                      <option value="wed">Wednesday</option>
                      <option value="thu">Thursday</option>
                      <option value="fri">Friday</option>
                      <option value="sat">Saturday</option>
                    </select>
                  </label>

                  <label className="field" style={{ minWidth: "170px" }}>
                    <span>Channel</span>
                    <select
                      className="select-input"
                      value={prefs?.guidanceChannel || "auto"}
                      disabled={busy}
                      onChange={async (e) => {
                        setBusy(true);
                        try {
                          const res = await updateMyPrefs({ guidanceChannel: e.target.value });
                          setPrefs(res.prefs);
                          setInfo("Updated guidance channel.");
                        } catch (err) {
                          setError(err.message || "Failed to update channel.");
                        } finally {
                          setBusy(false);
                        }
                      }}
                    >
                      <option value="auto">Auto (Telegram &rarr; Email &rarr; App)</option>
                      <option value="telegram">Telegram only</option>
                      <option value="email">Email only</option>
                      <option value="in_app">In-app only</option>
                    </select>
                  </label>

                  <label className="field" style={{ minWidth: "130px" }}>
                    <span>Language</span>
                    <select
                      className="select-input"
                      value={prefs?.guidanceLanguage || "en"}
                      disabled={busy}
                      onChange={async (e) => {
                        setBusy(true);
                        try {
                          const res = await updateMyPrefs({ guidanceLanguage: e.target.value });
                          setPrefs(res.prefs);
                          setInfo("Updated guidance language.");
                        } catch (err) {
                          setError(err.message || "Failed to update language.");
                        } finally {
                          setBusy(false);
                        }
                      }}
                    >
                      <option value="en">English</option>
                      <option value="hinglish">Hinglish</option>
                    </select>
                  </label>
                </div>
              </div>
            </div>

            <label className="checkbox-inline" htmlFor="prefs-digest-optin">
              <input
                id="prefs-digest-optin"
                type="checkbox"
                checked={prefs ? Boolean(prefs.alertDigestOptIn ?? prefs.reminderOptIn ?? true) : true}
                disabled={busy}
                onChange={async (e) => {
                  const nextVal = e.target.checked;
                  setBusy(true);
                  setError("");
                  setInfo("");
                  try {
                    const res = await updateMyPrefs({ alertDigestOptIn: nextVal });
                    setPrefs(res.prefs);
                    if (res.emailConfig) setEmailConfig(res.emailConfig);
                    setInfo(`Daily alert digest ${nextVal ? "enabled" : "disabled"}.`);
                  } catch (err) {
                    setError(err.message || "Failed to update notification preferences.");
                  } finally {
                    setBusy(false);
                  }
                }}
              />
              <span>Daily alert digest (at most once per day at 09:00 IST, skipped when empty)</span>
            </label>
          </div>

          <fieldset style={{ border: "1px solid #e5e7eb", borderRadius: "8px", padding: "0.75rem 1rem", marginBottom: "1rem" }}>
            <legend style={{ fontWeight: 600, fontSize: "0.9rem" }}>Alert types included in daily digest</legend>
            <div style={{ display: "grid", gap: "0.5rem" }}>
              {ALERT_TYPE_LABELS.map((item) => {
                const checked = prefs?.alertTypes ? Boolean(prefs.alertTypes[item.key] ?? true) : true;
                return (
                  <label key={item.key} className="checkbox-inline" htmlFor={`alert-type-${item.key}`}>
                    <input
                      id={`alert-type-${item.key}`}
                      type="checkbox"
                      checked={checked}
                      disabled={busy}
                      onChange={async (e) => {
                        const nextChecked = e.target.checked;
                        setBusy(true);
                        setError("");
                        setInfo("");
                        try {
                          const res = await updateMyPrefs({
                            alertTypes: { [item.key]: nextChecked },
                          });
                          setPrefs(res.prefs);
                          setInfo(`Updated '${item.label}' digest setting.`);
                        } catch (err) {
                          setError(err.message || "Failed to update alert type preference.");
                        } finally {
                          setBusy(false);
                        }
                      }}
                    />
                    <span>{item.label}</span>
                  </label>
                );
              })}
            </div>
          </fieldset>

          <button
            type="button"
            className="btn btn-secondary"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setError("");
              setInfo("");
              try {
                const res = await sendTestEmail();
                if (res.prefs) setPrefs(res.prefs);
                if (res.emailConfig) setEmailConfig(res.emailConfig);
                if (res.emailStatus === "SENT") {
                  setInfo("Test email sent to your verified Cognito email address.");
                } else if (res.emailStatus === "SES_REJECTED") {
                  setError("SES rejected the test email (verify sender/recipient in SES sandbox).");
                } else {
                  setInfo(`Test email status: ${res.emailStatus}`);
                }
              } catch (err) {
                setError(err.message || "Failed to send test email.");
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? "Sending..." : "Send test email"}
          </button>
        </div>
      )}

      {!loading && activeTab === "privacy" && (
        <div style={{ display: "grid", gap: "1.25rem", marginTop: "0.75rem" }}>
          <div className="card" style={{ background: "#f9fafb", marginBottom: 0 }}>
            <h3 style={{ marginTop: 0 }}>Download my data</h3>
            <p className="muted">
              Generates a ZIP archive containing JSON exports of your expenses, receipts, GST breakup,
              warranties, budgets, subscriptions, price memory, chat history, monthly summaries, and
              preferences, plus all original uploaded receipt files.
            </p>
            <button
              type="button"
              className="btn btn-primary"
              disabled={exportStarting || (exportJob && (exportJob.status === "QUEUED" || exportJob.status === "RUNNING"))}
              onClick={handleStartDataExport}
            >
              {exportStarting
                ? "Starting..."
                : exportJob && (exportJob.status === "QUEUED" || exportJob.status === "RUNNING")
                  ? `Preparing (${exportJob.progress ?? 0}%)...`
                  : "Download my data"}
            </button>

            {exportJob && (
              <div style={{ marginTop: "0.9rem" }} aria-live="polite">
                <div className="muted" style={{ fontSize: "0.85rem", marginBottom: "0.35rem" }}>
                  Status: <strong>{exportJob.status}</strong> — {exportJob.step || "Working"} ({exportJob.progress ?? 0}%)
                </div>
                <progress max="100" value={exportJob.progress ?? 0} style={{ width: "100%" }} />
                {exportJob.status === "DONE" && exportJob.downloadUrl && (
                  <div style={{ marginTop: "0.75rem" }}>
                    <a
                      href={exportJob.downloadUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-primary btn-sm"
                    >
                      Download ZIP Archive
                    </a>
                    <p className="muted" style={{ fontSize: "0.8rem", marginTop: "0.35rem" }}>
                      Download link expires in 15 minutes; the archive expires from S3 after 2 days.
                    </p>
                  </div>
                )}
                {exportJob.status === "FAILED" && (
                  <div className="alert alert-error" style={{ marginTop: "0.75rem" }} role="alert">
                    Data export failed ({exportJob.errorCode || "EXPORT_FAILED"}). Please try again.
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="danger-zone">
            <h3 style={{ marginTop: 0, color: "var(--danger)" }}>Danger Zone — Delete my data</h3>
            <p style={{ color: "var(--danger)" }}>
              <strong>This action is permanent and cannot be undone.</strong> Once started, all write
              actions and new uploads are blocked while your data is wiped and verified across two passes.
            </p>
            <ul style={{ color: "var(--danger)", fontSize: "0.9rem", paddingLeft: "1.25rem" }}>
              <li>All uploaded receipt files, enhanced warranty proofs, processed JSONs, and exports in S3</li>
              <li>All expenses, GST records, receipts, line items, and drafts</li>
              <li>All categories, learned rules, budgets, subscriptions, warranties, price items, and chat sessions</li>
              <li>All monthly summaries, insights, and notification preferences</li>
              {deleteCognitoAccount && <li>Your Cognito login account (global sign-out and user deletion)</li>}
            </ul>

            <form onSubmit={handleStartDataDelete} style={{ display: "grid", gap: "0.75rem", marginTop: "0.75rem" }}>
              <label className="checkbox-inline" htmlFor="delete-cognito-checkbox">
                <input
                  id="delete-cognito-checkbox"
                  type="checkbox"
                  checked={deleteCognitoAccount}
                  disabled={deleteStarting || Boolean(deleteJob && deleteJob.status !== "FAILED")}
                  onChange={(e) => setDeleteCognitoAccount(e.target.checked)}
                />
                <span>Also permanently delete my login account</span>
              </label>

              <div className="field" style={{ maxWidth: "360px", marginBottom: 0 }}>
                <label htmlFor="delete-confirm-input">
                  Type <code>DELETE MY DATA</code> to confirm
                </label>
                <input
                  id="delete-confirm-input"
                  type="text"
                  value={deleteConfirmText}
                  onChange={(e) => setDeleteConfirmText(e.target.value)}
                  placeholder="DELETE MY DATA"
                  disabled={deleteStarting || Boolean(deleteJob && deleteJob.status !== "FAILED")}
                  autoComplete="off"
                />
              </div>

              <div>
                <button
                  type="submit"
                  className="btn"
                  style={{ background: "#b91c1c", color: "#fff", border: "1px solid #991b1b" }}
                  disabled={
                    deleteConfirmText.trim() !== "DELETE MY DATA" ||
                    deleteStarting ||
                    Boolean(deleteJob && (deleteJob.status === "QUEUED" || deleteJob.status === "RUNNING" || deleteJob.status === "DONE"))
                  }
                >
                  {deleteStarting ? "Starting deletion..." : "Delete my data permanently"}
                </button>
              </div>
            </form>

            {deleteJob && (
              <div style={{ marginTop: "0.9rem" }} aria-live="polite">
                <div style={{ fontSize: "0.85rem", marginBottom: "0.35rem", color: "#7f1d1d" }}>
                  Deletion Status: <strong>{deleteJob.status}</strong> — {deleteJob.step || "Working"} ({deleteJob.progress ?? 0}%)
                </div>
                <progress max="100" value={deleteJob.progress ?? 0} style={{ width: "100%" }} />
                {deleteJob.status === "DONE" && (
                  <div className="alert alert-success" style={{ marginTop: "0.75rem" }} role="status">
                    All data removed ({deleteJob.summary?.totalTableItemsDeleted ?? 0} database items,{" "}
                    {deleteJob.summary?.totalS3ObjectsDeleted ?? 0} S3 object versions). Signing you out...
                  </div>
                )}
                {deleteJob.status === "FAILED" && (
                  <div className="alert alert-error" style={{ marginTop: "0.75rem" }} role="alert">
                    Deletion failed ({deleteJob.errorCode || "DELETE_FAILED"}). You can retry safely; completed tables are checkpointed.
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

    </section>
  );
}
