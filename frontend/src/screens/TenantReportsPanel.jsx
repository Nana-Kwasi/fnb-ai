import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";

function TenantReportsPanel({
  adminFetch,
  platformTenantId,
  platformTenantName,
  canManagePresets = false,
}) {
  const today = new Date();
  const defaultFrom = new Date(today.getTime() - 30 * 24 * 60 * 60 * 1000);
  const [fromDate, setFromDate] = useState(defaultFrom.toISOString().slice(0, 10));
  const [toDate, setToDate] = useState(today.toISOString().slice(0, 10));
  const [decisionFilter, setDecisionFilter] = useState("ALL");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [report, setReport] = useState(null);
  const [jobId, setJobId] = useState(null);
  const [jobStatus, setJobStatus] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyPage, setHistoryPage] = useState(1);
  const [historyPageSize] = useState(12);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyStatusFilter, setHistoryStatusFilter] = useState("ALL");
  const [historyFromDate, setHistoryFromDate] = useState("");
  const [historyToDate, setHistoryToDate] = useState("");
  const [historyAutoRefresh, setHistoryAutoRefresh] = useState(true);
  const [historySortBy, setHistorySortBy] = useState("created_at");
  const [historySortDir, setHistorySortDir] = useState("desc");
  const [historyTypeFilter, setHistoryTypeFilter] = useState("ALL");
  const [historyJumpPage, setHistoryJumpPage] = useState("1");
  const [presetName, setPresetName] = useState("");
  const [presets, setPresets] = useState([]);
  const [editingPresetId, setEditingPresetId] = useState(null);
  const [auditItems, setAuditItems] = useState([]);
  const [auditLoading, setAuditLoading] = useState(false);
  const [auditEventType, setAuditEventType] = useState("ALL");
  const [selectedAudit, setSelectedAudit] = useState(null);
  const [auditJsonCopied, setAuditJsonCopied] = useState(false);
  const [exportJobId, setExportJobId] = useState(null);
  const [exportJob, setExportJob] = useState(null);
  const [exportLoading, setExportLoading] = useState(false);

  const normalizeError = (val, fallback) => {
    if (!val) return fallback;
    if (typeof val === "string") return val;
    if (Array.isArray(val)) {
      const items = val
        .map((x) => {
          if (typeof x === "string") return x;
          if (x && typeof x === "object") {
            const loc = Array.isArray(x.loc) ? x.loc.join(".") : null;
            if (typeof x.msg === "string" && loc) return `${loc}: ${x.msg}`;
            if (typeof x.msg === "string") return x.msg;
          }
          return null;
        })
        .filter(Boolean);
      return items.length ? items.join(" | ") : fallback;
    }
    if (typeof val === "object") {
      if (typeof val.detail === "string") return val.detail;
      if (Array.isArray(val.detail)) return normalizeError(val.detail, fallback);
      if (typeof val.message === "string") return val.message;
    }
    return fallback;
  };

  async function generate() {
    if (!platformTenantId) return;
    setLoading(true);
    setError(null);
    try {
      const from = new Date(`${fromDate}T00:00:00`);
      const to = new Date(`${toDate}T23:59:59`);
      if (Number.isNaN(from.getTime()) || Number.isNaN(to.getTime()) || from > to) {
        throw new Error("Invalid date range. Ensure From <= To.");
      }
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/jobs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tenant_id: platformTenantId,
          from_date: fromDate,
          to_date: toDate,
          decision_filter: decisionFilter,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to create report job"));
      setJobId(data.job_id);
      setJobStatus(data.status);
      setReport(null);
      loadHistory();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to generate report"));
    } finally {
      setLoading(false);
    }
  }

  function downloadPdf() {
    signAndOpen("pdf");
  }

  function downloadExcel() {
    signAndOpen("xlsx");
  }

  async function signAndOpen(fmt) {
    if (!jobId || !report) return;
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/reports/jobs/${encodeURIComponent(jobId)}/sign-download?format=${fmt}`,
        { method: "POST" },
      );
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to sign download URL"));
      const url = String(data.url || "");
      if (!url) throw new Error("Signed URL missing");
      window.open(`${API_BASE}${url}`, "_blank");
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to download"));
    }
  }

  async function loadHistory() {
    if (!platformTenantId) {
      setHistory([]);
      setHistoryTotal(0);
      return;
    }
    setHistoryLoading(true);
    try {
      const q = new URLSearchParams();
      q.set("tenant_id", platformTenantId);
      q.set("page", String(historyPage));
      q.set("page_size", String(historyPageSize));
      if (historyStatusFilter !== "ALL") q.set("status", historyStatusFilter.toLowerCase());
      if (historyTypeFilter === "EXPORTS") q.set("kind", "tenant_export");
      if (historyTypeFilter === "REPORTS") q.set("kind", "report");
      if (historyFromDate) q.set("from_date", historyFromDate);
      if (historyToDate) q.set("to_date", historyToDate);
      q.set("sort_by", historySortBy);
      q.set("sort_dir", historySortDir);
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/reports/jobs?${q.toString()}`,
      );
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to load report history"));
      setHistory(Array.isArray(data.items) ? data.items : []);
      setHistoryTotal(Number(data.total || 0));
      setHistoryJumpPage(String(Number(data.page || historyPage)));
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to load report history"));
    } finally {
      setHistoryLoading(false);
    }
  }

  async function createComplianceExportJob() {
    if (!platformTenantId) return;
    setExportLoading(true);
    setError(null);
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/compliance/tenant-export/jobs?tenant_id=${encodeURIComponent(platformTenantId)}`,
        { method: "POST" },
      );
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to create export job"));
      setExportJobId(data.job_id);
      setExportJob(data);
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to create export job"));
    } finally {
      setExportLoading(false);
    }
  }

  async function signAndOpenComplianceExport() {
    if (!exportJobId) return;
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/compliance/tenant-export/jobs/${encodeURIComponent(exportJobId)}/sign-download`,
        { method: "POST" },
      );
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to sign export download"));
      const url = String(data.url || "");
      if (!url) throw new Error("Signed URL missing");
      window.open(`${API_BASE}${url}`, "_blank");
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to download export"));
    }
  }

  async function loadPresets() {
    if (!platformTenantId) {
      setPresets([]);
      return;
    }
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/reports/presets?tenant_id=${encodeURIComponent(platformTenantId)}`,
      );
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to load presets"));
      setPresets(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to load presets"));
    }
  }

  async function loadAudit() {
    if (!platformTenantId) {
      setAuditItems([]);
      return;
    }
    setAuditLoading(true);
    try {
      const q = new URLSearchParams();
      q.set("tenant_id", platformTenantId);
      q.set("limit", "40");
      if (auditEventType !== "ALL") q.set("event_type", auditEventType);
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/audit?${q.toString()}`);
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to load report audit timeline"));
      setAuditItems(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to load report audit timeline"));
    } finally {
      setAuditLoading(false);
    }
  }

  async function savePreset() {
    if (!platformTenantId || !presetName.trim()) return;
    try {
      const targetUrl = editingPresetId
        ? `${API_BASE}/api/v1/admin/reports/presets/${encodeURIComponent(editingPresetId)}`
        : `${API_BASE}/api/v1/admin/reports/presets?tenant_id=${encodeURIComponent(platformTenantId)}`;
      const res = await adminFetch(
        targetUrl,
        {
          method: editingPresetId ? "PUT" : "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: presetName.trim(),
            decision_filter: decisionFilter,
            from_date: fromDate,
            to_date: toDate,
            sort_by: historySortBy,
            sort_dir: historySortDir,
          }),
        },
      );
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to save/update preset"));
      setPresetName("");
      setEditingPresetId(null);
      loadPresets();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to save/update preset"));
    }
  }

  function applyPreset(p) {
    setDecisionFilter(p.decision_filter || "ALL");
    setFromDate(p.from_date || fromDate);
    setToDate(p.to_date || toDate);
    setHistorySortBy(p.sort_by || "created_at");
    setHistorySortDir(p.sort_dir || "desc");
    setHistoryPage(1);
  }

  async function deletePreset(presetId) {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/presets/${encodeURIComponent(presetId)}`, {
        method: "DELETE",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to delete preset"));
      loadPresets();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to delete preset"));
    }
  }

  async function duplicatePreset(presetId) {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/presets/${encodeURIComponent(presetId)}/duplicate`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to duplicate preset"));
      loadPresets();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to duplicate preset"));
    }
  }

  function editPreset(p) {
    setEditingPresetId(p.preset_id);
    setPresetName(p.name || "");
    setDecisionFilter(p.decision_filter || "ALL");
    setFromDate(p.from_date || fromDate);
    setToDate(p.to_date || toDate);
    setHistorySortBy(p.sort_by || "created_at");
    setHistorySortDir(p.sort_dir || "desc");
  }

  async function runPresetNow(presetId) {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/presets/${encodeURIComponent(presetId)}/run`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to run preset"));
      setJobId(data.job_id);
      setJobStatus(data.status);
      setReport(null);
      setHistoryPage(1);
      loadHistory();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to run preset"));
    }
  }

  function jumpFromAudit(a) {
    const data = a?.event_data || {};
    const jobIdFromAudit = data.job_id || null;
    const presetIdFromAudit = data.source_preset_id || a?.entity_id || null;
    if (jobIdFromAudit) {
      setJobId(String(jobIdFromAudit));
      setJobStatus("queued");
      setHistoryPage(1);
      loadHistory();
      return;
    }
    if (presetIdFromAudit) {
      const p = presets.find((x) => x.preset_id === String(presetIdFromAudit));
      if (p) {
        applyPreset(p);
      }
    }
  }

  async function copyAuditJson(a) {
    try {
      const text = JSON.stringify(a?.event_data || {}, null, 2);
      await navigator.clipboard.writeText(text);
      setAuditJsonCopied(true);
      setTimeout(() => setAuditJsonCopied(false), 1200);
    } catch {
      setError("Failed to copy JSON");
    }
  }

  function downloadAuditPdf(a) {
    if (!platformTenantId || !a?.id) return;
    adminFetch(
      `${API_BASE}/api/v1/admin/reports/audit/${encodeURIComponent(a.id)}/pdf?tenant_id=${encodeURIComponent(platformTenantId)}`,
    )
      .then(async (res) => {
        if (!res.ok) {
          let msg = "Failed to download PDF";
          try {
            const j = await res.json();
            msg = normalizeError(j?.detail ?? j, msg);
          } catch {
            // ignore
          }
          throw new Error(msg);
        }
        return res.blob();
      })
      .then((blob) => {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `audit-${String(a.id)}.pdf`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
      })
      .catch((err) => {
        setError(normalizeError(err?.message || err, "Failed to download PDF"));
      });
  }


  async function cancelJob(targetJobId) {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/jobs/${encodeURIComponent(targetJobId)}/cancel`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to cancel report job"));
      if (jobId === targetJobId) setJobStatus(data.status || "cancelled");
      loadHistory();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to cancel report job"));
    }
  }

  async function retryJob(targetJobId) {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/jobs/${encodeURIComponent(targetJobId)}/retry`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to retry report job"));
      setJobId(data.job_id);
      setJobStatus(data.status);
      setReport(null);
      setHistoryPage(1);
      loadHistory();
    } catch (err) {
      setError(normalizeError(err?.message || err, "Failed to retry report job"));
    }
  }

  useEffect(() => {
    if (!jobId) return;
    let live = true;
    const tick = async () => {
      try {
        const res = await adminFetch(`${API_BASE}/api/v1/admin/reports/jobs/${encodeURIComponent(jobId)}`);
        const data = await res.json();
        if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to read report job"));
        if (!live) return;
        setJobStatus(data.status);
        if (data.status === "done") {
          setReport({
            generated_at: data.finished_at || data.created_at,
            tenant_id: data.tenant_id,
            tenant_name: platformTenantName || null,
            period: data.filters || {},
            summary: data.summary || {},
          });
        } else if (data.status === "failed") {
          setError(data.error || "Report job failed");
        }
      } catch (err) {
        if (live) setError(normalizeError(err?.message || err, "Failed to poll job"));
      }
    };
    tick();
    const id = setInterval(tick, 2500);
    return () => {
      live = false;
      clearInterval(id);
    };
  }, [jobId]);

  useEffect(() => {
    if (!exportJobId) return;
    let live = true;
    const tick = async () => {
      try {
        const res = await adminFetch(
          `${API_BASE}/api/v1/admin/compliance/tenant-export/jobs/${encodeURIComponent(exportJobId)}`,
        );
        const data = await res.json();
        if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to read export job"));
        if (!live) return;
        setExportJob(data);
        if (data.status === "failed") setError(data.error || "Export job failed");
      } catch (err) {
        if (live) setError(normalizeError(err?.message || err, "Failed to poll export job"));
      }
    };
    tick();
    const id = setInterval(tick, 2500);
    return () => {
      live = false;
      clearInterval(id);
    };
  }, [exportJobId]);

  useEffect(() => {
    loadHistory();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platformTenantId, historyPage, historyStatusFilter, historyFromDate, historyToDate, historySortBy, historySortDir, historyTypeFilter]);

  useEffect(() => {
    loadPresets();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platformTenantId]);

  useEffect(() => {
    loadAudit();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platformTenantId, auditEventType]);

  useEffect(() => {
    if (!historyAutoRefresh || !platformTenantId) return;
    const id = setInterval(() => {
      loadHistory();
      loadAudit();
    }, 5000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    historyAutoRefresh,
    platformTenantId,
    historyPage,
    historyStatusFilter,
    historyFromDate,
    historyToDate,
    historySortBy,
    historySortDir,
    historyTypeFilter,
  ]);

  const historyMaxPage = Math.max(1, Math.ceil(historyTotal / historyPageSize));

  function submitJumpPage() {
    const n = Number(historyJumpPage);
    if (!Number.isInteger(n) || n < 1) return;
    setHistoryPage(Math.min(historyMaxPage, n));
  }

  return (
    <div className="p-8 space-y-5">
      <div className="flex items-center justify-between gap-3">
        <div>
          <p className="text-slate-400 text-2xs tracking-wider uppercase">Reports</p>
          <h2 className="text-slate-100 text-xl font-semibold mt-1">{platformTenantName || "Selected bank"} report builder</h2>
          <p className="text-xs text-slate-500 mt-1">Generate and export tenant report data for compliance or management updates.</p>
        </div>
      </div>
      {!platformTenantId && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs text-amber-700/90">
          Select a bank at login to generate report data.
        </div>
      )}
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 flex flex-wrap items-end gap-3">
        <div>
          <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">From</label>
          <input
            type="date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200"
          />
        </div>
        <div>
          <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">To</label>
          <input
            type="date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200"
          />
        </div>
        <div>
          <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">Decision filter</label>
          <select
            value={decisionFilter}
            onChange={(e) => setDecisionFilter(e.target.value)}
            className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200"
          >
            <option value="ALL">ALL</option>
            <option value="APPROVE">APPROVE</option>
            <option value="LIMITED_APPROVAL">LIMITED_APPROVAL</option>
            <option value="REQUEST_OTP">REQUEST_OTP</option>
            <option value="SOFT_DECLINE">SOFT_DECLINE</option>
            <option value="BLOCK">BLOCK</option>
          </select>
        </div>
        <button
          type="button"
          onClick={generate}
          disabled={loading || !platformTenantId}
          className="px-4 py-2 rounded border border-cyan-400/70 text-cyan-700 text-xs uppercase tracking-wider disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Generating…">Generate report</BusyLabel>
        </button>
        <button
          type="button"
          onClick={downloadPdf}
          disabled={!report}
          className="px-4 py-2 rounded border border-slate-700 text-slate-200 text-xs uppercase tracking-wider disabled:opacity-50"
        >
          Download PDF
        </button>
        <button
          type="button"
          onClick={downloadExcel}
          disabled={!report}
          className="px-4 py-2 rounded border border-slate-700 text-slate-200 text-xs uppercase tracking-wider disabled:opacity-50"
        >
          Download Excel
        </button>
      </div>
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-2xs uppercase tracking-wider text-slate-500">Compliance export</p>
            <p className="text-xs text-slate-400 mt-1">Generate tenant export snapshot (async job) and download signed artifact.</p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={createComplianceExportJob}
              disabled={exportLoading || !platformTenantId}
              className="px-3 py-1.5 rounded border border-cyan-500/70 text-cyan-700 text-2xs uppercase tracking-wider disabled:opacity-50"
            >
              <BusyLabel busy={exportLoading} busyText="Starting…">Start export</BusyLabel>
            </button>
            <button
              type="button"
              onClick={signAndOpenComplianceExport}
              disabled={!exportJobId || exportJob?.status !== "done"}
              className="px-3 py-1.5 rounded border border-slate-700 text-slate-200 text-2xs uppercase tracking-wider disabled:opacity-50"
            >
              Download export
            </button>
          </div>
        </div>
        <div className="mt-3 text-xs text-slate-400">
          Job: <span className="text-slate-300">{exportJobId ? `${String(exportJobId).slice(0, 8)}...` : "-"}</span>
          {" · "}Status: <span className="text-slate-300">{exportJob?.status || "-"}</span>
          {exportJob?.error ? <span className="text-rose-600"> · {exportJob.error}</span> : null}
        </div>
      </div>
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <div className="flex items-center justify-between gap-2 mb-3">
          <p className="text-2xs uppercase tracking-wider text-slate-500">Audit timeline</p>
          <div className="flex items-center gap-2">
            <select
              value={auditEventType}
              onChange={(e) => setAuditEventType(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
            >
              <option value="ALL">ALL</option>
              <option value="REPORT_PRESET_CREATED">PRESET_CREATED</option>
              <option value="REPORT_PRESET_UPDATED">PRESET_UPDATED</option>
              <option value="REPORT_PRESET_DELETED">PRESET_DELETED</option>
              <option value="REPORT_PRESET_DUPLICATED">PRESET_DUPLICATED</option>
              <option value="REPORT_PRESET_RUN">PRESET_RUN</option>
              <option value="REPORT_JOB_COMPLETE">JOB_COMPLETE</option>
              <option value="REPORT_JOB_FAILED">JOB_FAILED</option>
            </select>
            <button
              type="button"
              onClick={loadAudit}
              className="px-3 py-1.5 rounded border border-slate-700 text-2xs uppercase tracking-wider text-slate-300"
            >
              Refresh
            </button>
          </div>
        </div>
        {auditLoading ? (
          <p className="text-xs text-slate-500">Loading audit...</p>
        ) : auditItems.length ? (
          <div className="space-y-2 max-h-72 overflow-auto pr-1">
            {auditItems.map((a) => (
              <div key={a.id} className="rounded border border-slate-800 bg-slate-950/40 px-3 py-2">
                <div className="flex items-center justify-between gap-2 text-xs">
                  <span className="text-cyan-600">{a.event_type}</span>
                  <span className="text-slate-500">{a.created_at ? new Date(a.created_at).toLocaleString() : ""}</span>
                </div>
                <div className="mt-1 text-xs text-slate-400">
                  actor: <span className="text-slate-300">{a.actor_id || "-"}</span>
                  {a.entity_id ? (
                    <>
                      {" | "}entity: <span className="text-slate-300">{String(a.entity_id).slice(0, 8)}...</span>
                    </>
                  ) : null}
                </div>
                <div className="mt-2 flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setSelectedAudit(a)}
                    className="px-2 py-1 rounded border border-slate-700 text-2xs uppercase text-slate-300"
                  >
                    Details
                  </button>
                  <button
                    type="button"
                    onClick={() => jumpFromAudit(a)}
                    className="px-2 py-1 rounded border border-cyan-500/50 text-2xs uppercase text-cyan-600"
                  >
                    Jump
                  </button>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-xs text-slate-500">No audit events yet.</p>
        )}
      </div>
      {selectedAudit && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog">
          <div className="w-full max-w-3xl rounded-2xl border border-slate-700 bg-slate-950 p-5 shadow-2xl">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-2xs uppercase tracking-wider text-slate-500">Audit details</p>
                <h3 className="text-slate-100 text-sm font-semibold mt-1">{selectedAudit.event_type}</h3>
              </div>
              <button
                type="button"
                onClick={() => setSelectedAudit(null)}
                className="px-3 py-1.5 rounded border border-slate-700 text-xs text-slate-300"
              >
                Close
              </button>
            </div>
            <div className="mt-3 text-xs text-slate-400">
              <span>actor: </span>
              <span className="text-slate-200">{selectedAudit.actor_id || "-"}</span>
              <span className="mx-2">|</span>
              <span>time: </span>
              <span className="text-slate-200">
                {selectedAudit.created_at ? new Date(selectedAudit.created_at).toLocaleString() : "-"}
              </span>
            </div>
            <div className="mt-4">
              <p className="text-2xs uppercase tracking-wider text-slate-500 mb-2">Event data JSON</p>
              <pre className="max-h-80 overflow-auto rounded border border-slate-800 bg-slate-900/60 p-3 text-xs text-slate-200">
                {JSON.stringify(selectedAudit.event_data || {}, null, 2)}
              </pre>
            </div>
            <div className="mt-4 flex items-center gap-2">
              <button
                type="button"
                onClick={() => copyAuditJson(selectedAudit)}
                className="px-3 py-1.5 rounded border border-slate-700 text-xs text-slate-300"
              >
                {auditJsonCopied ? "Copied" : "Copy JSON"}
              </button>
              <button
                type="button"
                onClick={() => downloadAuditPdf(selectedAudit)}
                className="px-3 py-1.5 rounded border border-emerald-500/50 text-xs text-emerald-600"
              >
                Download PDF
              </button>
              <button
                type="button"
                onClick={() => jumpFromAudit(selectedAudit)}
                className="px-3 py-1.5 rounded border border-cyan-500/50 text-xs text-cyan-600"
              >
                Jump to related item
              </button>
            </div>
          </div>
        </div>
      )}
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <div className="flex flex-wrap items-end gap-2">
          {canManagePresets && (
            <>
              <div>
                <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">Preset name</label>
                <input
                  value={presetName}
                  onChange={(e) => setPresetName(e.target.value)}
                  placeholder="e.g. Monthly board report"
                  className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200"
                />
              </div>
              <button
                type="button"
                onClick={savePreset}
                disabled={!platformTenantId || !presetName.trim()}
                className="px-4 py-2 rounded border border-emerald-500/50 text-emerald-600 text-xs uppercase tracking-wider disabled:opacity-50"
              >
                {editingPresetId ? "Update preset" : "Save preset"}
              </button>
              {editingPresetId && (
                <button
                  type="button"
                  onClick={() => {
                    setEditingPresetId(null);
                    setPresetName("");
                  }}
                  className="px-4 py-2 rounded border border-slate-700 text-slate-300 text-xs uppercase tracking-wider"
                >
                  Cancel edit
                </button>
              )}
            </>
          )}
        </div>
        {!canManagePresets && (
          <p className="text-xs text-slate-500">Viewer mode: you can apply and run presets, but cannot modify them.</p>
        )}
        <div className="mt-3 space-y-2">
          {presets.length ? (
            presets.map((p) => (
              <div
                key={p.preset_id}
                className="rounded border border-slate-800 bg-slate-950/40 px-3 py-2 flex flex-wrap items-center justify-between gap-2"
              >
                <div className="text-xs text-slate-300">
                  <span className="font-semibold">{p.name}</span>
                  <span className="text-slate-500 ml-2">
                    {p.from_date} to {p.to_date} | {p.decision_filter} | {p.sort_by}:{p.sort_dir}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => runPresetNow(p.preset_id)}
                    className="px-2 py-1 rounded border border-emerald-500/50 text-emerald-600 text-2xs uppercase"
                  >
                    Run now
                  </button>
                  <button
                    type="button"
                    onClick={() => applyPreset(p)}
                    className="px-2 py-1 rounded border border-cyan-500/50 text-cyan-600 text-2xs uppercase"
                  >
                    Apply
                  </button>
                  {canManagePresets && (
                    <>
                      <button
                        type="button"
                        onClick={() => editPreset(p)}
                        className="px-2 py-1 rounded border border-violet-500/50 text-violet-600 text-2xs uppercase"
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() => duplicatePreset(p.preset_id)}
                        className="px-2 py-1 rounded border border-blue-500/50 text-blue-600 text-2xs uppercase"
                      >
                        Duplicate
                      </button>
                      <button
                        type="button"
                        onClick={() => deletePreset(p.preset_id)}
                        className="px-2 py-1 rounded border border-red-500/50 text-red-600 text-2xs uppercase"
                      >
                        Delete
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))
          ) : (
            <p className="text-xs text-slate-500">No presets yet.</p>
          )}
        </div>
      </div>
      {jobStatus && (
        <div className="text-xs text-slate-400">
          Report job status: <span className="text-slate-200">{jobStatus}</span> {jobId ? `(${jobId.slice(0, 8)}...)` : ""}
        </div>
      )}
      {error && <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm text-red-600">{error}</div>}

      {report && (
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <p className="text-2xs uppercase tracking-wider text-slate-500">Transactions</p>
              <p className="text-2xl font-semibold text-slate-100 mt-2">{report.summary.total_transactions}</p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <p className="text-2xs uppercase tracking-wider text-slate-500">Total amount</p>
              <p className="text-2xl font-semibold text-slate-100 mt-2">{report.summary.total_amount.toLocaleString()}</p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <p className="text-2xs uppercase tracking-wider text-slate-500">Open alerts</p>
              <p className="text-2xl font-semibold text-amber-700 mt-2">{report.summary.open_alerts}</p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
              <p className="text-2xs uppercase tracking-wider text-slate-500">Avg fraud score</p>
              <p className="text-2xl font-semibold text-cyan-700 mt-2">{report.summary.avg_fraud_score}</p>
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500 mb-2">Decision counts</p>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
              {Object.entries(report.summary.decision_counts || {}).map(([k, v]) => (
                <div key={k} className="rounded border border-slate-800 bg-slate-950/50 px-3 py-2 text-sm">
                  <div className="text-slate-400 text-2xs uppercase">{k}</div>
                  <div className="text-slate-200 font-semibold">{v}</div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <div className="flex items-center justify-between gap-2 mb-3">
          <p className="text-2xs uppercase tracking-wider text-slate-500">Report job history</p>
          <div className="flex items-center gap-2">
            <label className="flex items-center gap-1 text-2xs uppercase tracking-wider text-slate-400">
              <input
                type="checkbox"
                checked={historyAutoRefresh}
                onChange={(e) => setHistoryAutoRefresh(Boolean(e.target.checked))}
              />
              Auto refresh
            </label>
            <button
              type="button"
              onClick={loadHistory}
              className="px-3 py-1.5 rounded border border-slate-700 text-2xs uppercase tracking-wider text-slate-300"
            >
              Refresh
            </button>
          </div>
        </div>
        <div className="mb-3 flex flex-wrap items-end gap-2">
          <div>
            <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">Type</label>
            <div className="inline-flex rounded border border-slate-700 overflow-hidden">
              {["ALL", "REPORTS", "EXPORTS"].map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => {
                    setHistoryPage(1);
                    setHistoryTypeFilter(t);
                  }}
                  className={`px-2.5 py-1.5 text-2xs uppercase tracking-wider ${
                    historyTypeFilter === t ? "bg-slate-800 text-slate-100" : "bg-slate-950 text-slate-400"
                  }`}
                >
                  {t}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">Status</label>
            <select
              value={historyStatusFilter}
              onChange={(e) => {
                setHistoryPage(1);
                setHistoryStatusFilter(e.target.value);
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
            >
              <option value="ALL">ALL</option>
              <option value="QUEUED">QUEUED</option>
              <option value="RUNNING">RUNNING</option>
              <option value="DONE">DONE</option>
              <option value="FAILED">FAILED</option>
              <option value="CANCELLED">CANCELLED</option>
            </select>
          </div>
          <div>
            <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">From</label>
            <input
              type="date"
              value={historyFromDate}
              onChange={(e) => {
                setHistoryPage(1);
                setHistoryFromDate(e.target.value);
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
            />
          </div>
          <div>
            <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">To</label>
            <input
              type="date"
              value={historyToDate}
              onChange={(e) => {
                setHistoryPage(1);
                setHistoryToDate(e.target.value);
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
            />
          </div>
          <div>
            <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">Sort by</label>
            <select
              value={historySortBy}
              onChange={(e) => {
                setHistoryPage(1);
                setHistorySortBy(e.target.value);
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
            >
              <option value="created_at">Created</option>
              <option value="finished_at">Finished</option>
              <option value="status">Status</option>
            </select>
          </div>
          <div>
            <label className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">Direction</label>
            <select
              value={historySortDir}
              onChange={(e) => {
                setHistoryPage(1);
                setHistorySortDir(e.target.value);
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
            >
              <option value="desc">DESC</option>
              <option value="asc">ASC</option>
            </select>
          </div>
        </div>
        {historyLoading ? (
          <p className="text-xs text-slate-500">Loading history...</p>
        ) : history.length ? (
          <div className="space-y-2">
            {history.map((h) => (
              (() => {
                const isExport = String(h?.filters?.kind || "") === "tenant_export";
                return (
              <div
                key={h.job_id}
                className="rounded border border-slate-800 bg-slate-950/40 px-3 py-2 flex flex-wrap items-center justify-between gap-2"
              >
                <div className="text-xs text-slate-300">
                  <span className="font-mono text-slate-400">{String(h.job_id).slice(0, 8)}...</span>
                  {"  "}
                  <span className="text-xs px-1.5 py-0.5 rounded border border-slate-700 text-slate-300">
                    {isExport ? "EXPORT" : "REPORT"}
                  </span>
                  {"  "}
                  <span className="uppercase">{h.status}</span>
                  {"  "}
                  <span className="text-slate-500">{h.created_at ? new Date(h.created_at).toLocaleString() : ""}</span>
                </div>
                <div className="flex items-center gap-2">
                  {(h.status === "queued" || h.status === "running") && !isExport && (
                    <button
                      type="button"
                      onClick={() => cancelJob(h.job_id)}
                      className="px-2 py-1 rounded border border-amber-500/50 text-amber-600 text-2xs uppercase"
                    >
                      Cancel
                    </button>
                  )}
                  {(h.status === "failed" || h.status === "cancelled") && !isExport && (
                    <button
                      type="button"
                      onClick={() => retryJob(h.job_id)}
                      className="px-2 py-1 rounded border border-cyan-500/50 text-cyan-600 text-2xs uppercase"
                    >
                      Retry
                    </button>
                  )}
                  {isExport && h.status === "done" && (
                    <button
                      type="button"
                      onClick={async () => {
                        try {
                          const res = await adminFetch(
                            `${API_BASE}/api/v1/admin/compliance/tenant-export/jobs/${encodeURIComponent(h.job_id)}/sign-download`,
                            { method: "POST" },
                          );
                          const data = await res.json();
                          if (!res.ok) throw new Error(normalizeError(data?.detail ?? data, "Failed to sign export download"));
                          const url = String(data.url || "");
                          if (!url) throw new Error("Signed URL missing");
                          window.open(`${API_BASE}${url}`, "_blank");
                        } catch (err) {
                          setError(normalizeError(err?.message || err, "Failed to download export"));
                        }
                      }}
                      className="px-2 py-1 rounded border border-emerald-500/50 text-emerald-600 text-2xs uppercase"
                    >
                      Download
                    </button>
                  )}
                </div>
              </div>
                );
              })()
            ))}
          </div>
        ) : (
          <p className="text-xs text-slate-500">No report/export jobs yet.</p>
        )}
        <div className="mt-3 flex items-center justify-between text-xs text-slate-400">
          <span>
            Page {historyPage} of {historyMaxPage} ({historyTotal} report/export jobs)
          </span>
          <div className="flex items-center gap-2">
            <input
              type="number"
              min={1}
              max={historyMaxPage}
              value={historyJumpPage}
              onChange={(e) => setHistoryJumpPage(e.target.value)}
              className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1"
            />
            <button
              type="button"
              onClick={submitJumpPage}
              className="px-2 py-1 rounded border border-slate-700"
            >
              Go
            </button>
            <button
              type="button"
              onClick={() => setHistoryPage((p) => Math.max(1, p - 1))}
              disabled={historyPage <= 1}
              className="px-2 py-1 rounded border border-slate-700 disabled:opacity-40"
            >
              Prev
            </button>
            <button
              type="button"
              onClick={() =>
                setHistoryPage((p) => {
                  return Math.min(historyMaxPage, p + 1);
                })
              }
              disabled={historyPage >= historyMaxPage}
              className="px-2 py-1 rounded border border-slate-700 disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}


export default TenantReportsPanel;
