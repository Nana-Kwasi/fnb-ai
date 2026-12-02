import { useState } from "react";
import { API_BASE } from "../config";

function CareMetricsPanel({ adminFetch, platformTenantId, careModelRegistered, tenantRegLoading }) {
  const [metrics, setMetrics] = useState(null);
  const [careKpis, setCareKpis] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  async function loadMetrics() {
    setLoading(true);
    setError(null);
    try {
      // Scoped to the selected bank. Without tenant_id the endpoint sums every tenant's
      // traffic, so this screen showed one bank the others' conversations.
      const qs = platformTenantId
        ? `?tenant_id=${encodeURIComponent(platformTenantId)}`
        : "";
      const res = await adminFetch(`${API_BASE}/api/v1/admin/care/metrics${qs}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setMetrics(data);
      if (platformTenantId && careModelRegistered) {
        const kRes = await adminFetch(
          `${API_BASE}/api/v1/admin/monitoring/model-kpis?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=care&days=30`
        );
        const kData = await kRes.json().catch(() => null);
        if (kRes.ok && kData) setCareKpis(kData);
        else setCareKpis(null);
      } else {
        setCareKpis(null);
      }
    } catch (err) {
      setError(err.message || "Failed to load metrics");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="p-8">
      <div className="flex items-center justify-between mb-4">
        <div>
          <p className="text-slate-500 text-2xs tracking-wider uppercase mb-1">Customer care health</p>
          <p className="text-slate-400 text-xs">
            Last {metrics?.window_hours ?? 24} hours — based on `care_events.log`.
          </p>
        </div>
        <button
          type="button"
          onClick={loadMetrics}
          disabled={loading}
          className="px-4 py-2 rounded-md border border-slate-600 text-xs tracking-wider uppercase text-slate-300 disabled:opacity-50"
        >
          {loading ? "Refreshing…" : metrics ? "Refresh" : "Load metrics"}
        </button>
      </div>
      {error && (
        <div className="mb-4 rounded-lg border border-red-500/50 bg-red-500/10 px-4 py-2 text-sm text-red-600">
          {error}
        </div>
      )}
      {careKpis && platformTenantId && careModelRegistered && (
        <div className="rounded-lg border border-cyan-500/40 bg-slate-900/60 p-4 mb-4">
          <p className="text-2xs text-cyan-600/90 uppercase tracking-wider mb-3">Care model KPIs (30d, inference traces)</p>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <div className="rounded border border-slate-700 bg-slate-950/40 p-3">
              <div className="text-2xs text-slate-500 uppercase mb-1">Traces</div>
              <div className="text-lg font-semibold text-slate-100">{careKpis.total_scored}</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/40 p-3">
              <div className="text-2xs text-slate-500 uppercase mb-1">Labeled (human feedback)</div>
              <div className="text-lg font-semibold text-slate-100">{careKpis.labeled_count ?? "—"}</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/40 p-3">
              <div className="text-2xs text-slate-500 uppercase mb-1">Accuracy proxy</div>
              <div className="text-lg font-semibold text-emerald-600">
                {careKpis.precision_proxy != null ? `${(careKpis.precision_proxy * 100).toFixed(1)}%` : "—"}
              </div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/40 p-3">
              <div className="text-2xs text-slate-500 uppercase mb-1">Shadow disagree</div>
              <div className="text-lg font-semibold text-amber-600">
                {careKpis.shadow_disagree_rate != null ? `${(careKpis.shadow_disagree_rate * 100).toFixed(1)}%` : "—"}
              </div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/40 p-3">
              <div className="text-2xs text-slate-500 uppercase mb-1">Avg latency</div>
              <div className="text-lg font-semibold text-slate-200">
                {careKpis.avg_latency_ms != null ? `${careKpis.avg_latency_ms.toFixed(0)} ms` : "—"}
              </div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/40 p-3">
              <div className="text-2xs text-slate-500 uppercase mb-1">Avg calibrated conf.</div>
              <div className="text-lg font-semibold text-slate-200">
                {careKpis.avg_confidence != null ? careKpis.avg_confidence.toFixed(3) : "—"}
              </div>
            </div>
          </div>
        </div>
      )}
      {metrics && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
              <div className="text-2xs text-slate-500 uppercase tracking-wider mb-1">Total replies</div>
              <div className="text-lg font-semibold text-slate-100">{metrics.total_replies}</div>
            </div>
            <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
              <div className="text-2xs text-slate-500 uppercase tracking-wider mb-1">Rule hit rate</div>
              <div className="text-lg font-semibold text-emerald-600">{(metrics.rule_hit_rate * 100).toFixed(1)}%</div>
            </div>
            <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
              <div className="text-2xs text-slate-500 uppercase tracking-wider mb-1">Suggestion rate</div>
              <div className="text-lg font-semibold text-blue-600">
                {(metrics.suggestion_rate * 100).toFixed(1)}%
              </div>
            </div>
            <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
              <div className="text-2xs text-slate-500 uppercase tracking-wider mb-1">Escalation rate</div>
              <div className="text-lg font-semibold text-amber-600">
                {(metrics.escalation_rate * 100).toFixed(1)}%
              </div>
            </div>
          </div>
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
            <div className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Intent counts</div>
            <div className="flex flex-wrap gap-2">
              {Object.entries(metrics.intent_counts || {}).map(([intent, count]) => (
                <div
                  key={intent}
                  className="px-3 py-1.5 rounded-full border border-slate-600 text-xs text-slate-300 bg-slate-800/70"
                >
                  <span className="font-mono mr-1 text-slate-500">{intent}</span>
                  <span className="font-semibold">{count}</span>
                </div>
              ))}
              {!Object.keys(metrics.intent_counts || {}).length && (
                <div className="text-xs text-slate-500">No traffic in this window.</div>
              )}
            </div>
          </div>
          {metrics.alerts?.length > 0 && (
            <div className="rounded-lg border border-amber-500/60 bg-amber-500/10 p-3">
              <div className="text-2xs text-amber-600 uppercase tracking-wider mb-1">Alerts</div>
              <ul className="text-xs text-amber-700 list-disc list-inside space-y-0.5">
                {metrics.alerts.map((a) => (
                  <li key={a}>{a}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {!metrics && !error && !loading && (
        <p className="text-xs text-slate-500 mt-2">Click “Load metrics” to fetch recent customer‑care stats.</p>
      )}
    </div>
  );
}


export default CareMetricsPanel;
