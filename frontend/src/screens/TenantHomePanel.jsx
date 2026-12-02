import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";
import ModelRegistryGateNotice from "../components/ModelRegistryGateNotice";

function TenantHomePanel({ adminFetch, platformTenantId, platformTenantName, fraudModelRegistered, tenantRegLoading, onOpenModelRegistry }) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [alerts, setAlerts] = useState([]);
  const [tx, setTx] = useState([]);
  const [analytics, setAnalytics] = useState(null);
  const [drift, setDrift] = useState(null);
  const [modelKpis, setModelKpis] = useState(null);

  async function load() {
    if (!platformTenantId) return;
    setLoading(true);
    setError(null);
    try {
      const [aRes, tRes, nRes] = await Promise.all([
        adminFetch(`${API_BASE}/api/v1/fraud/alerts?status=OPEN`),
        adminFetch(`${API_BASE}/api/v1/fraud/transactions?limit=150`),
        adminFetch(`${API_BASE}/api/v1/fraud/network/analytics?since_days=30`),
      ]);
      const [aData, tData, nData] = await Promise.all([aRes.json(), tRes.json(), nRes.json()]);
      if (!aRes.ok) throw new Error(aData.detail || "Failed to load alerts");
      if (!tRes.ok) throw new Error(tData.detail || "Failed to load transactions");
      if (!nRes.ok) throw new Error(nData.detail || "Failed to load analytics");
      setAlerts(Array.isArray(aData) ? aData : []);
      setTx(Array.isArray(tData) ? tData : []);
      setAnalytics(nData || null);

      if (fraudModelRegistered) {
        const [dRes, dLiveRes, kRes] = await Promise.all([
          adminFetch(`${API_BASE}/api/v1/admin/monitoring/fraud-drift-status?tenant_id=${encodeURIComponent(platformTenantId)}`),
          adminFetch(`${API_BASE}/api/v1/admin/monitoring/fraud-drift?tenant_id=${encodeURIComponent(platformTenantId)}`),
          adminFetch(`${API_BASE}/api/v1/admin/monitoring/model-kpis?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=fraud&days=30`),
        ]);
        const [dData, dLiveData, kData] = await Promise.all([
          dRes.json(),
          dLiveRes.json().catch(() => []),
          kRes.json().catch(() => ({})),
        ]);
        if (!dRes.ok) throw new Error(dData.detail || "Failed to load drift status");
        if (kRes.ok) setModelKpis(kData || null);
        else setModelKpis(null);
        let driftData = dData || null;
        if (driftData?.status === "unknown" && dLiveRes.ok && Array.isArray(dLiveData)) {
          const alertCount = dLiveData.filter((f) => !!f?.alert).length;
          driftData = {
            ...driftData,
            status: alertCount > 0 ? "yellow" : "green",
            alerts_count: alertCount,
            checked_at: new Date().toISOString(),
            source: "live_compute",
          };
        }
        setDrift(driftData);
      } else {
        setDrift(null);
        setModelKpis(null);
      }
    } catch (err) {
      setError(err.message || "Failed to load dashboard");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, [platformTenantId, fraudModelRegistered]);

  const totalTx = tx.length;
  const blocked = tx.filter((x) => x?.decision === "BLOCK").length;
  const otp = tx.filter((x) => x?.decision === "REQUEST_OTP").length;
  const avgScore = tx.length
    ? tx.reduce((sum, row) => sum + (typeof row?.fraud_score === "number" ? row.fraud_score : 0), 0) / tx.length
    : 0;

  const byDay = {};
  const decisionByDay = {};
  tx.forEach((row) => {
    const raw = row?.created_at || row?.tx_timestamp;
    if (!raw) return;
    const key = new Date(raw).toISOString().slice(0, 10);
    byDay[key] = (byDay[key] || 0) + 1;
    if (!decisionByDay[key]) decisionByDay[key] = { total: 0, blocked: 0, otp: 0, highRisk: 0 };
    decisionByDay[key].total += 1;
    const d = String(row?.decision || "").toUpperCase();
    if (d === "BLOCK") decisionByDay[key].blocked += 1;
    if (d === "REQUEST_OTP") decisionByDay[key].otp += 1;
    if (typeof row?.fraud_score === "number" && row.fraud_score >= 0.8) decisionByDay[key].highRisk += 1;
  });
  const dayRows = Object.entries(byDay)
    .sort((a, b) => (a[0] < b[0] ? -1 : 1))
    .slice(-7);
  const maxDay = Math.max(1, ...dayRows.map((x) => x[1]));
  const decisionTrendRows = Object.entries(decisionByDay)
    .sort((a, b) => (a[0] < b[0] ? -1 : 1))
    .slice(-7);

  const decisionCounts = {};
  tx.forEach((row) => {
    const key = row?.decision || "PENDING";
    decisionCounts[key] = (decisionCounts[key] || 0) + 1;
  });
  const topDecisions = Object.entries(decisionCounts)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 6);
  const maxDecisionCount = Math.max(1, ...topDecisions.map(([, c]) => c));
  const analyticsNumeric = Object.entries(analytics || {})
    .filter(([, v]) => typeof v === "number" && Number.isFinite(v))
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8);
  const maxAnalytics = Math.max(1, ...analyticsNumeric.map(([, v]) => v));

  return (
    <div className="p-8 space-y-5">
      <div className="flex items-center justify-between">
        <div>
          <p className="text-slate-400 text-2xs tracking-wider uppercase">Tenant home</p>
          <h2 className="text-slate-100 text-xl font-semibold mt-1">{platformTenantName || "Selected bank"}</h2>
          <p className="text-xs text-slate-500 mt-1">Live operations snapshot for the currently selected tenant.</p>
        </div>
        <button
          type="button"
          onClick={load}
          disabled={loading || !platformTenantId}
          className="px-3 py-1.5 rounded border border-slate-700 text-xs text-slate-300 disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Refreshing…">Refresh</BusyLabel>
        </button>
      </div>

      {!platformTenantId && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs text-amber-700/90">
          Select a bank at login to load the tenant dashboard.
        </div>
      )}
      {error && <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm text-red-600">{error}</div>}

      {platformTenantId && tenantRegLoading && (
        <div className="rounded-lg border border-slate-700 bg-slate-900/50 px-4 py-2 text-xs text-slate-400">
          Checking fraud model registration for this bank…
        </div>
      )}

      {platformTenantId && !tenantRegLoading && !fraudModelRegistered && (
        <ModelRegistryGateNotice
          title="No fraud model registered for this bank"
          body="Register at least one fraud model in Model registry before this dashboard shows model KPIs, drift, or average fraud scores. Operational tiles below still reflect alerts and transactions."
          onOpenRegistry={onOpenModelRegistry}
        />
      )}

      <div className={`grid grid-cols-1 md:grid-cols-2 gap-4 ${fraudModelRegistered ? "xl:grid-cols-4" : "xl:grid-cols-3"}`}>
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <p className="text-2xs uppercase tracking-wider text-slate-500">Transactions (last pull)</p>
          <p className="text-2xl font-semibold text-slate-100 mt-2">{totalTx}</p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <p className="text-2xs uppercase tracking-wider text-slate-500">Open alerts</p>
          <p className="text-2xl font-semibold text-amber-700 mt-2">{alerts.length}</p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <p className="text-2xs uppercase tracking-wider text-slate-500">Blocked / OTP</p>
          <p className="text-2xl font-semibold text-slate-100 mt-2">{blocked} / {otp}</p>
        </div>
        {fraudModelRegistered && (
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">Avg fraud score</p>
            <p className="text-2xl font-semibold text-cyan-700 mt-2">{avgScore.toFixed(3)}</p>
          </div>
        )}
      </div>

      {modelKpis && fraudModelRegistered && (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-9 gap-4">
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">30d scored</p>
            <p className="text-2xl font-semibold text-slate-100 mt-2">{modelKpis.total_scored ?? 0}</p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">Block rate</p>
            <p className="text-2xl font-semibold text-rose-700 mt-2">{((modelKpis.block_rate || 0) * 100).toFixed(2)}%</p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">OTP burden</p>
            <p className="text-2xl font-semibold text-amber-700 mt-2">{((modelKpis.otp_rate || 0) * 100).toFixed(2)}%</p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">Alert rate</p>
            <p className="text-2xl font-semibold text-indigo-700 mt-2">{((modelKpis.alert_rate || 0) * 100).toFixed(2)}%</p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">Precision</p>
            <p className="text-2xl font-semibold text-emerald-700 mt-2">
              {modelKpis.precision_proxy == null ? "—" : `${(modelKpis.precision_proxy * 100).toFixed(2)}%`}
            </p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">Recall</p>
            <p className="text-2xl font-semibold text-cyan-700 mt-2">
              {modelKpis.recall_proxy == null ? "—" : `${(modelKpis.recall_proxy * 100).toFixed(2)}%`}
            </p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">False positive rate</p>
            <p className="text-2xl font-semibold text-rose-700 mt-2">
              {modelKpis.fpr_proxy == null ? "—" : `${(modelKpis.fpr_proxy * 100).toFixed(2)}%`}
            </p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">Labeled samples</p>
            <p className="text-2xl font-semibold text-slate-100 mt-2">{modelKpis.labeled_count ?? 0}</p>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
            <p className="text-2xs uppercase tracking-wider text-slate-500">AUC</p>
            <p className="text-2xl font-semibold text-fuchsia-700 mt-2">
              {modelKpis.auc_proxy == null ? "—" : Number(modelKpis.auc_proxy).toFixed(3)}
            </p>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <p className="text-2xs uppercase tracking-wider text-slate-500 mb-3">7-day transaction trend</p>
          <div className="space-y-2">
            {dayRows.length === 0 && <p className="text-xs text-slate-500">No recent data.</p>}
            {dayRows.map(([day, count]) => (
              <div key={day} className="flex items-center gap-3">
                <div className="w-24 text-xs text-slate-400">{day.slice(5)}</div>
                <div className="flex-1 h-2.5 bg-slate-800 rounded overflow-hidden">
                  <div className="h-full bg-gradient-to-r from-cyan-400 to-emerald-400" style={{ width: `${Math.max(4, (count / maxDay) * 100)}%` }} />
                </div>
                <div className="w-10 text-right text-xs text-slate-300">{count}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <p className="text-2xs uppercase tracking-wider text-slate-500 mb-3">Decision mix</p>
          <div className="space-y-2 mb-4">
            {topDecisions.length === 0 && <p className="text-xs text-slate-500">No decision data.</p>}
            {topDecisions.map(([decision, count]) => (
              <div key={decision} className="space-y-1">
                <div className="flex items-center justify-between text-sm">
                  <span className="text-slate-300">{decision}</span>
                  <span className="text-slate-500">{count}</span>
                </div>
                <div className="h-2 rounded bg-slate-800 overflow-hidden">
                  <div
                    className="h-full bg-gradient-to-r from-indigo-400 to-cyan-300"
                    style={{ width: `${Math.max(5, (count / maxDecisionCount) * 100)}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
          {fraudModelRegistered && (
            <div className="mt-4 rounded border border-slate-800 bg-slate-950/50 p-3 text-xs text-slate-400">
              Drift status: <span className="text-slate-200">{drift?.status || "unknown"}</span>
              {typeof drift?.alerts_count === "number" && <> · Alerts: <span className="text-slate-200">{drift.alerts_count}</span></>}
              {drift?.source === "live_compute" && <> · <span className="text-cyan-700">live computed</span></>}
            </div>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <p className="text-2xs uppercase tracking-wider text-slate-500 mb-3">Fraud / OTP / High-risk trend (7d)</p>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {decisionTrendRows.length === 0 && <p className="text-xs text-slate-500">No trend data.</p>}
          {decisionTrendRows.map(([day, stats]) => (
            <div key={day} className="rounded border border-slate-800 bg-slate-950/50 p-3">
              <div className="flex items-center justify-between text-xs mb-2">
                <span className="text-slate-400">{day}</span>
                <span className="text-slate-500">total {stats.total}</span>
              </div>
              <div className="space-y-1.5">
                <div className="text-xs text-slate-400">Blocked {stats.blocked}</div>
                <div className="h-1.5 bg-slate-800 rounded"><div className="h-full bg-rose-400 rounded" style={{ width: `${Math.max(2, (stats.blocked / Math.max(1, stats.total)) * 100)}%` }} /></div>
                <div className="text-xs text-slate-400">OTP {stats.otp}</div>
                <div className="h-1.5 bg-slate-800 rounded"><div className="h-full bg-amber-300 rounded" style={{ width: `${Math.max(2, (stats.otp / Math.max(1, stats.total)) * 100)}%` }} /></div>
                <div className="text-xs text-slate-400">High risk (score ≥ 0.8) {stats.highRisk}</div>
                <div className="h-1.5 bg-slate-800 rounded"><div className="h-full bg-cyan-300 rounded" style={{ width: `${Math.max(2, (stats.highRisk / Math.max(1, stats.total)) * 100)}%` }} /></div>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800">
          <p className="text-2xs uppercase tracking-wider text-slate-500">Latest open alerts</p>
        </div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Alert ID</th>
              <th className="p-3">Type</th>
              <th className="p-3">Severity</th>
              <th className="p-3">Status</th>
              <th className="p-3">Created</th>
            </tr>
          </thead>
          <tbody>
            {alerts.slice(0, 8).map((a) => (
              <tr key={a.id || a.alert_id} className="border-b border-slate-800">
                <td className="p-3 text-slate-300">{a.id || a.alert_id || "—"}</td>
                <td className="p-3 text-slate-300">{a.alert_type || "—"}</td>
                <td className="p-3 text-slate-300">{a.severity || "—"}</td>
                <td className="p-3 text-slate-300">{a.status || "—"}</td>
                <td className="p-3 text-slate-500">{a.created_at ? new Date(a.created_at).toLocaleString() : "—"}</td>
              </tr>
            ))}
            {alerts.length === 0 && (
              <tr>
                <td colSpan={5} className="p-4 text-slate-500">No open alerts.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <p className="text-2xs uppercase tracking-wider text-slate-500 mb-2">Network analytics (30d)</p>
        {analyticsNumeric.length === 0 ? (
          <p className="text-xs text-slate-500">No numeric analytics available.</p>
        ) : (
          <div className="space-y-2">
            {analyticsNumeric.map(([k, v]) => (
              <div key={k} className="space-y-1">
                <div className="flex items-center justify-between text-xs">
                  <span className="text-slate-300">{k}</span>
                  <span className="text-slate-500">{Number(v).toLocaleString()}</span>
                </div>
                <div className="h-2 rounded bg-slate-800 overflow-hidden">
                  <div className="h-full bg-gradient-to-r from-emerald-400 to-cyan-300" style={{ width: `${Math.max(5, (v / maxAnalytics) * 100)}%` }} />
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}


export default TenantHomePanel;
