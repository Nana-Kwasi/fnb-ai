import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";

function OpsCutoverPanel({ adminFetch }) {
  const [readiness, setReadiness] = useState(null);
  const [batch, setBatch] = useState(null);
  const [verifyResult, setVerifyResult] = useState(null);
  const [snapshotResult, setSnapshotResult] = useState(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(null);
  const [includePassed, setIncludePassed] = useState(true);
  const [batchError, setBatchError] = useState(null);

  async function loadReadiness() {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/deployment-readiness`);
      const data = await res.json();
      if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : res.statusText);
      setReadiness(data);
    } catch {
      setReadiness(null);
    }
  }

  async function loadBatch() {
    setLoading(true);
    setBatchError(null);
    try {
      const q = new URLSearchParams({ include_passed: String(includePassed) });
      const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/cutover-gate/batch?${q}`);
      const data = await res.json();
      if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : res.statusText);
      setBatch(data);
    } catch (e) {
      setBatch(null);
      setBatchError(e.message || "Failed to load batch gate");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadReadiness();
  }, []);

  useEffect(() => {
    loadBatch();
  }, [includePassed]);

  async function runWarehouseVerify() {
    setBusy("verify");
    setVerifyResult(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/warehouse-isolation/verify`, {
        method: "POST",
      });
      const data = await res.json();
      setVerifyResult({ ok: res.ok, data });
    } catch (e) {
      setVerifyResult({ ok: false, data: { detail: e.message } });
    } finally {
      setBusy(null);
    }
  }

  async function runKpiSnapshot() {
    setBusy("snapshot");
    setSnapshotResult(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/model-kpis/snapshot/run?window_days=30`, {
        method: "POST",
      });
      const data = await res.json();
      setSnapshotResult({ ok: res.ok, data });
    } catch (e) {
      setSnapshotResult({ ok: false, data: { detail: e.message } });
    } finally {
      setBusy(null);
    }
  }

  const rBool = (v) => (v ? "yes" : "no");

  return (
    <div className="p-8 max-w-6xl space-y-6">
      <div>
        <p className="text-slate-500 text-2xs tracking-wider uppercase mb-1">Ops / cutover</p>
        <p className="text-slate-400 text-xs">
          Batch cutover gate across visible banks, data-plane verification, and deployment flags.
        </p>
      </div>

      {readiness && (
        <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4">
          <p className="text-2xs text-slate-500 uppercase tracking-wider mb-3">Deployment readiness (config)</p>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-2 text-xs text-slate-300">
            <div>Environment: <span className="text-slate-200 font-mono">{readiness.environment || "—"}</span></div>
            <div>Prod hardening enforced: <span className="text-cyan-600">{rBool(readiness.enforce_production_hardening)}</span></div>
            <div>Prod hardening OK: <span className={readiness.production_hardening_ok ? "text-emerald-600" : "text-red-600"}>{rBool(readiness.production_hardening_ok)}</span></div>
            <div>Strict mapper: <span className="text-cyan-600">{rBool(readiness.strict_mapper_enforcement)}</span></div>
            <div>Strict training gov: <span className="text-cyan-600">{rBool(readiness.strict_training_governance)}</span></div>
            <div>Model fallback allowed: <span className="text-cyan-600">{rBool(readiness.allow_model_fallback)}</span></div>
            <div>Alert webhook: <span className="text-cyan-600">{rBool(readiness.alert_webhook_configured)}</span></div>
            <div>Paging webhook: <span className="text-cyan-600">{rBool(readiness.paging_webhook_configured)}</span></div>
            <div>Warehouse verify task: <span className="text-cyan-600">{rBool(readiness.warehouse_verification_enabled)}</span></div>
            <div>Training dir layout strict: <span className="text-cyan-600">{rBool(readiness.warehouse_require_local_training_layout)}</span></div>
            <div>Read replica DSN: <span className="text-cyan-600">{rBool(readiness.read_replica_configured)}</span></div>
            <div>Analytics warehouse: <span className="text-cyan-600">{rBool(readiness.analytics_warehouse_configured)}</span></div>
            <div>S3 data plane: <span className="text-cyan-600">{rBool(readiness.s3_data_plane_configured)}</span></div>
            <div>Calibration needs holdout: <span className="text-cyan-600">{rBool(readiness.calibration_activation_requires_validation)}</span></div>
            <div>Auto cutover: <span className="text-cyan-600">{rBool(readiness.auto_cutover_enabled)}</span></div>
            <div>Auto cutover dry-run: <span className="text-cyan-600">{rBool(readiness.auto_cutover_dry_run)}</span></div>
          </div>
          {(readiness.production_hardening_issues || []).length > 0 && (
            <ul className="mt-3 text-xs text-red-600 list-disc list-inside space-y-0.5">
              {readiness.production_hardening_issues.map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="flex flex-wrap gap-3 items-center">
        <label className="flex items-center gap-2 text-xs text-slate-400">
          <input
            type="checkbox"
            checked={includePassed}
            onChange={(e) => setIncludePassed(e.target.checked)}
          />
          Include passing rows
        </label>
        <button
          type="button"
          onClick={() => loadBatch()}
          disabled={loading}
          className="px-3 py-1.5 rounded border border-slate-600 text-xs uppercase text-slate-300 disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Refreshing…">Refresh gate</BusyLabel>
        </button>
        <button
          type="button"
          onClick={runWarehouseVerify}
          disabled={busy === "verify"}
          className="px-3 py-1.5 rounded border border-amber-500/50 text-xs uppercase text-amber-700 disabled:opacity-50"
        >
          {busy === "verify" ? "Verify…" : "Run warehouse isolation verify"}
        </button>
        <button
          type="button"
          onClick={runKpiSnapshot}
          disabled={busy === "snapshot"}
          className="px-3 py-1.5 rounded border border-cyan-500/50 text-xs uppercase text-cyan-700 disabled:opacity-50"
        >
          {busy === "snapshot" ? "Snapshot…" : "Run KPI snapshots (owner)"}
        </button>
      </div>

      {batchError && (
        <div className="rounded border border-red-500/50 bg-red-500/10 px-3 py-2 text-sm text-red-600">{batchError}</div>
      )}

      {verifyResult && (
        <div className={`rounded border px-3 py-2 text-xs ${verifyResult.ok ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700" : "border-red-500/50 bg-red-500/10 text-red-600"}`}>
          <strong>Warehouse verify:</strong>{" "}
          {verifyResult.ok
            ? `passed=${String(verifyResult.data?.passed)} errors=${(verifyResult.data?.errors || []).length}`
            : JSON.stringify(verifyResult.data?.detail || verifyResult.data)}
        </div>
      )}

      {snapshotResult && (
        <div className={`rounded border px-3 py-2 text-xs ${snapshotResult.ok ? "border-cyan-500/50 bg-cyan-500/10 text-cyan-700" : "border-red-500/50 bg-red-500/10 text-red-600"}`}>
          <strong>KPI snapshot run:</strong>{" "}
          {snapshotResult.ok
            ? `created=${snapshotResult.data?.created} stale_flagged=${snapshotResult.data?.stale_flagged ?? 0}`
            : JSON.stringify(snapshotResult.data?.detail || snapshotResult.data)}
        </div>
      )}

      {batch && (
        <div className="rounded-lg border border-slate-700 overflow-x-auto">
          <div className="px-4 py-2 border-b border-slate-700 text-2xs text-slate-500 uppercase tracking-wider">
            Batch cutover gate — pass {batch.pass_count} / fail {batch.fail_count} (scanned {batch.scanned})
          </div>
          <div className="max-h-[480px] overflow-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-800 text-slate-500">
                  <th className="p-2">Tenant</th>
                  <th className="p-2">Model</th>
                  <th className="p-2">Pass</th>
                  <th className="p-2">Blockers</th>
                </tr>
              </thead>
              <tbody>
                {batch.items?.length === 0 && (
                  <tr><td colSpan={4} className="p-4 text-slate-500">No rows (toggle “include passing” or check visibility).</td></tr>
                )}
                {batch.items?.map((row) => (
                  <tr key={`${row.tenant_id}-${row.model_type}`} className="border-b border-slate-800/80">
                    <td className="p-2 text-slate-300">{row.tenant_name || row.tenant_id.slice(0, 8)}</td>
                    <td className="p-2 font-mono text-slate-400">{row.model_type}</td>
                    <td className="p-2">{row.pass_gate ? <span className="text-emerald-600">yes</span> : <span className="text-red-600">no</span>}</td>
                    <td className="p-2 text-amber-700/90">{(row.blockers || []).join("; ") || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}


export default OpsCutoverPanel;
