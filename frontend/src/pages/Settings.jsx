import { useCallback, useEffect, useState } from "react";
import {
  createCategory,
  deleteCategory,
  deleteRule,
  getCategories,
  getMyPrefs,
  listRules,
  sendTestEmail,
  updateMyPrefs,
} from "../api/client";

const ALERT_TYPE_LABELS = [
  { key: "WARRANTY_EXPIRING", label: "Warranty expiring within 7 days" },
  { key: "REFUND_OVERDUE", label: "Refund overdue" },
  { key: "BUDGET_EXCEEDED", label: "Budget exceeded (100%+)" },
  { key: "POSSIBLE_DUPLICATE_PAYMENT", label: "Possible duplicate payment" },
  { key: "PRICE_INCREASE", label: "Unit price increase above threshold" },
];

export default function Settings() {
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

      <div className="tab-row" role="tablist" aria-label="Settings sections" style={{ maxWidth: "520px" }}>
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
    </section>
  );
}
