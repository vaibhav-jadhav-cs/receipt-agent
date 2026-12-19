import { useEffect, useState } from "react";
import { deleteChatSession, getChatSession, sendChatMessage } from "../api/client";
import AccessibleChart from "../components/AccessibleChart";

const SESSION_STORAGE_KEY = "receipt_agent_chat_session_id";
const MAX_CHAT_CHARS = 1000;

const SUGGESTIONS = [
  "How much did I spend on travel last month?",
  "Top 5 vendors this financial year",
  "Any subscriptions I forgot?",
  "Show my GST summary this financial year",
];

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

export default function Chat({ onOpenReceipt }) {
  const [sessionId, setSessionId] = useState(() => localStorage.getItem(SESSION_STORAGE_KEY) || "");
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [loadingSession, setLoadingSession] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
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
    };
  }, [sessionId]);

  async function submitQuestion(text) {
    const trimmed = text.trim();
    if (!trimmed || sending || trimmed.length > MAX_CHAT_CHARS) return;
    setError("");
    setSending(true);
    setInput("");

    const optimisticUserMsg = {
      role: "user",
      content: trimmed,
      timestamp: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUserMsg]);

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
    } catch (err) {
      setError(
        err.status === 504
          ? "Request timed out under the 30s limit. Try narrowing the date range."
          : err.message || "Chat assistant request failed."
      );
    } finally {
      setSending(false);
    }
  }

  async function handleClearConversation() {
    setError("");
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
        <div>
          <h2>Ask Receipt Agent</h2>
          <p className="muted">
            Natural-language spend Q&amp;A backed by deterministic database queries (max 6 tool calls, read-only).
          </p>
        </div>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          disabled={sending || (messages.length === 0 && !sessionId)}
          onClick={handleClearConversation}
        >
          Clear Conversation
        </button>
      </div>

      <div className="suggestion-row" role="group" aria-label="Suggested questions">
        {SUGGESTIONS.map((q) => (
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

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      <div className="chat-log" role="log" aria-live="polite" aria-label="Chat conversation">
        {loadingSession && messages.length === 0 ? (
          <p className="muted">Loading previous conversation...</p>
        ) : messages.length === 0 ? (
          <p className="muted">
            Ask a question above or pick a suggestion chip to explore your spending.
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
                  {msg.role === "user" ? "You" : "Receipt Agent"}
                </div>
                <div className="chat-text">{msg.content}</div>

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
                  msg.artifacts.map((art, aIdx) => (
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
                  ))}
              </div>
            );
          })
        )}

        {sending && (
          <div className="chat-bubble chat-assistant" aria-label="Assistant typing">
            <div className="chat-role-label">Receipt Agent</div>
            <div className="muted" style={{ margin: 0 }}>
              Querying your expenses and computing totals...
            </div>
          </div>
        )}
      </div>

      <form onSubmit={handleFormSubmit} className="chat-input-form">
        <label htmlFor="chat-message-input" className="sr-only">
          Ask a question about your expenses
        </label>
        <textarea
          id="chat-message-input"
          rows={2}
          maxLength={MAX_CHAT_CHARS}
          placeholder="Ask about spending, categories, vendors, GST, or specific receipts..."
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
            {input.length} / {MAX_CHAT_CHARS}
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
