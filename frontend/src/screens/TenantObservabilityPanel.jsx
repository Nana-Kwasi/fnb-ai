import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";
import ModelRegistryGateNotice from "../components/ModelRegistryGateNotice";

function TenantObservabilityPanel({ adminFetch, platformTenantId, fraudModelRegistered, careModelRegistered, tenantRegLoading, onOpenModelRegistry }) {
  const [fraudKpi, setFraudKpi] = useState(null);
  const [careKpi, setCareKpi] = useState(null);
  const [isoFraud, setIsoFraud] = useState(null);
  const [isoCare, setIsoCare] = useState(null);
  const [ccFraud, setCcFraud] = useState(null);
  const [ccCare, setCcCare] = useState(null);
  const [gateFraud, setGateFraud] = useState(null);
  const [gateCare, setGateCare] = useState(null);
  const [guardrails, setGuardrails] = useState(null);
  const [shadowBusy, setShadowBusy] = useState(false);
  const [enforceBusy, setEnforceBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);

  async function load() {
    if (!platformTenantId) return;
    setLoading(true);
    setErr(null);
    try {
      const tid = encodeURIComponent(platformTenantId);
      const urls = [];
      if (fraudModelRegistered) {
        urls.push(
          ["fk", `${API_BASE}/api/v1/admin/monitoring/model-kpis?tenant_id=${tid}&model_type=fraud&days=30`],
          ["if", `${API_BASE}/api/v1/admin/monitoring/isolation-readiness?tenant_id=${tid}&model_type=fraud`],
          ["cf", `${API_BASE}/api/v1/admin/monitoring/champion-challenger?tenant_id=${tid}&model_type=fraud&window_hours=24`],
          ["gf", `${API_BASE}/api/v1/admin/monitoring/cutover-gate?tenant_id=${tid}&model_type=fraud`],
        );
      } else {
        setFraudKpi(null);
        setIsoFraud(null);
        setCcFraud(null);
        setGateFraud(null);
      }
      if (careModelRegistered) {
        urls.push(
          ["ck", `${API_BASE}/api/v1/admin/monitoring/model-kpis?tenant_id=${tid}&model_type=care&days=30`],
          ["ic", `${API_BASE}/api/v1/admin/monitoring/isolation-readiness?tenant_id=${tid}&model_type=care`],
          ["cc", `${API_BASE}/api/v1/admin/monitoring/champion-challenger?tenant_id=${tid}&model_type=care&window_hours=24`],
          ["gc", `${API_BASE}/api/v1/admin/monitoring/cutover-gate?tenant_id=${tid}&model_type=care`],
        );
      } else {
        setCareKpi(null);
        setIsoCare(null);
        setCcCare(null);
        setGateCare(null);
      }
      if (urls.length === 0) {
        setLoading(false);
        return;
      }
      const responses = await Promise.all(urls.map(([, u]) => adminFetch(u)));
      const bodies = await Promise.all(responses.map((r) => r.json().catch(() => null)));
      const byKey = Object.fromEntries(urls.map(([k], i) => [k, responses[i]?.ok ? bodies[i] : null]));
      if (fraudModelRegistered) {
        setFraudKpi(byKey.fk ?? null);
        setIsoFraud(byKey.if ?? null);
        setCcFraud(byKey.cf ?? null);
        setGateFraud(byKey.gf ?? null);
      }
      if (careModelRegistered) {
        setCareKpi(byKey.ck ?? null);
        setIsoCare(byKey.ic ?? null);
        setCcCare(byKey.cc ?? null);
        setGateCare(byKey.gc ?? null);
      }
      const bad = responses.find((r) => !r.ok);
      if (bad) {
        const idx = responses.indexOf(bad);
        const d = bodies[idx];
        setErr(typeof d?.detail === "string" ? d.detail : "Some observability endpoints failed");
      }
      try {
        const gr = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/guardrails?tenant_id=${tid}`);
        setGuardrails(gr.ok ? await gr.json() : null);
      } catch (_) {
        setGuardrails(null);
      }
    } catch (e) {
      setErr(e.message || "Load failed");
    } finally {
      setLoading(false);
    }
  }

  async function toggleShadow(enabled) {
    if (!platformTenantId) return;
    setShadowBusy(true);
    setErr(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/shadow-scoring`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tenant_id: platformTenantId, enabled }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => null);
        throw new Error(d?.detail || "Toggle failed");
      }
      await load();
    } catch (e) {
      setErr(e.message || "Toggle failed");
    } finally {
      setShadowBusy(false);
    }
  }

  // Fraud enforcement: the master on/off switch and shadow mode. Both write to the same
  // per-tenant policy the authorisation path reads, so what this panel says is what the
  // /fraud/score endpoint is actually doing — there is no second copy to fall out of step.
  async function setEnforcement(patch) {
    if (!platformTenantId) return;
    setEnforceBusy(true);
    setErr(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/fraud-enforcement`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tenant_id: platformTenantId, ...patch }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => null);
        throw new Error(d?.detail || "Switch failed");
      }
      await load();
    } catch (e) {
      setErr(e.message || "Switch failed");
    } finally {
      setEnforceBusy(false);
    }
  }

  useEffect(() => {
    load();
  }, [platformTenantId, fraudModelRegistered, careModelRegistered]);

  function kpiGrid(title, k, accent) {
    if (!k) return null;
    return (
      <div className={`rounded-lg border border-slate-700 bg-slate-900/50 p-4 ${accent}`}>
        <p className="text-2xs text-slate-500 uppercase tracking-wider mb-3">{title} (30d)</p>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-sm">
          <div><span className="text-slate-500">Scored</span> <span className="text-slate-200 font-semibold">{k.total_scored}</span></div>
          <div><span className="text-slate-500">Labeled</span> <span className="text-slate-200">{k.labeled_count ?? "—"}</span></div>
          <div><span className="text-slate-500">Block %</span> <span className="text-amber-600">{((k.block_rate || 0) * 100).toFixed(2)}</span></div>
          <div><span className="text-slate-500">OTP %</span> <span className="text-cyan-600">{((k.otp_rate || 0) * 100).toFixed(2)}</span></div>
          <div><span className="text-slate-500">AUC proxy</span> <span className="text-emerald-600">{k.auc_proxy != null ? k.auc_proxy.toFixed(3) : "—"}</span></div>
          <div><span className="text-slate-500">p90 lat ms</span> <span className="text-slate-200">{k.p90_latency_ms != null ? k.p90_latency_ms.toFixed(0) : "—"}</span></div>
          <div><span className="text-slate-500">Shadow Δ</span> <span className="text-slate-200">{k.shadow_disagree_rate != null ? `${(k.shadow_disagree_rate * 100).toFixed(1)}%` : "—"}</span></div>
          <div><span className="text-slate-500">Avg conf</span> <span className="text-slate-200">{k.avg_confidence != null ? k.avg_confidence.toFixed(3) : "—"}</span></div>
        </div>
      </div>
    );
  }

  function isoRow(label, row) {
    if (!row) return null;
    return (
      <div className="rounded border border-slate-800 bg-slate-950/40 p-3 text-sm">
        <p className="text-2xs text-slate-500 uppercase mb-2">{label} isolation</p>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-300">
          <span>registry: {row.has_active_model ? <b className="text-emerald-600">yes</b> : <b className="text-red-600">no</b>}</span>
          <span>mapper: {row.has_active_mapper ? <b className="text-emerald-600">yes</b> : <b className="text-red-600">no</b>}</span>
          <span>strict cutover ready: {row.ready_for_strict_cutover ? <b className="text-emerald-600">yes</b> : <b className="text-amber-600">no</b>}</span>
          <span className="text-slate-500 font-mono">{row.active_model_version || "—"}</span>
        </div>
      </div>
    );
  }

  function ccRow(label, row) {
    if (!row) return null;
    const pct = (v) => (v != null ? `${(v * 100).toFixed(0)}%` : "—");
    const compared = row.compared_traces || 0;
    return (
      <div className="rounded border border-slate-800 bg-slate-950/40 p-3 text-sm text-slate-300">
        <p className="text-2xs text-slate-500 uppercase mb-1">{label} champion/challenger (24h)</p>
        <div>
          <span>Traces {row.total_traces}</span>
          <span className="mx-2 text-slate-500">·</span>
          <span>Compared {compared}</span>
          {row.disagree_rate != null && (
            <>
              <span className="mx-2 text-slate-500">·</span>
              <span>Disagree {(row.disagree_rate * 100).toFixed(1)}%</span>
            </>
          )}
        </div>
        {compared > 0 && (
          <div className="mt-2 flex flex-col gap-1 text-sm border-t border-slate-800 pt-2">
            <div className="flex justify-between gap-3">
              <span className="text-slate-500">Champion <span className="font-mono text-slate-400">{row.champion_model_version || "—"}</span></span>
              <span className="text-slate-300">approve {pct(row.champion_approve_rate)} · OTP {pct(row.champion_otp_rate)} · block {pct(row.champion_block_rate)}</span>
            </div>
            <div className="flex justify-between gap-3">
              <span className="text-slate-500">Challenger <span className="font-mono text-purple-600">{row.challenger_model_version || "—"}</span></span>
              <span className="text-slate-300">approve {pct(row.challenger_approve_rate)} · OTP {pct(row.challenger_otp_rate)} · block {pct(row.challenger_block_rate)}</span>
            </div>
          </div>
        )}
      </div>
    );
  }

  function vsPanel(label, row) {
    if (!row || !row.compared_traces) return null;
    const pctNum = (v) => (v != null ? v * 100 : 0);
    const fmt = (v) => (v != null ? `${(v * 100).toFixed(0)}%` : "—");
    const metrics = [
      { key: "approve", champ: row.champion_approve_rate, chal: row.challenger_approve_rate },
      { key: "OTP", champ: row.champion_otp_rate, chal: row.challenger_otp_rate },
      { key: "block", champ: row.champion_block_rate, chal: row.challenger_block_rate },
    ];
    const disagree = row.disagree_rate != null ? row.disagree_rate : null;
    const takeaway =
      disagree === 0
        ? "Models agree on every payment — the challenger behaves like the champion. Train the challenger on newer or different data to see a real difference."
        : `The models disagreed on ${(disagree * 100).toFixed(1)}% of payments — review where and why before promoting the challenger.`;
    return (
      <div className="rounded-lg border border-purple-500/40 bg-slate-900/50 p-4">
        <div className="flex items-center justify-between mb-2">
          <p className="text-2xs text-slate-500 uppercase tracking-wider">Challenger vs Champion — {label}</p>
          <span className="text-sm text-slate-500">{row.compared_traces} compared · 24h</span>
        </div>
        <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-x-3 mb-3 text-sm">
          <span className="text-right font-mono text-slate-400">{row.champion_model_version || "champion"}</span>
          <span className="text-slate-500 uppercase text-2xs">vs</span>
          <span className="font-mono text-purple-600">{row.challenger_model_version || "challenger"}</span>
        </div>
        <div className="flex flex-col gap-2.5">
          {metrics.map((m) => (
            <div key={m.key} className="grid grid-cols-[1fr_auto_1fr] items-center gap-x-3">
              <div className="flex items-center gap-2 justify-end">
                <span className="text-sm text-slate-300 tabular-nums">{fmt(m.champ)}</span>
                <div className="h-1.5 rounded bg-slate-500" style={{ width: `${Math.max(2, pctNum(m.champ))}%` }} />
              </div>
              <span className="text-2xs text-slate-500 uppercase w-12 text-center">{m.key}</span>
              <div className="flex items-center gap-2">
                <div className="h-1.5 rounded bg-purple-500/70" style={{ width: `${Math.max(2, pctNum(m.chal))}%` }} />
                <span className="text-sm text-slate-300 tabular-nums">{fmt(m.chal)}</span>
              </div>
            </div>
          ))}
        </div>
        <p className="text-sm text-slate-400 mt-3 pt-2 border-t border-slate-800">
          <span className="text-slate-500">Disagreement:</span>{" "}
          <span className="text-slate-200">{disagree != null ? `${(disagree * 100).toFixed(1)}%` : "—"}</span> — {takeaway}
        </p>
      </div>
    );
  }

  function guardrailsPanel() {
    if (!guardrails) return null;
    const g = guardrails;
    const chip = (on) => (on ? <b className="text-emerald-600">on</b> : <b className="text-slate-400">off</b>);
    const shadowOn = !!(g.shadow_scoring_global || g.shadow_scoring_tenant);

    // The two switches that decide whether the fraud model may touch a payment, and the one
    // sentence that says what the current combination actually does. Three states, and the
    // difference between them is the difference between a declined customer and a logged
    // opinion — so the panel spells it out rather than leaving it to be inferred from two
    // checkboxes.
    const scoringOn = g.fraud_scoring_enabled !== false;
    const judgeOnly = !!g.fraud_shadow_mode;
    const state = !scoringOn ? "off" : judgeOnly ? "shadow" : "enforcing";
    const STATE_COPY = {
      enforcing: {
        text: "Enforcing — the model can stop or challenge a payment.",
        cls: "border-emerald-500/50 bg-emerald-500/10 text-emerald-700",
      },
      shadow: {
        text: "Shadow — the model judges every payment and stops none. Every response is APPROVE; what it would have done is returned as shadow_decision.",
        cls: "border-amber-500/50 bg-amber-500/10 text-amber-700",
      },
      off: {
        text: "Off — the model is not consulted at all. Every payment is approved unscored.",
        cls: "border-red-500/50 bg-red-500/10 text-red-700",
      },
    }[state];

    const Switch = ({ on, onClick, busy, onLabel = "On", offLabel = "Off" }) => (
      <button
        type="button"
        onClick={onClick}
        disabled={busy}
        role="switch"
        aria-checked={on}
        className={`inline-flex items-center gap-2 px-2.5 py-1 rounded-full border text-2xs uppercase tracking-wider disabled:opacity-50 transition-colors ${
          on ? "border-emerald-500/60 bg-emerald-500/10 text-emerald-700" : "border-slate-600 text-slate-400"
        }`}
      >
        <span
          className={`inline-block w-7 h-3.5 rounded-full relative transition-colors ${
            on ? "bg-emerald-500/70" : "bg-slate-600"
          }`}
        >
          <span
            className={`absolute top-0.5 w-2.5 h-2.5 rounded-full bg-white transition-all ${
              on ? "left-[1.05rem]" : "left-0.5"
            }`}
          />
        </span>
        {busy ? "…" : on ? onLabel : offLabel}
      </button>
    );

    return (
      <div className="rounded-lg border border-slate-700 bg-slate-900/50 p-4">
        <p className="text-2xs text-slate-500 uppercase tracking-wider mb-3">Guardrails &amp; runtime toggles</p>

        <div className={`rounded-md border px-3 py-2 text-xs mb-3 ${STATE_COPY.cls}`}>
          <span className="font-semibold uppercase tracking-wider">{state}</span>
          <span className="ml-2 font-normal">{STATE_COPY.text}</span>
        </div>

        <div className="flex flex-col gap-2 text-sm">
          <div className="flex items-center justify-between gap-3">
            <span className="text-slate-300">
              Fraud scoring <span className="text-slate-500">(per-bank · runtime · master switch)</span>
            </span>
            <Switch
              on={scoringOn}
              busy={enforceBusy}
              onClick={() => setEnforcement({ scoring_enabled: !scoringOn })}
            />
          </div>
          <div className="flex items-center justify-between gap-3">
            <span className={scoringOn ? "text-slate-300" : "text-slate-500"}>
              Shadow mode <span className="text-slate-500">(judge, never stop a payment)</span>
            </span>
            <Switch
              on={judgeOnly}
              busy={enforceBusy || !scoringOn}
              onClick={() => setEnforcement({ shadow_mode: !judgeOnly })}
            />
          </div>
          {!scoringOn && (
            <p className="text-sm text-slate-500">
              Shadow mode has no effect while scoring is off — nothing is being judged.
            </p>
          )}
        </div>

        <div className="flex flex-col gap-2 text-sm mt-3 pt-3 border-t border-slate-800">
          <div className="flex items-center justify-between gap-3">
            <span className="text-slate-300">Strict mapper enforcement <span className="text-slate-500">(deploy-controlled)</span></span>
            {chip(g.strict_mapper_enforcement)}
          </div>
          <div className="flex items-center justify-between gap-3">
            <span className="text-slate-300">Model fallback allowed <span className="text-slate-500">(deploy-controlled)</span></span>
            {chip(g.allow_model_fallback)}
          </div>
          <div className="flex items-center justify-between gap-3">
            <span className="text-slate-300">Challenger (comparison) scoring <span className="text-slate-500">(per-bank · runtime)</span></span>
            <button
              type="button"
              onClick={() => toggleShadow(!shadowOn)}
              disabled={shadowBusy || g.shadow_scoring_global}
              className={`px-2.5 py-1 rounded border text-2xs uppercase tracking-wider disabled:opacity-50 ${shadowOn ? "border-emerald-500/60 bg-emerald-500/10 text-emerald-700" : "border-slate-600 text-slate-300"}`}
            >
              {shadowBusy ? "…" : shadowOn ? "On — turn off" : "Off — turn on"}
            </button>
          </div>
          {g.shadow_scoring_global && (
            <p className="text-sm text-slate-500">Shadow scoring is on globally (env), so the per-bank toggle is overridden.</p>
          )}
        </div>
      </div>
    );
  }

  function gateRow(label, g) {
    if (!g) return null;
    return (
      <div className="rounded border border-slate-800 bg-slate-950/40 p-3 text-sm">
        <p className="text-2xs text-slate-500 uppercase mb-1">{label} cutover gate</p>
        <span className={g.pass_gate ? "text-emerald-600" : "text-red-600"}>{g.pass_gate ? "PASS" : "BLOCKED"}</span>
        {(g.blockers || []).length > 0 && (
          <p className="text-amber-700/90 mt-1">{(g.blockers || []).join("; ")}</p>
        )}
      </div>
    );
  }

  if (!platformTenantId) {
    return (
      <div className="p-8 text-sm text-slate-500">Select a bank to view per-tenant observability.</div>
    );
  }

  if (tenantRegLoading) {
    return (
      <div className="p-8 max-w-5xl space-y-4">
        <p className="text-slate-500 text-2xs tracking-wider uppercase">Tenant observability</p>
        <p className="text-sm text-slate-400">Checking model registration…</p>
      </div>
    );
  }

  if (!fraudModelRegistered && !careModelRegistered) {
    return (
      <div className="p-8 max-w-5xl space-y-4">
        <p className="text-slate-500 text-2xs tracking-wider uppercase">Tenant observability</p>
        <ModelRegistryGateNotice
          title="No models registered for this bank"
          body="Observability KPIs and gates are tied to registered fraud and care models. Register the models you need in Model registry first; then refresh this page."
          onOpenRegistry={onOpenModelRegistry}
        />
      </div>
    );
  }

  return (
    <div className="p-8 max-w-5xl space-y-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <p className="text-slate-500 text-2xs tracking-wider uppercase">Tenant observability</p>
          <p className="text-slate-400 text-sm">
            KPIs, isolation readiness, champion/challenger, cutover gate — only for model types registered for this bank.
          </p>
        </div>
        <button
          type="button"
          onClick={load}
          disabled={loading}
          className="px-3 py-1.5 rounded border border-slate-600 text-sm uppercase text-slate-300 disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Loading…">Refresh</BusyLabel>
        </button>
      </div>
      {err && <div className="rounded border border-amber-600/50 bg-amber-500/10 px-3 py-2 text-sm text-amber-700">{err}</div>}
      <div className="grid md:grid-cols-2 gap-3">
        {fraudModelRegistered && kpiGrid("Fraud model KPIs", fraudKpi, "")}
        {careModelRegistered && kpiGrid("Care model KPIs", careKpi, "border-cyan-500/40")}
      </div>
      <div className="grid md:grid-cols-2 gap-3">
        {fraudModelRegistered && isoRow("Fraud", isoFraud)}
        {careModelRegistered && isoRow("Care", isoCare)}
      </div>
      <div className="grid md:grid-cols-2 gap-3">
        {fraudModelRegistered && ccRow("Fraud", ccFraud)}
        {careModelRegistered && ccRow("Care", ccCare)}
      </div>
      <div className="grid md:grid-cols-2 gap-3">
        {fraudModelRegistered && vsPanel("Fraud", ccFraud)}
        {careModelRegistered && vsPanel("Care", ccCare)}
      </div>
      {guardrailsPanel()}
      <div className="grid md:grid-cols-2 gap-3">
        {fraudModelRegistered && gateRow("Fraud", gateFraud)}
        {careModelRegistered && gateRow("Care", gateCare)}
      </div>
    </div>
  );
}


export default TenantObservabilityPanel;
