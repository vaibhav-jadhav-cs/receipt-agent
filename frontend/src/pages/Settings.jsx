import { useCallback, useEffect, useState } from "react";
import {
  createCategory,
  deleteCategory,
  deleteRule,
  getCategories,
  getExportJobStatus,
  getMyPrefs,
  listRules,
  sendTestEmail,
  startDataDeleteJob,
  startDataExportJob,
  updateMyPrefs,
} from "../api/client";

const ALERT_TYPE_LABELS = [
  { key: "WARRANTY_EXPIRING", label: "Warranty expiring within 7 days" },
  { key: "REFUND_OVERDUE", label: "Refund overdue" },
  { key: "BUDGET_EXCEEDED", label: "Budget exceeded (100%+)" },
  { key: "POSSIBLE_DUPLICATE_PAYMENT", label: "Possible duplicate payment" },
  { key: "PRICE_INCREASE", label: "Unit price increase above threshold" },
];

export default function Settings({ onAccountDeleted }) {
  const [activeTab, setActiveTab] = useState("categories");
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

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [catRes, ruleRes, prefsRes] = await Promise.all([
        getCategories(),
        listRules(),
        getMyPrefs().catch(() => null),
      ]);
      setCategories(catRes.categories || []);
      setRules(ruleRes.rules || []);
      if (prefsRes?.prefs) setPrefs(prefsRes.prefs);
      if (prefsRes?.emailConfig) setEmailConfig(prefsRes.emailConfig);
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

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Settings</h2>
          <p className="muted">Manage expense categories and learned vendor categorisation rules.</p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={loadAll} disabled={loading}>
          Refresh
        </button>
      </div>

      <div className="tab-row" role="tablist" aria-label="Settings sections" style={{ maxWidth: "660px", flexWrap: "wrap" }}>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "categories"}
          className={`tab-btn ${activeTab === "categories" ? "tab-btn-active" : ""}`}
          onClick={() => setActiveTab("categories")}
        >
          Categories ({categories.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "rules"}
          className={`tab-btn ${activeTab === "rules" ? "tab-btn-active" : ""}`}
          onClick={() => setActiveTab("rules")}
        >
          Learned Rules ({rules.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "notifications"}
          className={`tab-btn ${activeTab === "notifications" ? "tab-btn-active" : ""}`}
          onClick={() => setActiveTab("notifications")}
        >
          Reminders
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "privacy"}
          className={`tab-btn ${activeTab === "privacy" ? "tab-btn-active" : ""}`}
          onClick={() => setActiveTab("privacy")}
        >
          Privacy &amp; data
        </button>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {info && <div className="alert alert-success" role="status">{info}</div>}

      {loading ? (
        <p className="muted">Loading...</p>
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
      ) : rules.length === 0 ? (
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
      )}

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

          <div
            className="card"
            style={{
              borderColor: "#dc2626",
              background: "#fef2f2",
              marginBottom: 0,
            }}
          >
            <h3 style={{ marginTop: 0, color: "#991b1b" }}>Danger Zone — Delete my data</h3>
            <p style={{ color: "#7f1d1d" }}>
              <strong>This action is permanent and cannot be undone.</strong> Once started, all write
              actions and new uploads are blocked while your data is wiped and verified across two passes.
            </p>
            <ul style={{ color: "#7f1d1d", fontSize: "0.9rem", paddingLeft: "1.25rem" }}>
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
