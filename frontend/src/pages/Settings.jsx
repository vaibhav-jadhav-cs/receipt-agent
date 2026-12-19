import { useCallback, useEffect, useState } from "react";
import {
  createCategory,
  deleteCategory,
  deleteRule,
  getCategories,
  getMyPrefs,
  listRules,
  updateMyPrefs,
} from "../api/client";

export default function Settings() {
  const [activeTab, setActiveTab] = useState("categories");
  const [categories, setCategories] = useState([]);
  const [rules, setRules] = useState([]);
  const [prefs, setPrefs] = useState(null);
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
          <h3 style={{ marginTop: 0 }}>Daily Reminder Emails (09:00 IST)</h3>
          <p className="muted">
            When Amazon SES is enabled on this deployment, daily reminders for expiring warranties
            and overdue refunds can also be emailed to your Cognito address ({prefs?.email || "not set"}).
            In-app insights are always created regardless of email settings.
          </p>
          <label className="checkbox-inline" htmlFor="prefs-reminder-optin">
            <input
              id="prefs-reminder-optin"
              type="checkbox"
              checked={prefs ? Boolean(prefs.reminderOptIn) : true}
              disabled={busy}
              onChange={async (e) => {
                const nextVal = e.target.checked;
                setBusy(true);
                setError("");
                setInfo("");
                try {
                  const res = await updateMyPrefs({ reminderOptIn: nextVal });
                  setPrefs(res.prefs);
                  setInfo(`Daily email reminders ${nextVal ? "enabled" : "disabled"}.`);
                } catch (err) {
                  setError(err.message || "Failed to update notification preferences.");
                } finally {
                  setBusy(false);
                }
              }}
            />
            <span>Receive daily reminder emails when SES is enabled</span>
          </label>
        </div>
      )}
    </section>
  );
}
