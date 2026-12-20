import { useCallback, useEffect, useRef, useState } from "react";
import {
  checkChatHealth,
  confirmDraft,
  deleteChatSession,
  discardDraft,
  getCategories,
  getChatSession,
  listDrafts,
  sendChatMessage,
  updateDraft,
} from "../api/client";
import AccessibleChart from "../components/AccessibleChart";
import Logo from "../components/Logo";
import { SkeletonCard } from "../components/Skeleton";
import {
  CHAT_SUGGESTIONS,
  CURRENCY_OPTIONS,
  PAYMENT_METHOD_OPTIONS,
  buildDraftPatchPayload,
  formatChatErrorBanner,
  formatDraftExpiryCountdown,
  normalizeDraftEditForm,
  updateDraftCardInMessages,
} from "../utils/chatDrafts";
import { VOICE_LOCALE_OPTIONS, getSpeechRecognitionCtor } from "../utils/voiceEdit";

const SESSION_STORAGE_KEY = "receipt_agent_chat_session_id";
const MAX_CHAT_CHARS = 1000;

function formatFiltersChips(filters = {}) {
  const chips = [];
  if (filters.from || filters.to) {
    chips.push(`Period: ${filters.from || "?"} to ${filters.to || "?"}`);
  }
  if (filters.category) chips.push(`Category: ${filters.category}`);
  if (filters.vendor) chips.push(`Vendor: ${filters.vendor}`);
  if (Array.isArray(filters.includedStatuses) && filters.includedStatuses.length > 0) {
    chips.push(`Statuses: ${filters.includedStatuses.join(", ")}`);
  }
  if (filters.excludedNeedsReviewCount > 0) {
    chips.push(`Excluded NEEDS_REVIEW: ${filters.excludedNeedsReviewCount}`);
  }
  return chips;
}

function artifactToRows(artifact) {
  const labels = artifact?.labels || [];
  const values = artifact?.values || [];
  return labels.map((label, idx) => ({
    label,
    value: values[idx] ?? "0",
  }));
}

function DraftArtifactCard({
  artifact,
  categories,
  onSaveDraft,
  onConfirmDraft,
  onDiscardDraft,
  onOpenReceipt,
}) {
  const draft = artifact?.draft || {};
  const draftId = draft.draftId;
  const f = draft.fields || draft;
  const state = artifact?.draftState || "OPEN";
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState(() => normalizeDraftEditForm(draft));
  const [busy, setBusy] = useState(false);
  const [cardError, setCardError] = useState("");
  const [dupPrompt, setDupPrompt] = useState(
    artifact?.possibleDuplicate ? artifact?.duplicateExpenseIds || [] : null
  );

  useEffect(() => {
    setForm(normalizeDraftEditForm(draft));
  }, [draft]);

  if (state === "DISCARDED") {
    return (
      <div className="card" style={{ marginTop: "0.75rem", background: "#f9fafb" }}>
        <p className="muted" style={{ margin: 0 }}>
          Draft discarded ({f.vendorName || draftId}).
        </p>
      </div>
    );
  }

  if (state === "CONFIRMED") {
    const exp = artifact.confirmedExpense || {};
    return (
      <div
        className="card"
        style={{ marginTop: "0.75rem", borderColor: "#16a34a", background: "#f0fdf4" }}
      >
        <div className="section-header" style={{ marginBottom: "0.25rem" }}>
          <strong>
            Expense Saved: {exp.vendorName || f.vendorName} — {exp.currency || f.currency}{" "}
            {exp.total || f.total}
          </strong>
          <span className="badge status-confirmed">CONFIRMED</span>
        </div>
        <p className="muted" style={{ margin: "0 0 0.5rem 0", fontSize: "0.85rem" }}>
          Date: {exp.invoiceDate || f.invoiceDate} | Category:{" "}
          {exp.category || f.category || "Uncategorised"}
        </p>
        {exp.expenseId && typeof onOpenReceipt === "function" && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => onOpenReceipt(exp.expenseId)}
          >
            Open Expense
          </button>
        )}
      </div>
    );
  }

  async function handleSave(e) {
    e.preventDefault();
    setBusy(true);
    setCardError("");
    try {
      await onSaveDraft(draftId, buildDraftPatchPayload(form));
      setEditing(false);
    } catch (err) {
      setCardError(err.message || "Failed to update draft.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirm(ackDup = false) {
    setBusy(true);
    setCardError("");
    try {
      await onConfirmDraft(draftId, { acknowledgeDuplicate: ackDup });
    } catch (err) {
      if (err.status === 409 && err.code === "DUPLICATE_SUSPECTED") {
        setDupPrompt(err.duplicateExpenseIds || ["existing"]);
      } else {
        setCardError(err.message || "Failed to confirm draft.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleDiscard() {
    setBusy(true);
    setCardError("");
    try {
      await onDiscardDraft(draftId);
    } catch (err) {
      setCardError(err.message || "Failed to discard draft.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="card"
      style={{ marginTop: "0.75rem", borderColor: "#2563eb", background: "#eff6ff" }}
      aria-label={`Expense draft for ${f.vendorName || "expense"}`}
    >
      <div className="section-header" style={{ marginBottom: "0.5rem" }}>
        <div>
          <strong>Expense Draft (Not yet saved)</strong>
          <div className="muted" style={{ fontSize: "0.8rem", margin: 0 }}>
            {formatDraftExpiryCountdown(draft.expiresAt)}
          </div>
        </div>
        <span className="badge status-needs_review">DRAFT</span>
      </div>

      {cardError && (
        <div className="alert alert-error" role="alert">
          {cardError}
        </div>
      )}

      {dupPrompt && dupPrompt.length > 0 && (
        <div className="alert alert-warning" role="alert" style={{ marginBottom: "0.5rem" }}>
          Possible duplicate expense already exists ({dupPrompt.slice(0, 3).join(", ")}). Confirm
          only if you intend to record another entry.
        </div>
      )}

      {editing ? (
        <form onSubmit={handleSave}>
          <div className="form-two-col">
            <div className="field">
              <label htmlFor={`draft-vendor-${draftId}`}>Vendor</label>
              <input
                id={`draft-vendor-${draftId}`}
                value={form.vendorName}
                onChange={(e) => setForm({ ...form, vendorName: e.target.value })}
                required
              />
            </div>
            <div className="field">
              <label htmlFor={`draft-total-${draftId}`}>Total</label>
              <input
                id={`draft-total-${draftId}`}
                value={form.total}
                onChange={(e) => setForm({ ...form, total: e.target.value })}
                required
              />
            </div>
            <div className="field">
              <label htmlFor={`draft-cur-${draftId}`}>Currency</label>
              <select
                id={`draft-cur-${draftId}`}
                className="select-input"
                value={form.currency}
                onChange={(e) => setForm({ ...form, currency: e.target.value })}
              >
                {CURRENCY_OPTIONS.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor={`draft-date-${draftId}`}>Date</label>
              <input
                id={`draft-date-${draftId}`}
                type="date"
                value={form.invoiceDate}
                onChange={(e) => setForm({ ...form, invoiceDate: e.target.value })}
                required
              />
            </div>
            <div className="field">
              <label htmlFor={`draft-cat-${draftId}`}>Category</label>
              <select
                id={`draft-cat-${draftId}`}
                className="select-input"
                value={form.category}
                onChange={(e) => setForm({ ...form, category: e.target.value })}
              >
                <option value="">Uncategorised (auto rule on confirm)</option>
                {categories.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor={`draft-pm-${draftId}`}>Payment Method</label>
              <select
                id={`draft-pm-${draftId}`}
                className="select-input"
                value={form.paymentMethod}
                onChange={(e) => setForm({ ...form, paymentMethod: e.target.value })}
              >
                {PAYMENT_METHOD_OPTIONS.map((pm) => (
                  <option key={pm} value={pm}>
                    {pm}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor={`draft-type-${draftId}`}>Type</label>
              <select
                id={`draft-type-${draftId}`}
                className="select-input"
                value={form.expenseType}
                onChange={(e) => setForm({ ...form, expenseType: e.target.value })}
              >
                <option value="">Unset</option>
                <option value="BUSINESS">BUSINESS</option>
                <option value="PERSONAL">PERSONAL</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor={`draft-tags-${draftId}`}>Tags (comma-separated)</label>
              <input
                id={`draft-tags-${draftId}`}
                value={form.tagsText}
                onChange={(e) => setForm({ ...form, tagsText: e.target.value })}
              />
            </div>
          </div>
          <div className="field">
            <label htmlFor={`draft-notes-${draftId}`}>Notes</label>
            <input
              id={`draft-notes-${draftId}`}
              maxLength={500}
              value={form.notes}
              onChange={(e) => setForm({ ...form, notes: e.target.value })}
            />
          </div>
          <div className="button-row">
            <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
              {busy ? "Saving..." : "Save Changes"}
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={busy}
              onClick={() => {
                setEditing(false);
                setForm(normalizeDraftEditForm(draft));
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <>
          <dl
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
              gap: "0.5rem",
              margin: "0 0 0.75rem 0",
              fontSize: "0.9rem",
            }}
          >
            <div>
              <dt className="muted" style={{ margin: 0, fontSize: "0.75rem" }}>
                Vendor
              </dt>
              <dd style={{ margin: 0, fontWeight: 600 }}>{f.vendorName || "-"}</dd>
            </div>
            <div>
              <dt className="muted" style={{ margin: 0, fontSize: "0.75rem" }}>
                Total
              </dt>
              <dd style={{ margin: 0, fontWeight: 600 }}>
                {f.currency || "INR"} {f.total || "-"}
              </dd>
            </div>
            <div>
              <dt className="muted" style={{ margin: 0, fontSize: "0.75rem" }}>
                Date
              </dt>
              <dd style={{ margin: 0 }}>{f.invoiceDate || "-"}</dd>
            </div>
            <div>
              <dt className="muted" style={{ margin: 0, fontSize: "0.75rem" }}>
                Category
              </dt>
              <dd style={{ margin: 0 }}>{f.category || "Uncategorised"}</dd>
            </div>
            <div>
              <dt className="muted" style={{ margin: 0, fontSize: "0.75rem" }}>
                Payment / Type
              </dt>
              <dd style={{ margin: 0 }}>
                {f.paymentMethod || "UNKNOWN"}
                {f.expenseType ? ` / ${f.expenseType}` : ""}
              </dd>
            </div>
            {Array.isArray(f.tags) && f.tags.length > 0 && (
              <div>
                <dt className="muted" style={{ margin: 0, fontSize: "0.75rem" }}>
                  Tags
                </dt>
                <dd style={{ margin: 0 }}>{f.tags.join(", ")}</dd>
              </div>
            )}
          </dl>

          <div className="button-row">
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={busy}
              onClick={() => handleConfirm(false)}
            >
              {busy ? "Confirming..." : "Confirm & Save"}
            </button>
            {dupPrompt && dupPrompt.length > 0 && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={busy}
                onClick={() => handleConfirm(true)}
              >
                Confirm Anyway (Duplicate)
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={busy}
              onClick={() => setEditing(true)}
            >
              Edit
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={busy}
              onClick={handleDiscard}
            >
              Discard
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function renderInlineMarkdown(line, keyPrefix) {
  const parts = String(line || "").split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={`${keyPrefix}-b-${idx}`}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return <code key={`${keyPrefix}-c-${idx}`}>{part.slice(1, -1)}</code>;
    }
    return part;
  });
}

function renderSafeMarkdown(text) {
  const lines = String(text || "").split("\n");
  const blocks = [];
  let listItems = [];

  const flushList = (key) => {
    if (listItems.length > 0) {
      blocks.push(
        <ul key={key} style={{ margin: "0.35rem 0", paddingLeft: "1.2rem" }}>
          {listItems}
        </ul>
      );
      listItems = [];
    }
  };

  lines.forEach((rawLine, idx) => {
    const trimmed = rawLine.trim();
    if (trimmed.startsWith("- ") || trimmed.startsWith("* ")) {
      listItems.push(
        <li key={`li-${idx}`}>{renderInlineMarkdown(trimmed.slice(2), `li-${idx}`)}</li>
      );
    } else {
      flushList(`ul-${idx}`);
      if (trimmed === "") {
        blocks.push(<div key={`sp-${idx}`} style={{ height: "0.4rem" }} />);
      } else {
        blocks.push(
          <div key={`p-${idx}`}>{renderInlineMarkdown(rawLine, `p-${idx}`)}</div>
        );
      }
    }
  });
  flushList("ul-end");
  return blocks;
}

export default function Chat({ onOpenReceipt }) {
  const [sessionId, setSessionId] = useState(() => localStorage.getItem(SESSION_STORAGE_KEY) || "");
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [loadingSession, setLoadingSession] = useState(false);
  const [errorBanner, setErrorBanner] = useState(null);
  const [lastSubmittedText, setLastSubmittedText] = useState("");
  const [liveStatus, setLiveStatus] = useState("");

  // Health & Open Drafts state
  const [health, setHealth] = useState(null);
  const [checkingHealth, setCheckingHealth] = useState(false);
  const [openDrafts, setOpenDrafts] = useState([]);
  const [showDraftsPanel, setShowDraftsPanel] = useState(false);
  const [categories, setCategories] = useState([]);

  // Voice input state (reusing browser SpeechRecognition helper from voiceEdit.js)
  const recognitionRef = useRef(null);
  const speechSupported = Boolean(getSpeechRecognitionCtor());
  const [voiceLocale, setVoiceLocale] = useState("en-IN");
  const [listening, setListening] = useState(false);
  const [voiceHint, setVoiceHint] = useState("");

  const refreshDraftsAndCategories = useCallback(async () => {
    try {
      const [dRes, cRes] = await Promise.all([listDrafts(), getCategories()]);
      setOpenDrafts(dRes?.drafts || []);
      setCategories((cRes?.categories || []).map((c) => c.categoryName).filter(Boolean));
    } catch {
      // Non-fatal metadata load
    }
  }, []);

  useEffect(() => {
    let active = true;
    async function initMeta() {
      try {
        const [hRes, dRes, cRes] = await Promise.all([
          checkChatHealth({ ping: false }).catch(() => null),
          listDrafts().catch(() => ({ drafts: [] })),
          getCategories().catch(() => ({ categories: [] })),
        ]);
        if (!active) return;
        if (hRes) setHealth(hRes);
        setOpenDrafts(dRes?.drafts || []);
        setCategories((cRes?.categories || []).map((c) => c.categoryName).filter(Boolean));
      } catch {
        // Ignore mount metadata errors
      }
    }
    initMeta();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    const timeoutId = sessionId
      ? setTimeout(() => {
          if (active) setLoadingSession(false);
        }, 5000)
      : null;
    async function loadHistory() {
      if (!sessionId) return;
      setLoadingSession(true);
      try {
        const res = await getChatSession(sessionId);
        if (active && res?.session?.messages) {
          setMessages(res.session.messages);
        }
      } catch (err) {
        if (active && err.status === 404) {
          localStorage.removeItem(SESSION_STORAGE_KEY);
          setSessionId("");
          setMessages([]);
        }
      } finally {
        if (active) setLoadingSession(false);
      }
    }
    loadHistory();
    return () => {
      active = false;
      if (timeoutId) clearTimeout(timeoutId);
    };
  }, [sessionId]);

  useEffect(() => {
    return () => {
      if (recognitionRef.current) {
        try {
          recognitionRef.current.stop();
        } catch {
          // Ignore unmount stop error
        }
      }
    };
  }, []);

  async function handleCheckConnection() {
    setCheckingHealth(true);
    setErrorBanner(null);
    try {
      const res = await checkChatHealth({ ping: true });
      setHealth(res);
      setLiveStatus(
        res?.ping?.ok
          ? `Chat connection healthy (${res.ping.provider}, ${res.ping.latencyMs} ms).`
          : `Chat health degraded: ${res?.ping?.message || res?.configError || "check settings"}`
      );
    } catch (err) {
      setErrorBanner(formatChatErrorBanner(err));
    } finally {
      setCheckingHealth(false);
    }
  }

  function handleToggleVoice() {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) return;
    if (listening && recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // Ignore
      }
      setListening(false);
      return;
    }

    setVoiceHint("");
    const rec = new Ctor();
    rec.lang = voiceLocale;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    rec.continuous = false;
    const prefix = input.trim() ? `${input.trim()} ` : "";

    rec.onresult = (event) => {
      let combined = "";
      for (let i = 0; i < event.results.length; i += 1) {
        combined += event.results[i][0]?.transcript || "";
      }
      setInput(`${prefix}${combined}`.slice(0, MAX_CHAT_CHARS));
    };
    rec.onerror = (event) => {
      setListening(false);
      setVoiceHint(`Voice capture issue: ${event?.error || "unavailable"}. You can type below.`);
    };
    rec.onend = () => {
      setListening(false);
      setLiveStatus("Voice input captured. Review text and press Send.");
    };

    recognitionRef.current = rec;
    setListening(true);
    setLiveStatus("Listening for your voice question or expense...");
    try {
      rec.start();
    } catch {
      setListening(false);
      setVoiceHint("Could not start microphone recognition.");
    }
  }

  async function submitQuestion(text, { isRetry = false } = {}) {
    const trimmed = text.trim();
    if (!trimmed || sending || trimmed.length > MAX_CHAT_CHARS) return;
    setErrorBanner(null);
    setSending(true);
    setLastSubmittedText(trimmed);
    if (!isRetry) {
      setInput("");
      const optimisticUserMsg = {
        role: "user",
        content: trimmed,
        timestamp: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, optimisticUserMsg]);
    }

    try {
      const res = await sendChatMessage({
        sessionId: sessionId || undefined,
        message: trimmed,
      });
      if (res.sessionId && res.sessionId !== sessionId) {
        localStorage.setItem(SESSION_STORAGE_KEY, res.sessionId);
        setSessionId(res.sessionId);
      }
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.answer,
          filtersUsed: res.filtersUsed,
          citations: res.citations || [],
          artifacts: res.artifacts || [],
          timestamp: new Date().toISOString(),
        },
      ]);
      if ((res.artifacts || []).some((a) => a?.type === "draftCard")) {
        await refreshDraftsAndCategories();
        setLiveStatus("Expense draft created. Please review and confirm to save.");
      }
    } catch (err) {
      setErrorBanner(formatChatErrorBanner(err));
    } finally {
      setSending(false);
    }
  }

  async function handleSaveDraft(draftId, fields) {
    const res = await updateDraft(draftId, fields);
    if (res?.draft) {
      setMessages((prev) =>
        updateDraftCardInMessages(prev, draftId, { updatedDraft: res.draft })
      );
      setLiveStatus("Updated expense draft.");
      await refreshDraftsAndCategories();
    }
  }

  async function handleConfirmDraft(draftId, opts) {
    const res = await confirmDraft(draftId, opts);
    if (res?.expense) {
      setMessages((prev) =>
        updateDraftCardInMessages(prev, draftId, { confirmedExpense: res.expense })
      );
      setLiveStatus("Expense confirmed and saved to your ledger.");
      await refreshDraftsAndCategories();
    }
  }

  async function handleDiscardDraft(draftId) {
    await discardDraft(draftId);
    setMessages((prev) =>
      updateDraftCardInMessages(prev, draftId, { discarded: true })
    );
    setLiveStatus("Expense draft discarded.");
    await refreshDraftsAndCategories();
  }

  async function handleClearConversation() {
    setErrorBanner(null);
    const currentId = sessionId;
    localStorage.removeItem(SESSION_STORAGE_KEY);
    setSessionId("");
    setMessages([]);
    if (currentId) {
      try {
        await deleteChatSession(currentId);
      } catch {
        // 404 when already expired or empty is harmless
      }
    }
  }

  function handleFormSubmit(e) {
    e.preventDefault();
    submitQuestion(input);
  }

  return (
    <section className="card">
      <div className="section-header">
        <div style={{ display: "flex", alignItems: "center", gap: "0.6rem" }}>
          <h2 style={{ margin: 0 }}>Assistant</h2>
          <span
            aria-label={health?.status === "ok" ? "Assistant online" : "Assistant status"}
            title={health?.status === "ok" ? "Connected" : "Checking status"}
            style={{
              width: 10,
              height: 10,
              borderRadius: "50%",
              display: "inline-block",
              background: health?.status === "ok" ? "var(--success, #15803D)" : "var(--warning, #B45309)",
            }}
          />
          {health && health.status !== "ok" && (
            <button type="button" className="btn btn-ghost btn-sm" onClick={handleCheckConnection} disabled={checkingHealth}>
              Retry
            </button>
          )}
        </div>
        <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
          {openDrafts.length > 0 && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setShowDraftsPanel((v) => !v)}
            >
              Drafts ({openDrafts.length})
            </button>
          )}
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={sending || (messages.length === 0 && !sessionId)}
            onClick={handleClearConversation}
          >
            New chat
          </button>
        </div>
      </div>

      <div className="sr-only" aria-live="polite">
        {liveStatus}
      </div>

      {health?.ping && (
        <div
          className={`alert ${health.ping.ok ? "alert-success" : "alert-warning"}`}
          role="status"
          style={{ marginBottom: "0.75rem" }}
        >
          {health.ping.ok
            ? `Provider ping succeeded via ${health.ping.provider} (${health.ping.modelId}) in ${health.ping.latencyMs} ms.`
            : `Provider ping failed (${health.ping.code}): ${health.ping.message}`}
        </div>
      )}

      {showDraftsPanel && (
        <div className="card" style={{ background: "#f9fafb", marginBottom: "1rem" }}>
          <div className="section-header" style={{ marginBottom: "0.5rem" }}>
            <h3 style={{ margin: 0 }}>Open Expense Drafts ({openDrafts.length})</h3>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={refreshDraftsAndCategories}
            >
              Refresh Drafts
            </button>
          </div>
          {openDrafts.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>
              No open drafts right now. Say something like &quot;Add Rs 250 Uber ride today&quot; below.
            </p>
          ) : (
            openDrafts.map((d) => (
              <DraftArtifactCard
                key={d.draftId}
                artifact={{ type: "draftCard", draft: d }}
                categories={categories}
                onSaveDraft={handleSaveDraft}
                onConfirmDraft={handleConfirmDraft}
                onDiscardDraft={handleDiscardDraft}
                onOpenReceipt={onOpenReceipt}
              />
            ))
          )}
        </div>
      )}

      <div className="suggestion-row" role="group" aria-label="Suggested questions">
        {CHAT_SUGGESTIONS.map((q) => (
          <button
            key={q}
            type="button"
            className="suggestion-chip"
            disabled={sending}
            onClick={() => submitQuestion(q)}
          >
            {q}
          </button>
        ))}
      </div>

      {errorBanner && (
        <div className="alert alert-error" role="alert">
          <div className="section-header" style={{ marginBottom: "0.25rem" }}>
            <strong>
              {errorBanner.title} ({errorBanner.code})
            </strong>
            {errorBanner.retryable && lastSubmittedText && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={sending}
                onClick={() => submitQuestion(lastSubmittedText, { isRetry: true })}
              >
                Retry Last Message
              </button>
            )}
          </div>
          <div>{errorBanner.message}</div>
          <div className="muted" style={{ fontSize: "0.82rem", margin: "0.25rem 0 0 0" }}>
            {errorBanner.actionHint}
          </div>
        </div>
      )}

      <div className="chat-log" role="log" aria-live="polite" aria-label="Chat conversation">
        {loadingSession && messages.length === 0 ? (
          <SkeletonCard lines={3} />
        ) : messages.length === 0 ? (
          <p className="muted">
            Ask a question above, tap a suggestion chip, or speak/type an expense draft.
          </p>
        ) : (
          messages.map((msg, idx) => {
            const filterChips = formatFiltersChips(msg.filtersUsed);
            return (
              <div
                key={`${msg.role}-${idx}-${msg.timestamp || idx}`}
                className={`chat-bubble ${msg.role === "user" ? "chat-user" : "chat-assistant"}`}
              >
                <div className="chat-role-label">
                  {msg.role === "user" ? (
                    "You"
                  ) : (
                    <span className="chat-assistant-brand">
                      <Logo variant="mark" size={20} />
                      <span>Receipt Agent</span>
                    </span>
                  )}
                </div>
                <div className="chat-text">
                  {msg.role === "assistant" ? renderSafeMarkdown(msg.content) : msg.content}
                </div>

                {msg.role === "assistant" && filterChips.length > 0 && (
                  <div className="filter-chip-row" aria-label="Filters used">
                    {filterChips.map((chip) => (
                      <span key={chip} className="filter-chip">
                        {chip}
                      </span>
                    ))}
                  </div>
                )}

                {msg.role === "assistant" && Array.isArray(msg.citations) && msg.citations.length > 0 && (
                  <div className="citations-row" aria-label="Receipt citations">
                    <span className="muted" style={{ margin: 0, fontSize: "0.78rem" }}>
                      Citations:
                    </span>
                    {msg.citations.map((cid) => (
                      <button
                        key={cid}
                        type="button"
                        className="alt-chip"
                        onClick={() => onOpenReceipt(cid)}
                      >
                        Open {cid.slice(0, 12)}
                      </button>
                    ))}
                  </div>
                )}

                {msg.role === "assistant" &&
                  Array.isArray(msg.artifacts) &&
                  msg.artifacts.map((art, aIdx) => {
                    if (art?.type === "draftCard") {
                      return (
                        <DraftArtifactCard
                          key={`draft-${art.draft?.draftId || aIdx}`}
                          artifact={art}
                          categories={art.allowedCategories || categories}
                          onSaveDraft={handleSaveDraft}
                          onConfirmDraft={handleConfirmDraft}
                          onDiscardDraft={handleDiscardDraft}
                          onOpenReceipt={onOpenReceipt}
                        />
                      );
                    }
                    if (art?.type === "table") {
                      const cols = Array.isArray(art.columns) ? art.columns : [];
                      const rows = Array.isArray(art.rows) ? art.rows : [];
                      return (
                        <div key={`table-${art.title || aIdx}`} style={{ marginTop: "0.75rem", overflowX: "auto" }}>
                          <table className="data-table">
                            <caption>{art.title || "Result Table"}</caption>
                            <thead>
                              <tr>
                                {cols.map((col) => (
                                  <th key={col}>{col}</th>
                                ))}
                              </tr>
                            </thead>
                            <tbody>
                              {rows.map((row, rIdx) => (
                                <tr key={rIdx}>
                                  {(Array.isArray(row) ? row : []).map((cell, cIdx) => (
                                    <td key={cIdx}>{cell === null || cell === undefined ? "-" : String(cell)}</td>
                                  ))}
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      );
                    }
                    return (
                      <div key={`${art.title}-${aIdx}`} style={{ marginTop: "0.75rem" }}>
                        <AccessibleChart
                          title={art.title || "Result chart"}
                          type={art.type === "line" ? "line" : "bar"}
                          data={artifactToRows(art)}
                          labelKey="label"
                          valueKey="value"
                          currency={art.currency || "INR"}
                          valueLabel="Amount"
                        />
                      </div>
                    );
                  })}
              </div>
            );
          })
        )}

        {sending && (
          <div className="chat-bubble chat-assistant" aria-label="Assistant typing">
            <div className="chat-role-label">
              <span className="chat-assistant-brand">
                <Logo variant="mark" size={20} />
                <span>Receipt Agent</span>
              </span>
            </div>
            <div className="typing-indicator" role="status">
              <span className="typing-dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
              <span className="muted" style={{ margin: 0 }}>
                Querying your expenses and computing totals...
              </span>
            </div>
          </div>
        )}
      </div>

      <form onSubmit={handleFormSubmit} className="chat-input-form">
        <div
          className="button-row"
          style={{ alignItems: "center", flexWrap: "wrap", marginBottom: "0.5rem" }}
        >
          {speechSupported ? (
            <>
              <button
                type="button"
                className={`btn btn-sm ${listening ? "btn-primary" : "btn-secondary"}`}
                aria-pressed={listening}
                disabled={sending}
                onClick={handleToggleVoice}
              >
                {listening ? "Stop Listening" : "Speak"}
              </button>
              <label htmlFor="chat-voice-locale" className="sr-only">
                Voice recognition language
              </label>
              <select
                id="chat-voice-locale"
                className="select-input"
                value={voiceLocale}
                onChange={(e) => setVoiceLocale(e.target.value)}
                disabled={listening || sending}
              >
                {VOICE_LOCALE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </>
          ) : (
            <span className="muted" style={{ fontSize: "0.8rem", margin: 0 }}>
              Microphone dictation is unavailable in this browser; type your command below.
            </span>
          )}
          {voiceHint && (
            <span className="muted" style={{ fontSize: "0.8rem", margin: 0 }}>
              {voiceHint}
            </span>
          )}
        </div>

        <label htmlFor="chat-message-input" className="sr-only">
          Ask a question or add an expense draft
        </label>
        <textarea
          id="chat-message-input"
          rows={2}
          maxLength={MAX_CHAT_CHARS}
          placeholder="Ask about spending, budgets, warranties, refunds — or say 'Add Rs 250 Uber ride today'..."
          value={input}
          disabled={sending}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submitQuestion(input);
            }
          }}
        />
        <div className="chat-form-footer">
          <span className="muted" style={{ margin: 0, fontSize: "0.8rem" }}>
            {input.length} / {MAX_CHAT_CHARS} — Your browser may send audio to its speech service. Only the text is sent to Receipt Agent.
          </span>
          <button
            type="submit"
            className="btn btn-primary"
            disabled={sending || !input.trim() || input.length > MAX_CHAT_CHARS}
          >
            {sending ? "Sending..." : "Send"}
          </button>
        </div>
      </form>
    </section>
  );
}
