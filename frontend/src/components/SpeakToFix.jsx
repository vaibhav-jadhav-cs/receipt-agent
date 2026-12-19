import { useEffect, useId, useMemo, useRef, useState } from "react";
import { proposeVoiceEdit, updateExpense } from "../api/client";
import {
  FIELD_LABELS,
  VOICE_EXAMPLE_CHIPS,
  VOICE_LOCALE_OPTIONS,
  buildApplyPatchPayload,
  buildInitialDiffSelection,
  buildUndoPatchPayload,
  formatPatchValue,
  getSpeechRecognitionCtor,
} from "../utils/voiceEdit";

const UNDO_WINDOW_MS = 30000;

/**
 * Accessible "Speak to fix" voice & command proposal control.
 * Never saves changes until the user confirms inside the Diff Dialog.
 */
export default function SpeakToFix({
  expense,
  onApplied,
  onReloadExpense,
}) {
  const inputId = useId();
  const localeId = useId();
  const dialogTitleId = useId();
  const SpeechCtor = useMemo(() => getSpeechRecognitionCtor(), []);

  const [locale, setLocale] = useState("en-IN");
  const [transcript, setTranscript] = useState("");
  const [interimText, setInterimText] = useState("");
  const [listening, setListening] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [applying, setApplying] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [announcement, setAnnouncement] = useState("");

  // Proposal returned by POST /expenses/{id}/voice-edit
  const [proposal, setProposal] = useState(null);
  const [selectedFields, setSelectedFields] = useState({});
  const [conflictState, setConflictState] = useState(false);

  // 30-second Undo state
  const [undoState, setUndoState] = useState(null);
  const [undoing, setUndoing] = useState(false);

  const recognitionRef = useRef(null);
  const undoTimerRef = useRef(null);
  const applyButtonRef = useRef(null);
  const triggerFocusRef = useRef(null);

  useEffect(() => {
    return () => {
      if (recognitionRef.current) {
        try {
          recognitionRef.current.abort();
        } catch {
          // Ignore cleanup errors on unmount.
        }
      }
      if (undoTimerRef.current) {
        clearTimeout(undoTimerRef.current);
      }
    };
  }, []);

  // Reset pending proposal / Undo when navigating to a different expense.
  useEffect(() => {
    setProposal(null);
    setSelectedFields({});
    setConflictState(false);
    setErrorMsg("");
    setUndoState(null);
    if (undoTimerRef.current) {
      clearTimeout(undoTimerRef.current);
      undoTimerRef.current = null;
    }
  }, [expense?.expenseId]);

  useEffect(() => {
    if (proposal && applyButtonRef.current) {
      applyButtonRef.current.focus();
    }
  }, [proposal]);

  function startUndoWindow({ previousValues, currentVersion, appliedFields }) {
    if (undoTimerRef.current) {
      clearTimeout(undoTimerRef.current);
    }
    setUndoState({
      previousValues,
      currentVersion,
      appliedFields,
    });
    undoTimerRef.current = setTimeout(() => {
      setUndoState(null);
      undoTimerRef.current = null;
    }, UNDO_WINDOW_MS);
  }

  function stopListening() {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // Ignore stop race.
      }
    }
    setListening(false);
    setInterimText("");
  }

  function toggleListening() {
    if (!SpeechCtor) return;
    if (listening) {
      stopListening();
      setAnnouncement("Stopped listening.");
      return;
    }

    setErrorMsg("");
    const recognition = new SpeechCtor();
    recognition.lang = locale;
    recognition.interimResults = true;
    recognition.continuous = false;
    recognition.maxAlternatives = 1;

    let finalBuffer = transcript ? `${transcript.trim()} ` : "";

    recognition.onstart = () => {
      setListening(true);
      setInterimText("");
      setAnnouncement(`Listening in ${locale === "hi-IN" ? "Hindi" : "English (India)"}.`);
    };

    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const res = event.results[i];
        const text = res[0]?.transcript || "";
        if (res.isFinal) {
          finalBuffer = `${finalBuffer}${text} `.trim() + " ";
          const committed = finalBuffer.trim().slice(0, 500);
          setTranscript(committed);
          setAnnouncement(`Recognised: ${committed}`);
        } else {
          interim += text;
        }
      }
      setInterimText(interim.trim());
    };

    recognition.onerror = (event) => {
      setListening(false);
      setInterimText("");
      if (event?.error && event.error !== "aborted" && event.error !== "no-speech") {
        setErrorMsg(`Speech recognition error: ${event.error}. You can edit the text below.`);
      }
    };

    recognition.onend = () => {
      setListening(false);
      setInterimText("");
      recognitionRef.current = null;
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
    } catch (err) {
      setListening(false);
      setErrorMsg(err.message || "Could not start microphone.");
    }
  }

  async function handlePropose() {
    if (!expense?.expenseId) return;
    const cleaned = transcript.trim();
    if (!cleaned) {
      setErrorMsg("Enter or speak an edit command first.");
      return;
    }
    if (listening) {
      stopListening();
    }

    setSubmitting(true);
    setErrorMsg("");
    setConflictState(false);
    try {
      const res = await proposeVoiceEdit(expense.expenseId, {
        transcript: cleaned.slice(0, 500),
        locale,
      });
      setProposal(res);
      setSelectedFields(buildInitialDiffSelection(res.patch));
      const count = Object.keys(res.patch || {}).length;
      setAnnouncement(
        count > 0
          ? `Proposed ${count} change${count === 1 ? "" : "s"} in ${res.source} mode.`
          : "No changes were proposed from that command."
      );
    } catch (err) {
      setErrorMsg(err.message || "Could not process voice command.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleApplySelected({ retryLatestVersion = false } = {}) {
    if (!proposal || !expense?.expenseId) return;
    const targetVersion = retryLatestVersion
      ? expense.version || 1
      : proposal.baseVersion || expense.version || 1;
    const built = buildApplyPatchPayload({
      patch: proposal.patch,
      selectedFields,
      baseVersion: targetVersion,
    });
    if (!built) {
      setErrorMsg("Select at least one proposed field to apply.");
      return;
    }

    setApplying(true);
    setErrorMsg("");
    try {
      const res = await updateExpense(expense.expenseId, built.payload);
      const updated = res.expense;
      setProposal(null);
      setConflictState(false);
      startUndoWindow({
        previousValues: built.previousValues,
        currentVersion: updated.version,
        appliedFields: built.appliedFields,
      });
      setAnnouncement(
        `Applied ${built.appliedFields.length} field change${
          built.appliedFields.length === 1 ? "" : "s"
        }. Undo available for 30 seconds.`
      );
      if (typeof onApplied === "function") {
        onApplied(updated);
      }
    } catch (err) {
      if (err.status === 409) {
        setConflictState(true);
        setErrorMsg(
          "Conflict (409): This expense was updated elsewhere. Loaded the latest version — tap Retry Apply to apply on top of the latest version."
        );
        setAnnouncement("Version conflict detected. Latest expense reloaded.");
        if (typeof onReloadExpense === "function") {
          await onReloadExpense();
        }
      } else {
        setErrorMsg(err.message || "Failed to apply selected edits.");
      }
    } finally {
      setApplying(false);
    }
  }

  async function handleUndo() {
    if (!undoState || !expense?.expenseId) return;
    const undoPayload = buildUndoPatchPayload({
      previousValues: undoState.previousValues,
      currentVersion: expense.version || undoState.currentVersion,
    });
    if (!undoPayload) return;

    setUndoing(true);
    setErrorMsg("");
    try {
      const res = await updateExpense(expense.expenseId, undoPayload);
      if (undoTimerRef.current) {
        clearTimeout(undoTimerRef.current);
        undoTimerRef.current = null;
      }
      setUndoState(null);
      setAnnouncement("Reverted voice edit changes.");
      if (typeof onApplied === "function") {
        onApplied(res.expense);
      }
    } catch (err) {
      if (err.status === 409 && typeof onReloadExpense === "function") {
        await onReloadExpense();
        setErrorMsg("Conflict (409): Expense changed again before undo. Reloaded latest version.");
      } else {
        setErrorMsg(err.message || "Failed to undo changes.");
      }
    } finally {
      setUndoing(false);
    }
  }

  function closeProposalDialog() {
    setProposal(null);
    setConflictState(false);
    if (triggerFocusRef.current) {
      triggerFocusRef.current.focus();
    }
  }

  const patchEntries = Object.entries(proposal?.patch || {});
  const selectedCount = patchEntries.filter(([field]) => selectedFields[field]).length;

  return (
    <div className="voice-edit-box" role="region" aria-label="Speak to fix">
      <div className="voice-edit-header">
        <div>
          <strong>Speak to fix</strong>
          <span className="helper-text" style={{ display: "inline", marginLeft: "0.45rem" }}>
            Propose edits by voice or text — nothing saves until you click Apply.
          </span>
        </div>
        {proposal?.source === "rules" && (
          <span
            className="rules-badge"
            title={proposal.message || "AI unavailable, simple commands only"}
          >
            Rules mode: simple commands only
          </span>
        )}
      </div>

      <div className="voice-controls-row">
        {SpeechCtor ? (
          <>
            <button
              type="button"
              className={`btn btn-sm ${listening ? "btn-danger" : "btn-secondary"}`}
              aria-pressed={listening}
              onClick={toggleListening}
            >
              {listening ? "Stop listening" : "Mic: Start speaking"}
            </button>
            <label htmlFor={localeId} className="sr-only">
              Speech recognition language
            </label>
            <select
              id={localeId}
              aria-label="Speech recognition language"
              className="select-input"
              style={{ width: "auto" }}
              value={locale}
              disabled={listening}
              onChange={(e) => setLocale(e.target.value)}
            >
              {VOICE_LOCALE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </>
        ) : (
          <p className="helper-text" style={{ margin: 0 }}>
            Voice input is unavailable in this browser (e.g. Firefox). Type a command below instead.
          </p>
        )}
      </div>

      {listening && (
        <p className="helper-text" style={{ color: "#b91c1c", fontWeight: 600 }}>
          Listening... {interimText ? `Hearing: "${interimText}"` : "Speak clearly now."}
        </p>
      )}

      <div className="field" style={{ marginTop: "0.5rem" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <label htmlFor={inputId}>Type a command instead</label>
          <span className="helper-text" style={{ margin: 0 }}>
            {transcript.length} / 500
          </span>
        </div>
        <div className="button-row">
          <input
            ref={triggerFocusRef}
            id={inputId}
            type="text"
            maxLength={500}
            placeholder="e.g. total is 691, category Groceries, mark as business"
            value={transcript}
            onChange={(e) => setTranscript(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handlePropose();
              }
            }}
          />
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={submitting || !transcript.trim()}
            onClick={handlePropose}
          >
            {submitting ? "Checking..." : "Propose edits"}
          </button>
        </div>
      </div>

      <div className="filter-chip-row" aria-label="Example voice commands">
        {VOICE_EXAMPLE_CHIPS.map((example) => (
          <button
            key={example}
            type="button"
            className="tag-chip"
            style={{ cursor: "pointer" }}
            onClick={() => setTranscript(example)}
          >
            {example}
          </button>
        ))}
      </div>

      <p className="helper-text" style={{ marginTop: "0.45rem", marginBottom: 0 }}>
        Your browser may send audio to its speech service. Only the text is sent to Receipt Agent.
      </p>

      {errorMsg && !proposal && (
        <div className="alert alert-error" role="alert" style={{ marginTop: "0.6rem" }}>
          {errorMsg}
        </div>
      )}

      {undoState && (
        <div className="undo-banner" role="status">
          <span>
            Applied {undoState.appliedFields.map((f) => FIELD_LABELS[f] || f).join(", ")}.
          </span>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={undoing}
            onClick={handleUndo}
          >
            {undoing ? "Undoing..." : "Undo (30s)"}
          </button>
        </div>
      )}

      {/* Accessible live region announcing recognition and patch outcomes */}
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>

      {proposal && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby={dialogTitleId}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              closeProposalDialog();
            }
          }}
        >
          <div className="card modal-card" style={{ maxWidth: "680px" }}>
            <div className="section-header" style={{ marginBottom: "0.75rem" }}>
              <h3 id={dialogTitleId} style={{ margin: 0 }}>
                Review Proposed Changes
              </h3>
              <span className={proposal.source === "rules" ? "rules-badge" : "source-tag"}>
                {proposal.source === "rules"
                  ? "Rules mode (limited)"
                  : "AI proposal"}
              </span>
            </div>

            {proposal.message && (
              <div className="alert alert-warning" role="status">
                {proposal.message}
              </div>
            )}

            {errorMsg && (
              <div className="alert alert-error" role="alert">
                {errorMsg}
              </div>
            )}

            {(proposal.warnings || []).length > 0 && (
              <div className="alert alert-warning" role="status">
                <strong>Warnings:</strong>
                <ul style={{ margin: "0.25rem 0 0 1.2rem" }}>
                  {proposal.warnings.map((w, idx) => (
                    <li key={idx}>{w}</li>
                  ))}
                </ul>
              </div>
            )}

            {patchEntries.length === 0 ? (
              <p className="muted">
                No valid field changes could be extracted from your command.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="diff-table">
                  <thead>
                    <tr>
                      <th>Apply</th>
                      <th>Field</th>
                      <th>Current</th>
                      <th>Proposed</th>
                      <th>Confidence</th>
                      <th>Flags</th>
                    </tr>
                  </thead>
                  <tbody>
                    {patchEntries.map(([field, entry]) => {
                      const flaggedCheck = entry?.flag === "check";
                      return (
                        <tr key={field}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`Apply change to ${FIELD_LABELS[field] || field}`}
                              checked={Boolean(selectedFields[field])}
                              onChange={(e) =>
                                setSelectedFields((prev) => ({
                                  ...prev,
                                  [field]: e.target.checked,
                                }))
                              }
                            />
                          </td>
                          <td>
                            <strong>{FIELD_LABELS[field] || field}</strong>
                          </td>
                          <td>{formatPatchValue(entry?.old)}</td>
                          <td>
                            <strong>{formatPatchValue(entry?.new)}</strong>
                          </td>
                          <td>{Math.round((entry?.confidence || 0) * 100)}%</td>
                          <td>
                            {flaggedCheck ? (
                              <span className="sev-badge sev-warning">
                                Check required
                              </span>
                            ) : (
                              <span className="helper-text">OK</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {(proposal.unrecognised || []).length > 0 && (
              <div style={{ marginTop: "0.85rem" }}>
                <strong style={{ fontSize: "0.88rem" }}>Unrecognised / skipped phrases:</strong>
                <ul className="issue-list" style={{ marginTop: "0.35rem" }}>
                  {proposal.unrecognised.map((item, idx) => (
                    <li key={idx}>
                      <code>{item.phrase}</code> — {item.reason}
                      {item.suggestion ? ` (Did you mean "${item.suggestion}"?)` : ""}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="button-row" style={{ justifyContent: "flex-end", marginTop: "1rem" }}>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={applying}
                onClick={closeProposalDialog}
              >
                Cancel
              </button>
              {conflictState ? (
                <button
                  ref={applyButtonRef}
                  type="button"
                  className="btn btn-primary"
                  disabled={applying || selectedCount === 0}
                  onClick={() => handleApplySelected({ retryLatestVersion: true })}
                >
                  {applying ? "Retrying..." : "Retry Apply"}
                </button>
              ) : (
                <button
                  ref={applyButtonRef}
                  type="button"
                  className="btn btn-primary"
                  disabled={applying || selectedCount === 0}
                  onClick={() => handleApplySelected({ retryLatestVersion: false })}
                >
                  {applying
                    ? "Applying..."
                    : `Apply selected (${selectedCount})`}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
