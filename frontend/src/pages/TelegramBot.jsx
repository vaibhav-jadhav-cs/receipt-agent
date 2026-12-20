import { useCallback, useEffect, useState } from "react";
import {
  createTelegramLinkCode,
  disconnectTelegram,
  getTelegramStatus,
} from "../api/client";
import Icon from "../components/Icon";
import StatusBadge from "../components/StatusBadge";

export default function TelegramBot() {
  const [telegramStatus, setTelegramStatus] = useState(null);
  const [telegramLinkInfo, setTelegramLinkInfo] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await getTelegramStatus();
      setTelegramStatus(res);
    } catch (err) {
      setError(err.message || "Failed to load Telegram bot status.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadStatus();
  }, [loadStatus]);

  async function handleConnectTelegram() {
    setBusy(true);
    setError("");
    setInfo("");
    setCopied(false);
    try {
      const res = await createTelegramLinkCode();
      setTelegramLinkInfo(res);
    } catch (err) {
      setError(err.message || "Failed to generate Telegram link code.");
    } finally {
      setBusy(false);
    }
  }

  async function handleCopyTelegramCode() {
    if (!telegramLinkInfo?.code) return;
    try {
      await navigator.clipboard.writeText(telegramLinkInfo.code);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("Could not copy code automatically. Please copy it manually.");
    }
  }

  async function handleDisconnectTelegram() {
    setBusy(true);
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
      setBusy(false);
    }
  }

  const botName = telegramStatus?.botUsername || "Receipt_AgentBot";

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Telegram Bot</h2>
          <p className="muted">
            Snap bills on the go, check monthly spend, subscriptions, warranties, and your setup from Telegram.
          </p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={loadStatus} disabled={loading || busy}>
          Refresh
        </button>
      </div>

      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {info && <div className="alert alert-success" role="status">{info}</div>}

      {loading ? (
        <p className="muted">Loading Telegram bot status...</p>
      ) : (
        <div className="insight-card" style={{ marginTop: "0.75rem" }}>
          <div className="section-header" style={{ marginBottom: "0.5rem", alignItems: "center" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.6rem" }}>
              <span className="kpi-icon-chip kpi-icon-primary" aria-hidden="true">
                <Icon name="chat" size={16} />
              </span>
              <div>
                <h3 style={{ margin: 0 }}>@{botName}</h3>
                <p className="muted" style={{ margin: "2px 0 0", fontSize: "0.85rem" }}>
                  Forward receipts or run <code>/summary</code>, <code>/batch</code>, <code>/settings</code>, and <code>/warranties</code>.
                </p>
              </div>
            </div>
            <StatusBadge
              status={telegramStatus?.connected ? "CONFIRMED" : "PENDING"}
              label={telegramStatus?.connected ? "Connected" : "Not connected"}
            />
          </div>

          {telegramStatus?.connected ? (
            <div className="button-row" style={{ marginTop: "0.85rem", flexWrap: "wrap" }}>
              <a
                href={`https://t.me/${botName}`}
                target="_blank"
                rel="noreferrer"
                className="btn btn-primary"
              >
                Open @{botName}
              </a>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={busy}
                onClick={handleDisconnectTelegram}
              >
                {busy ? "Disconnecting..." : "Disconnect"}
              </button>
            </div>
          ) : (
            <div style={{ marginTop: "0.85rem" }}>
              <div className="button-row" style={{ flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={handleConnectTelegram}
                >
                  {busy ? "Generating code..." : "Connect Telegram Bot"}
                </button>
              </div>

              {telegramLinkInfo && (
                <div className="alert alert-info" role="status" style={{ marginTop: "0.85rem" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap" }}>
                    <span>One-time link code:</span>
                    <code style={{ fontSize: "1rem", fontWeight: 700, letterSpacing: "0.08em" }}>
                      {telegramLinkInfo.code}
                    </code>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={handleCopyTelegramCode}
                    >
                      {copied ? "Copied" : "Copy"}
                    </button>
                    <a
                      href={telegramLinkInfo.deepLink}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-primary btn-sm"
                    >
                      Open @{telegramLinkInfo.botUsername || botName}
                    </a>
                  </div>
                  <p className="muted" style={{ margin: "0.45rem 0 0", fontSize: "0.84rem" }}>
                    Tap Start in Telegram to finish linking. Code expires in 10 minutes.
                  </p>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
