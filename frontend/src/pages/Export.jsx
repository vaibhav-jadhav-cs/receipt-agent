import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createAccountantPackJob,
  createExport,
  getExportJobStatus,
  getExportPreview,
} from "../api/client";

const PACK_ERROR_MEANINGS = {
  ZIP_SIZE_LIMIT_EXCEEDED:
    "The selected receipts exceed the maximum ZIP archive size limit. Narrow the date range or uncheck 'Include original images'.",
  EXPORT_LIMIT_EXCEEDED:
    "Too many matching receipts for a single pack. Please narrow your month or date range.",
  PACK_LIMIT_REACHED:
    "Daily Accountant Pack generation limit reached. Try again tomorrow.",
  JOB_ALREADY_RUNNING:
    "An Accountant Pack job is already queued or running for your account.",
  TIMEOUT:
    "Pack generation exceeded the 15-minute worker timeout. Try fewer receipts or exclude images.",
};

function currentMonthStr() {
  const { year, month } = istTodayParts();
  return `${year}-${pad2(month)}`;
}

function istTodayParts() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return {
    year: Number(map.year),
    month: Number(map.month),
    day: Number(map.day),
  };
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function daysInMonth(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function getPresetDates(preset) {
  const { year, month } = istTodayParts();
  if (preset === "last_month") {
    const prevMonth = month === 1 ? 12 : month - 1;
    const prevYear = month === 1 ? year - 1 : year;
    return {
      from: `${prevYear}-${pad2(prevMonth)}-01`,
      to: `${prevYear}-${pad2(prevMonth)}-${pad2(daysInMonth(prevYear, prevMonth))}`,
    };
  }
  if (preset === "this_fy") {
    const fyStart = month >= 4 ? year : year - 1;
    return {
      from: `${fyStart}-04-01`,
      to: `${fyStart + 1}-03-31`,
    };
  }
  return {
    from: `${year}-${pad2(month)}-01`,
    to: `${year}-${pad2(month)}-${pad2(daysInMonth(year, month))}`,
  };
}

export default function Export({ onOpenMissingBreakup }) {
  const initialRange = useMemo(() => getPresetDates("this_month"), []);
  const [preset, setPreset] = useState("this_month");
  const [fromDate, setFromDate] = useState(initialRange.from);
  const [toDate, setToDate] = useState(initialRange.to);
  const [format, setFormat] = useState("xlsx");
  const [statusFilter, setStatusFilter] = useState("CONFIRMED");

  const [preview, setPreview] = useState(null);
  const [loadingPreview, setLoadingPreview] = useState(true);
  const [downloading, setDownloading] = useState(false);
  const [exportResult, setExportResult] = useState(null);
  const [linkExpired, setLinkExpired] = useState(false);
  const [error, setError] = useState("");

  // Accountant Pack (ZIP job) state
  const [packMonth, setPackMonth] = useState(currentMonthStr);
  const [packStatus, setPackStatus] = useState("CONFIRMED");
  const [packIncludeImages, setPackIncludeImages] = useState(true);
  const [packJob, setPackJob] = useState(null);
  const [packBusy, setPackBusy] = useState(false);
  const [packError, setPackError] = useState("");
  const pollTimerRef = useRef(null);

  const loadPreview = useCallback(async () => {
    if (!fromDate || !toDate) return;
    setLoadingPreview(true);
    setError("");
    try {
      const data = await getExportPreview({
        from: fromDate,
        to: toDate,
        status: statusFilter,
      });
      setPreview(data);
    } catch (err) {
      setPreview(null);
      setError(err.message || "Failed to load export preview.");
    } finally {
      setLoadingPreview(false);
    }
  }, [fromDate, toDate, statusFilter]);

  useEffect(() => {
    setExportResult(null);
    setLinkExpired(false);
    loadPreview();
  }, [loadPreview]);

  useEffect(() => {
    return () => {
      if (pollTimerRef.current) {
        clearTimeout(pollTimerRef.current);
      }
    };
  }, []);

  const pollJobUntilDone = useCallback((jobId) => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
    }
    const startedMs = Date.now();
    const tick = async () => {
      if (Date.now() - startedMs > 120000) {
        setPackError("Accountant Pack took longer than 2 minutes. Please retry.");
        setPackBusy(false);
        return;
      }
      try {
        const res = await getExportJobStatus(jobId);
        const job = res?.job;
        if (!job) {
          setPackError("Could not read Accountant Pack status. Please retry.");
          setPackBusy(false);
          return;
        }
        setPackJob(job);
        if (job.status === "QUEUED" || job.status === "RUNNING") {
          pollTimerRef.current = setTimeout(tick, 2000);
        } else if (job.status === "FAILED") {
          const meaning = PACK_ERROR_MEANINGS[job.errorCode];
          setPackError(meaning || job.step || "Accountant Pack generation failed.");
          setPackBusy(false);
        } else {
          setPackBusy(false);
        }
      } catch (err) {
        setPackError(err.message || "Failed to poll Accountant Pack job status.");
        setPackBusy(false);
      }
    };
    pollTimerRef.current = setTimeout(tick, 1200);
  }, []);

  async function handleStartAccountantPack(e) {
    if (e && e.preventDefault) e.preventDefault();
    setPackError("");
    setPackJob(null);
    setPackBusy(true);
    try {
      const res = await createAccountantPackJob({
        month: packMonth,
        status: packStatus,
        includeImages: packIncludeImages,
      });
      if (res?.job) {
        setPackJob(res.job);
        pollJobUntilDone(res.job.jobId);
      } else {
        setPackError("Pack request did not return a job. Please retry.");
        setPackBusy(false);
      }
    } catch (err) {
      const meaning = PACK_ERROR_MEANINGS[err.code];
      setPackError(meaning ? `${err.message} (${meaning})` : err.message || "Failed to start Accountant Pack.");
      setPackBusy(false);
    }
  }

  useEffect(() => {
    if (!exportResult?.expiresAt) {
      setLinkExpired(false);
      return undefined;
    }
    const expiresMs = new Date(exportResult.expiresAt).getTime();
    if (Number.isNaN(expiresMs)) {
      return undefined;
    }
    const remainingMs = expiresMs - Date.now();
    if (remainingMs <= 0) {
      setLinkExpired(true);
      return undefined;
    }
    setLinkExpired(false);
    const timer = setTimeout(() => {
      setLinkExpired(true);
    }, remainingMs);
    return () => clearTimeout(timer);
  }, [exportResult]);

  function handlePresetChange(nextPreset) {
    setPreset(nextPreset);
    if (nextPreset !== "custom") {
      const range = getPresetDates(nextPreset);
      setFromDate(range.from);
      setToDate(range.to);
    }
  }

  async function runExportDownload({ fmt, from, to, status }) {
    setError("");
    setDownloading(true);
    setLinkExpired(false);
    try {
      const res = await createExport({
        format: fmt,
        from,
        to,
        status,
      });
      setExportResult(res);
      if (res.downloadUrl) {
        const anchor = document.createElement("a");
        anchor.href = res.downloadUrl;
        anchor.download = res.fileName || `receipts_${from}_${to}.${fmt}`;
        anchor.rel = "noopener noreferrer";
        document.body.appendChild(anchor);
        anchor.click();
        document.body.removeChild(anchor);
      }
    } catch (err) {
      setError(err.message || "Failed to generate export.");
    } finally {
      setDownloading(false);
    }
  }

  async function handleDownload(event) {
    if (event && event.preventDefault) event.preventDefault();
    await runExportDownload({
      fmt: format,
      from: fromDate,
      to: toDate,
      status: statusFilter,
    });
  }

  const unreviewedExcluded = preview?.excludedNeedsReviewCount || 0;
  const unconfirmedExcluded = preview?.excludedNotConfirmedCount || 0;
  const missingBreakupCount = preview?.missingTaxBreakupCount || 0;
  const readiness = preview?.filingReadiness || null;
  const isEmpty = Boolean(preview && preview.expenseCount === 0);

  return (
    <section className="card">
      <div className="section-header">
        <div>
          <h2>Export Expenses &amp; GST Register</h2>
          <p className="muted">
            Download accountant-ready Excel (.xlsx) or CSV exports (up to 5,000 expenses per export).
          </p>
        </div>
        <button
          type="button"
          className="btn btn-secondary"
          onClick={loadPreview}
          disabled={loadingPreview || downloading}
        >
          {loadingPreview ? "Refreshing..." : "Refresh Preview"}
        </button>
      </div>

      <div className="alert alert-info" role="note">
        <strong>Notice:</strong>{" "}
        {preview?.disclaimer ||
          "Prepared from extracted data for your accountant. Not a GST return. Verify before filing."}
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      <div className="kpi-grid" style={{ margin: "1rem 0" }}>
        <div className="card" style={{ border: "2px solid var(--primary, #4f46e5)" }}>
          <strong>Download CA Filing Pack (Excel + Bills ZIP)</strong>
          <p className="muted" style={{ fontSize: "0.86rem", margin: "0.35rem 0 0.5rem" }}>
            CA_Pack_{packMonth}.zip: 6-sheet CA Excel (Summary, Purchase_Register_GSTR2B, Expenses_NonStock, Credit_Debit_Notes, GSTR3B_Summary, HSN_Summary), renamed bills, Tally CSV &amp; README_FOR_CA.txt.
          </p>
          {preview && (
            <p className="muted" style={{ fontSize: "0.82rem", margin: "0 0 0.65rem" }}>
              {unreviewedExcluded} bill{unreviewedExcluded === 1 ? "" : "s"} need checking
              {readiness
                ? ` · Missing GSTIN: ${readiness.missingGstinCount || 0} · Missing Inv No: ${readiness.missingInvoiceNumberCount || 0} · Credit bills: ${readiness.creditBillsCount || 0}`
                : ""}
            </p>
          )}
          <button type="button" className="btn btn-primary btn-sm" disabled={packBusy} onClick={handleStartAccountantPack}>
            {packBusy ? `Preparing... ${packJob?.progress ?? 0}%` : "Prepare"}
          </button>
          {packJob?.status === "DONE" && packJob?.downloadUrl && (
            <div style={{ marginTop: "0.5rem" }}>
              <a className="btn btn-secondary btn-sm" href={packJob.downloadUrl} download={packJob.resultFileName || `CA_Pack_${packMonth}.zip`} rel="noopener noreferrer">
                Ready: Download ZIP
              </a>
            </div>
          )}
          {packError && (
            <div style={{ marginTop: "0.5rem", fontSize: "0.82rem", color: "var(--danger, #b91c1c)" }} role="alert">
              <div>{packError}</div>
              <button type="button" className="btn btn-secondary btn-sm" style={{ marginTop: "0.35rem" }} onClick={handleStartAccountantPack}>
                Retry
              </button>
            </div>
          )}
        </div>
        <div className="card">
          <strong>Excel for this month</strong>
          <p className="muted" style={{ fontSize: "0.86rem", margin: "0.35rem 0 0.75rem" }}>
            6-sheet CA workbook (.xlsx): Summary, Purchase_Register_GSTR2B, Expenses_NonStock, Credit_Debit_Notes, GSTR3B_Summary &amp; HSN_Summary.
          </p>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={downloading}
            onClick={() => {
              const range = getPresetDates("this_month");
              setFormat("xlsx");
              setPreset("this_month");
              setFromDate(range.from);
              setToDate(range.to);
              runExportDownload({ fmt: "xlsx", from: range.from, to: range.to, status: statusFilter });
            }}
          >
            {downloading ? "Preparing..." : "Prepare"}
          </button>
          {exportResult?.format === "xlsx" && exportResult?.downloadUrl && !linkExpired && (
            <div style={{ marginTop: "0.5rem" }}>
              <a className="btn btn-secondary btn-sm" href={exportResult.downloadUrl} download={exportResult.fileName || "receipts.xlsx"} rel="noopener noreferrer">
                Ready: Download XLSX
              </a>
            </div>
          )}
          {error && (
            <div style={{ marginTop: "0.5rem", fontSize: "0.82rem", color: "var(--danger, #b91c1c)" }} role="alert">
              <div>{error}</div>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                style={{ marginTop: "0.35rem" }}
                onClick={() => {
                  const range = getPresetDates("this_month");
                  runExportDownload({ fmt: "xlsx", from: range.from, to: range.to, status: statusFilter });
                }}
              >
                Retry
              </button>
            </div>
          )}
        </div>
        <div className="card">
          <strong>CSV or custom range</strong>
          <p className="muted" style={{ fontSize: "0.86rem", margin: "0.35rem 0 0.75rem" }}>
            Pick custom dates or CSV format in options below.
          </p>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={downloading}
            onClick={(e) => {
              setFormat("csv");
              handleDownload(e);
            }}
          >
            {downloading ? "Preparing..." : "Prepare"}
          </button>
        </div>
      </div>

      <details style={{ marginBottom: "1rem" }}>
        <summary style={{ cursor: "pointer", fontWeight: 500, marginBottom: "0.75rem" }}>
          Custom date range &amp; options
        </summary>
      <form onSubmit={handleDownload} className="form-stack">
        <div className="form-three-col">
          <div className="field">
            <label htmlFor="export-preset">Date Range</label>
            <select
              id="export-preset"
              className="select-input"
              value={preset}
              onChange={(e) => handlePresetChange(e.target.value)}
            >
              <option value="this_month">This Month</option>
              <option value="last_month">Last Month</option>
              <option value="this_fy">This Financial Year (Apr–Mar)</option>
              <option value="custom">Custom</option>
            </select>
          </div>

          <div className="field">
            <label htmlFor="export-format">Format</label>
            <select
              id="export-format"
              className="select-input"
              value={format}
              onChange={(e) => setFormat(e.target.value)}
            >
              <option value="xlsx">Excel (.xlsx) — Recommended</option>
              <option value="csv">CSV (.csv)</option>
            </select>
          </div>

          <div className="field">
            <label htmlFor="export-status">Expenses to Include</label>
            <select
              id="export-status"
              className="select-input"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="CONFIRMED">Confirmed only (Recommended)</option>
              <option value="ALL">All statuses (incl. Unreviewed &amp; Validated)</option>
            </select>
          </div>
        </div>

        <div className="form-two-col">
          <div className="field">
            <label htmlFor="export-from">From Date</label>
            <input
              id="export-from"
              type="date"
              value={fromDate}
              onChange={(e) => {
                setPreset("custom");
                setFromDate(e.target.value);
              }}
              required
            />
          </div>

          <div className="field">
            <label htmlFor="export-to">To Date</label>
            <input
              id="export-to"
              type="date"
              value={toDate}
              onChange={(e) => {
                setPreset("custom");
                setToDate(e.target.value);
              }}
              required
            />
          </div>
        </div>

        {statusFilter === "CONFIRMED" && unreviewedExcluded > 0 && (
          <div className="alert alert-warning" role="status">
            <strong>Excluded from Confirmed export:</strong> {unreviewedExcluded}{" "}
            unreviewed {unreviewedExcluded === 1 ? "expense is" : "expenses are"} not included.
            {unconfirmedExcluded > unreviewedExcluded && (
              <span>
                {" "}
                ({unconfirmedExcluded - unreviewedExcluded} validated but unconfirmed{" "}
                {unconfirmedExcluded - unreviewedExcluded === 1 ? "item is" : "items are"} also
                excluded.)
              </span>
            )}
          </div>
        )}

        <div className="card" style={{ background: "#f9fafb", marginTop: "0.25rem" }}>
          <h3 style={{ marginTop: 0 }}>Export Preview</h3>
          {loadingPreview && !preview ? (
            <p className="muted">Calculating export preview...</p>
          ) : !preview ? (
            <p className="muted">Preview unavailable. Check your date range above.</p>
          ) : isEmpty ? (
            <p className="muted">
              No matching {statusFilter === "CONFIRMED" ? "confirmed " : ""}expenses found between{" "}
              <strong>{preview.period.from}</strong> and <strong>{preview.period.to}</strong>.
            </p>
          ) : (
            <div className="kpi-grid">
              <div className="kpi-card">
                <div className="kpi-label">Expenses Included</div>
                <div className="kpi-value">{preview.expenseCount}</div>
                <div className="kpi-sub">
                  {preview.period.from} to {preview.period.to} ({preview.statusFilter})
                </div>
              </div>

              {(preview.currencies || []).map((cur) => (
                <div key={cur.currency} className="kpi-card">
                  <div className="kpi-label">Totals ({cur.currency})</div>
                  <div className="kpi-value">
                    {cur.currency} {cur.totalSpend}
                  </div>
                  <div className="kpi-sub">
                    {cur.expenseCount} bill(s) · Tax {cur.currency} {cur.totalTax} · Taxable{" "}
                    {cur.currency} {cur.totalTaxableValue}
                  </div>
                </div>
              ))}

              <div className="kpi-card">
                <div className="kpi-label">GST Breakup Coverage</div>
                <div className="kpi-value">
                  GST breakup missing for {missingBreakupCount}
                </div>
                <div className="kpi-sub">
                  {missingBreakupCount > 0 && typeof onOpenMissingBreakup === "function" ? (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      style={{ marginTop: "0.35rem" }}
                      onClick={onOpenMissingBreakup}
                    >
                      Review missing GST breakup
                    </button>
                  ) : (
                    "All tax-bearing bills have GST breakup."
                  )}
                </div>
              </div>

              {readiness && (
                <div className="kpi-card">
                  <div className="kpi-label">Filing Readiness</div>
                  <div className="kpi-value">
                    {(readiness.missingGstinCount || 0) + (readiness.missingInvoiceNumberCount || 0)} warning(s)
                  </div>
                  <div className="kpi-sub">
                    Missing GSTIN: {readiness.missingGstinCount || 0} · Missing Inv No:{" "}
                    {readiness.missingInvoiceNumberCount || 0} · Missing HSN: {readiness.missingHsnCount || 0} · Credit
                    bills: {readiness.creditBillsCount || 0}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
          <button
            type="submit"
            className="btn btn-primary"
            disabled={downloading || loadingPreview || isEmpty || !preview}
          >
            {downloading
              ? "Generating export..."
              : `Download ${format === "xlsx" ? "Excel (.xlsx)" : "CSV (.csv)"}`}
          </button>

          {exportResult?.downloadUrl && !linkExpired && (
            <a
              href={exportResult.downloadUrl}
              download={exportResult.fileName}
              rel="noopener noreferrer"
              className="btn btn-secondary"
            >
              Download {exportResult.fileName} again (valid 15 min)
            </a>
          )}
        </div>
      </form>
      </details>

      {linkExpired && (
        <div className="alert alert-warning" role="status" style={{ marginTop: "1rem" }}>
          Your 15-minute presigned download link has expired. Click{" "}
          <strong>Download</strong> again to generate a fresh link.
        </div>
      )}

      <hr style={{ margin: "2rem 0", border: "none", borderTop: "1px solid #e5e7eb" }} />

      <div className="card" style={{ background: "#f8fafc" }}>
        <div className="section-header" style={{ marginBottom: "0.5rem" }}>
          <div>
            <h3 style={{ margin: 0 }}>Download CA Filing Pack (Excel + Bills ZIP)</h3>
            <p className="muted" style={{ margin: 0 }}>
              Bundles <code>01_CA_Workbook/CA_Pack_{packMonth}.xlsx</code>, renamed bills in{" "}
              <code>02_Purchase_Bills/</code> &amp; <code>03_Expense_Bills/</code>,{" "}
              <code>04_CSV_Tally_Import/Purchase_Register_GSTR2B.csv</code>, and <code>README_FOR_CA.txt</code>.
            </p>
          </div>
        </div>

        {packError && (
          <div className="alert alert-error" role="alert">
            {packError}
          </div>
        )}

        <form onSubmit={handleStartAccountantPack} className="form-stack">
          <div className="form-three-col">
            <div className="field">
              <label htmlFor="pack-month">Month</label>
              <input
                id="pack-month"
                type="month"
                value={packMonth}
                onChange={(e) => setPackMonth(e.target.value)}
                required
              />
            </div>

            <div className="field">
              <label htmlFor="pack-status">Expenses to Include</label>
              <select
                id="pack-status"
                className="select-input"
                value={packStatus}
                onChange={(e) => setPackStatus(e.target.value)}
              >
                <option value="CONFIRMED">Confirmed only (Recommended)</option>
                <option value="ALL">All statuses</option>
              </select>
            </div>

            <div className="field" style={{ justifyContent: "flex-end" }}>
              <label style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginTop: "1.4rem" }}>
                <input
                  type="checkbox"
                  checked={packIncludeImages}
                  onChange={(e) => setPackIncludeImages(e.target.checked)}
                />
                Include original receipt files
              </label>
            </div>
          </div>

          <div className="button-row">
            <button type="submit" className="btn btn-primary" disabled={packBusy}>
              {packBusy ? "Building Accountant Pack..." : "Build Accountant Pack (.zip)"}
            </button>
          </div>
        </form>

        {packJob && (
          <div style={{ marginTop: "1rem" }} aria-live="polite">
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.85rem", marginBottom: "0.25rem" }}>
              <span>
                Status: <strong>{packJob.status}</strong> — {packJob.step || "Working"}
              </span>
              <span>{packJob.progress ?? 0}%</span>
            </div>
            <progress
              max={100}
              value={packJob.progress ?? 0}
              aria-label="Accountant pack progress"
              style={{ width: "100%", height: "0.75rem" }}
            />

            {packJob.status === "FAILED" && (
              <div className="alert alert-error" role="alert" style={{ marginTop: "0.75rem" }}>
                <strong>Pack Failed ({packJob.errorCode || "ERROR"}):</strong>{" "}
                {PACK_ERROR_MEANINGS[packJob.errorCode] || "Unable to generate Accountant Pack."}
              </div>
            )}

            {packJob.status === "DONE" && packJob.downloadUrl && (
              <div className="alert alert-success" role="status" style={{ marginTop: "0.75rem" }}>
                <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
                  <a
                    href={packJob.downloadUrl}
                    download={packJob.resultFileName || "accountant_pack.zip"}
                    rel="noopener noreferrer"
                    className="btn btn-primary btn-sm"
                  >
                    Download {packJob.resultFileName || "Accountant Pack (.zip)"}
                  </a>
                  <span className="muted" style={{ margin: 0, fontSize: "0.82rem" }}>
                    Presigned download link expires in 15 minutes; generated ZIP files expire from S3 within 2 days.
                  </span>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
