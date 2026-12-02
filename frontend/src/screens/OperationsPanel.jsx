import { useState, useEffect } from "react";
import { API_BASE } from "../config";

/** Deployment readiness and model-KPI snapshots for First National Bank's platform. */
function OperationsPanel({ adminFetch }) {
  const [readiness, setReadiness] = useState(null);
  const [snapshotResult, setSnapshotResult] = useState(null);
  const [busy, setBusy] = useState(false);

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

  useEffect(() => {
    loadReadiness();
  }, []);

  async function runKpiSnapshot() {
    setBusy(true);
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
      setBusy(false);
    }
  }

  const rBool = (v) => (v ? "yes" : "no");

  return (
    <div className="p-8 max-w-6xl space-y-6">
      <div>
        <p className="text-slate-500 text-2xs tracking-wider uppercase mb-1">Operations</p>
        <p className="text-slate-400 text-xs">Deployment readiness and model quality snapshots.</p>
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
            <div>Starter model fallback allowed: <span className="text-cyan-600">{rBool(readiness.allow_model_fallback)}</span></div>
            <div>Alert webhook: <span className="text-cyan-600">{rBool(readiness.alert_webhook_configured)}</span></div>
            <div>Paging webhook: <span className="text-cyan-600">{rBool(readiness.paging_webhook_configured)}</span></div>
            <div>Read replica DSN: <span className="text-cyan-600">{rBool(readiness.read_replica_configured)}</span></div>
            <div>Analytics warehouse: <span className="text-cyan-600">{rBool(readiness.analytics_warehouse_configured)}</span></div>
            <div>S3 data plane: <span className="text-cyan-600">{rBool(readiness.s3_data_plane_configured)}</span></div>
            <div>Calibration needs holdout: <span className="text-cyan-600">{rBool(readiness.calibration_activation_requires_validation)}</span></div>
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

      <button
        type="button"
        onClick={runKpiSnapshot}
        disabled={busy}
        className="px-3 py-1.5 rounded border border-cyan-500/50 text-xs uppercase text-cyan-700 disabled:opacity-50"
      >
        {busy ? "Snapshot…" : "Run KPI snapshot now"}
      </button>

      {snapshotResult && (
        <div className={`rounded border px-3 py-2 text-xs ${snapshotResult.ok ? "border-cyan-500/50 bg-cyan-500/10 text-cyan-700" : "border-red-500/50 bg-red-500/10 text-red-600"}`}>
          <strong>KPI snapshot run:</strong>{" "}
          {snapshotResult.ok
            ? `created=${snapshotResult.data?.created} stale_flagged=${snapshotResult.data?.stale_flagged ?? 0}`
            : JSON.stringify(snapshotResult.data?.detail || snapshotResult.data)}
        </div>
      )}
    </div>
  );
}

export default OperationsPanel;
