import { useCallback, useEffect, useMemo, useState } from "react";
import {
  getAutopilotActivity,
  getAutopilotSettings,
  optInAutopilot,
  reEvaluateAutopilot,
  updateAutopilotSettings,
  undoAutopilotAction,
} from "../api/client";
import Card from "../components/Card";
import EmptyState from "../components/EmptyState";
import PageHeader from "../components/PageHeader";
import SegmentedTabs from "../components/SegmentedTabs";
import StatusBadge from "../components/StatusBadge";
import {
  buildAutopilotPlainSummary,
  buildTestBillPreview,
  buildWeeklyResultsLine,
  formatInrIndian,
  HUMAN_RULES,
  normalizeAutopilotViewSettings,
} from "../utils/autopilotUi";

export default function Autopilot({ onOpenReviewQueue }) {
  const [settings, setSettings] = useState(null);
  const [metrics, setMetrics] = useState(null);
  const [activity, setActivity] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reEvalPreview, setReEvalPreview] = useState(null);
  const [apTab, setApTab] = useState("overview");

  // "Test a bill" preview inputs inside Advanced settings
  const [testVendor, setTestVendor] = useState("Patel Distributors");
  const [testAmount, setTestAmount] = useState("80000");
  const [testUsual, setTestUsual] = useState("70000");
  const [testConfirmedCount, setTestConfirmedCount] = useState("5");

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [sRes, aRes] = await Promise.all([getAutopilotSettings(), getAutopilotActivity()]);
      setSettings(normalizeAutopilotViewSettings(sRes?.settings));
      setMetrics(aRes?.metrics || sRes?.metrics || null);
      setActivity((aRes?.items || []).slice(0, 10));
    } catch (err) {
      setError(err.message || "Failed to load Autopilot.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  async function saveSettings(patch, message = "Settings saved.") {
    if (!settings) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const nextPayload = { ...settings, ...patch };
      const res = await updateAutopilotSettings(nextPayload);
      setSettings(normalizeAutopilotViewSettings(res?.settings || nextPayload));
      setNotice(message);
    } catch (err) {
      setError(err.message || "Failed to save settings.");
    } finally {
      setSaving(false);
    }
  }

  async function handleAccountTypeSelect(accountType) {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const res = await optInAutopilot(true, accountType);
      setSettings(normalizeAutopilotViewSettings(res?.settings));
      setNotice(
        accountType === "BUSINESS"
          ? "Set up for Shop / Business (₹1,00,000 limit)."
          : "Set up for Personal use (₹10,000 limit)."
      );
    } catch (err) {
      setError(err.message || "Could not save account type.");
    } finally {
      setSaving(false);
    }
  }

  async function handleToggleMainSwitch() {
    if (!settings) return;
    const nextEnabled = !settings.autopilotEnabled;
    await saveSettings(
      { autopilotEnabled: nextEnabled, level: nextEnabled ? "SAFE" : "OFF" },
      nextEnabled ? "Autopilot is ON." : "Autopilot is paused."
    );
  }

  async function handleToggleAdvanced() {
    if (!settings) return;
    const nextOpen = !settings.advancedOpen;
    setSettings((p) => ({ ...p, advancedOpen: nextOpen }));
    try {
      await updateAutopilotSettings({ ...settings, advancedOpen: nextOpen });
    } catch {
      // keep UI responsive even if background preference save fails
    }
  }

  async function handleResetRecommended() {
    await saveSettings({ reset: true }, "Reset to recommended defaults.");
  }

  async function handleUndo(auditId) {
    setSaving(true);
    setError("");
    try {
      await undoAutopilotAction(auditId);
      setNotice("Undone! Previous state restored.");
      await loadData();
    } catch (err) {
      setError(err.message || "Could not undo action.");
    } finally {
      setSaving(false);
    }
  }

  async function handleCheckWaitingBills(dryRun = true) {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const res = await reEvaluateAutopilot(dryRun);
      if (dryRun) {
        setReEvalPreview(res);
      } else {
        setReEvalPreview(null);
        setNotice(`Approved ${res?.applied ?? 0} waiting bill(s).`);
        await loadData();
      }
    } catch (err) {
      setError(err.message || "Could not check waiting bills.");
    } finally {
      setSaving(false);
    }
  }

  const plainSummary = useMemo(() => buildAutopilotPlainSummary(settings), [settings]);
  const weeklyLine = useMemo(() => buildWeeklyResultsLine(metrics), [metrics]);
  const previewLine = useMemo(
    () =>
      buildTestBillPreview(settings, {
        vendor: testVendor,
        amount: testAmount,
        usual: testUsual,
        confirmedCount: testConfirmedCount,
      }),
    [settings, testVendor, testAmount, testUsual, testConfirmedCount]
  );

  return (
    <div className="page-stack">
      <PageHeader
        icon="insights"
        title="Autopilot"
        subtitle="Routine bills are handled automatically. Every action is reversible for 30 days."
      />

      <SegmentedTabs
        tabs={[
          { id: "overview", label: "Overview" },
          { id: "activity", label: "Activity", count: activity.length },
        ]}
        activeId={apTab}
        onChange={setApTab}
        ariaLabel="Autopilot sections"
      />

      {error && <div className="alert-banner alert-danger" role="alert">{error}</div>}
      {notice && <div className="alert-banner alert-info" role="status">{notice}</div>}

      {loading && !settings ? (
        <Card title="Loading Autopilot...">
          <p className="muted-text">Loading...</p>
        </Card>
      ) : (
        <>
          {/* 1. Big ON / OFF switch + 2. One short plain-language sentence */}
          <Card>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "16px", flexWrap: "wrap" }}>
              <div style={{ flex: "1 1 280px" }}>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <h2 style={{ margin: 0, fontSize: "1.25rem" }}>
                    {settings.autopilotEnabled ? "Autopilot is ON" : "Autopilot is Paused"}
                  </h2>
                  <StatusBadge
                    tone={settings.autopilotEnabled ? "success" : "neutral"}
                    label={settings.autopilotEnabled ? "ACTIVE" : "PAUSED"}
                  />
                </div>
                <p style={{ margin: "8px 0 0" }}>{plainSummary}</p>
                {settings.fallbackReason && (
                  <p className="muted-text" style={{ margin: "4px 0 0" }}>{settings.fallbackReason}</p>
                )}
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={settings.autopilotEnabled}
                aria-label={settings.autopilotEnabled ? "Turn off Autopilot" : "Turn on Autopilot"}
                className={settings.autopilotEnabled ? "btn-primary" : "btn-secondary"}
                style={{ minWidth: "150px", minHeight: "44px", fontWeight: 600 }}
                disabled={saving}
                onClick={handleToggleMainSwitch}
              >
                {settings.autopilotEnabled ? "Pause Autopilot" : "Turn Autopilot ON"}
              </button>
            </div>
          </Card>

          {/* 3. One-time Personal vs Shop / Business question */}
          {!settings.accountTypeSet && (
            <Card title="Who is this for?">
              <p className="muted-text" style={{ marginTop: 0 }}>
                Pick once so we set sensible limits automatically. You can change this anytime.
              </p>
              <div style={{ display: "flex", gap: "12px", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ minHeight: "48px", padding: "0 20px" }}
                  disabled={saving}
                  onClick={() => handleAccountTypeSelect("PERSONAL")}
                >
                  Personal
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  style={{ minHeight: "48px", padding: "0 20px" }}
                  disabled={saving}
                  onClick={() => handleAccountTypeSelect("BUSINESS")}
                >
                  Shop / Business
                </button>
              </div>
            </Card>
          )}

          {/* 4. Results card */}
          <Card title="This week">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "16px", flexWrap: "wrap" }}>
              <div>
                <div style={{ fontSize: "1.1rem", fontWeight: 600 }}>{weeklyLine}</div>
                <p className="muted-text" style={{ margin: "4px 0 0", fontVariantNumeric: "tabular-nums" }}>
                  Time saved: <strong>{metrics?.timeSavedMinutes ?? 0} min</strong> ({metrics?.autopilotRatePct ?? 0}% automatic)
                </p>
              </div>
              <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={saving}
                  onClick={() => handleCheckWaitingBills(true)}
                >
                  Check my waiting bills
                </button>
                {typeof onOpenReviewQueue === "function" && (
                  <button type="button" className="btn btn-secondary" onClick={onOpenReviewQueue}>
                    Needs your attention ({metrics?.flaggedForYou ?? 0})
                  </button>
                )}
              </div>
            </div>
            {reEvalPreview && (
              <div style={{ marginTop: "12px", borderTop: "1px solid var(--border)", paddingTop: "10px" }}>
                <p style={{ margin: "0 0 8px" }}>
                  <strong>{reEvalPreview.wouldApprove ?? 0} bills would be approved</strong> (checked {reEvalPreview.checked ?? 0} waiting bills).
                </p>
                {(reEvalPreview.wouldApprove ?? 0) > 0 && (
                  <div style={{ display: "flex", gap: "8px" }}>
                    <button type="button" className="btn-primary" disabled={saving} onClick={() => handleCheckWaitingBills(false)}>
                      Approve {reEvalPreview.wouldApprove} bill(s) now
                    </button>
                    <button type="button" className="btn-ghost" onClick={() => setReEvalPreview(null)}>
                      Cancel
                    </button>
                  </div>
                )}
              </div>
            )}
          </Card>

          {/* 5. Recent activity (last 10) */}
          <Card title="Recent activity">
            {activity.length === 0 ? (
              <EmptyState
                title="No automatic actions yet"
                description="Upload a few bills and Autopilot starts working. Nothing to set up."
              />
            ) : (
              <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: "10px" }}>
                {activity.map((item) => (
                  <li
                    key={item.auditId}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: "12px",
                      borderBottom: "1px solid var(--border)",
                      paddingBottom: "8px",
                    }}
                  >
                    <div>
                      <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                        <StatusBadge tone={item.undone ? "neutral" : "success"} label={item.undone ? "UNDONE" : item.what} />
                        <small className="muted-text">{item.time}</small>
                      </div>
                      <div style={{ marginTop: "4px" }}>{item.why}</div>
                    </div>
                    {!item.undone && (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={saving}
                        onClick={() => handleUndo(item.auditId)}
                      >
                        Undo
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {/* 6. Link to My setup for limits & rules */}
          <Card>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "12px", flexWrap: "wrap" }}>
              <span className="muted-text">Want to adjust your bill size preset, limits, or rules?</span>
              <a href="/?page=settings" className="btn-secondary" style={{ textDecoration: "none" }}>
                Open My setup
              </a>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
