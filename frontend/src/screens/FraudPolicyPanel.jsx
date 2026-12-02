import { useState, useEffect } from "react";
import { API_BASE } from "../config";
import ModelRegistryGateNotice from "../components/ModelRegistryGateNotice";

function FraudPolicyPanel({ adminFetch, platformTenantId, platformTenantName, fraudModelRegistered, tenantRegLoading, onOpenModelRegistry }) {
  const PRESETS = {
    STRICT: {
      label: "Strict",
      note: "Higher friction, lower fraud loss. Escalates faster to OTP/BLOCK.",
      values: {
        model_weight: "0.50",
        iso_weight: "0.20",
        rule_weight: "0.20",
        network_weight: "0.10",
        fraud_block_threshold: "0.75",
        fraud_otp_threshold: "0.50",
        limited_approval_max_amount: "100",
        limited_approval_max_txn_1h: "2",
        limited_approval_escalate_ratio: "0.85",
        limited_approval_escalate_network_risk: "0.50",
        approve_max_amount: "200",
        approve_max_txn_1h: "3",
        request_otp_block_amount: "1200",
        request_otp_block_txn_1h: "8",
        request_otp_block_network_risk: "0.75",
        velocity_zscore_threshold: "2.0",
        challenged_txn_1h_threshold: "3",
        heuristic_amount_threshold: "20000",
        heuristic_velocity_1h_threshold: "6",
        heuristic_suspicious_countries: "XX,RU,KP,IR",
        dynamic_threshold_enabled: true,
        dynamic_threshold_min_samples: "300",
        dynamic_threshold_block_percentile: "0.98",
        dynamic_threshold_otp_percentile: "0.90",
        shadow_mode: false,
        kill_switch: false,
      },
    },
    BALANCED: {
      label: "Balanced",
      note: "Model-first defaults. Overrides are mostly neutral unless you tighten them.",
      values: {
        model_weight: "0.50",
        iso_weight: "0.20",
        rule_weight: "0.20",
        network_weight: "0.10",
        fraud_block_threshold: "0.80",
        fraud_otp_threshold: "0.55",
        limited_approval_max_amount: "250",
        limited_approval_max_txn_1h: "4",
        limited_approval_escalate_ratio: "0.90",
        limited_approval_escalate_network_risk: "0.60",
        approve_max_amount: "1000000",
        approve_max_txn_1h: "1000",
        request_otp_block_amount: "1000000",
        request_otp_block_txn_1h: "1000",
        request_otp_block_network_risk: "0.99",
        velocity_zscore_threshold: "2.0",
        challenged_txn_1h_threshold: "3",
        heuristic_amount_threshold: "50000",
        heuristic_velocity_1h_threshold: "10",
        heuristic_suspicious_countries: "XX,RU,KP,IR",
        dynamic_threshold_enabled: true,
        dynamic_threshold_min_samples: "300",
        dynamic_threshold_block_percentile: "0.98",
        dynamic_threshold_otp_percentile: "0.90",
        shadow_mode: false,
        kill_switch: false,
      },
    },
    LENIENT: {
      label: "Lenient",
      note: "Lower friction, higher fraud risk tolerance.",
      values: {
        model_weight: "0.50",
        iso_weight: "0.20",
        rule_weight: "0.20",
        network_weight: "0.10",
        fraud_block_threshold: "0.85",
        fraud_otp_threshold: "0.65",
        limited_approval_max_amount: "500",
        limited_approval_max_txn_1h: "8",
        limited_approval_escalate_ratio: "0.95",
        limited_approval_escalate_network_risk: "0.75",
        approve_max_amount: "900",
        approve_max_txn_1h: "12",
        request_otp_block_amount: "3500",
        request_otp_block_txn_1h: "18",
        request_otp_block_network_risk: "0.92",
        velocity_zscore_threshold: "2.2",
        challenged_txn_1h_threshold: "4",
        heuristic_amount_threshold: "80000",
        heuristic_velocity_1h_threshold: "14",
        heuristic_suspicious_countries: "XX,RU,KP,IR",
        dynamic_threshold_enabled: true,
        dynamic_threshold_min_samples: "300",
        dynamic_threshold_block_percentile: "0.98",
        dynamic_threshold_otp_percentile: "0.90",
        shadow_mode: false,
        kill_switch: false,
      },
    },
    LOCKDOWN: {
      label: "Lockdown",
      note: "Emergency mode: kill switch on, all scores force BLOCK.",
      values: {
        model_weight: "0.50",
        iso_weight: "0.20",
        rule_weight: "0.20",
        network_weight: "0.10",
        fraud_block_threshold: "0.80",
        fraud_otp_threshold: "0.55",
        limited_approval_max_amount: "50",
        limited_approval_max_txn_1h: "1",
        limited_approval_escalate_ratio: "0.80",
        limited_approval_escalate_network_risk: "0.40",
        approve_max_amount: "50",
        approve_max_txn_1h: "1",
        request_otp_block_amount: "100",
        request_otp_block_txn_1h: "1",
        request_otp_block_network_risk: "0.30",
        velocity_zscore_threshold: "1.4",
        challenged_txn_1h_threshold: "1",
        heuristic_amount_threshold: "20000",
        heuristic_velocity_1h_threshold: "4",
        heuristic_suspicious_countries: "XX,RU,KP,IR",
        dynamic_threshold_enabled: true,
        dynamic_threshold_min_samples: "300",
        dynamic_threshold_block_percentile: "0.98",
        dynamic_threshold_otp_percentile: "0.90",
        shadow_mode: false,
        kill_switch: true,
      },
    },
  };
  const [tenantId, setTenantId] = useState("");
  useEffect(() => {
    if (platformTenantId) setTenantId(platformTenantId);
  }, [platformTenantId]);
  const [policy, setPolicy] = useState(null);
  const [preset, setPreset] = useState("BALANCED");
  const [form, setForm] = useState({
    model_weight: "",
    iso_weight: "",
    rule_weight: "",
    network_weight: "",
    fraud_block_threshold: "",
    fraud_otp_threshold: "",
    shadow_mode: false,
    kill_switch: false,
    limited_approval_max_amount: "",
    limited_approval_max_txn_1h: "",
    limited_approval_escalate_ratio: "",
    limited_approval_escalate_network_risk: "",
    approve_max_amount: "",
    approve_max_txn_1h: "",
    request_otp_block_amount: "",
    request_otp_block_txn_1h: "",
    request_otp_block_network_risk: "",
    velocity_zscore_threshold: "",
    challenged_txn_1h_threshold: "",
    heuristic_amount_threshold: "",
    heuristic_velocity_1h_threshold: "",
    heuristic_suspicious_countries: "",
    dynamic_threshold_enabled: true,
    dynamic_threshold_min_samples: "",
    dynamic_threshold_block_percentile: "",
    dynamic_threshold_otp_percentile: "",
  });
  const [loading, setLoading] = useState(false);
  const [loadingPolicy, setLoadingPolicy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const velocityZ = parseFloat(form?.velocity_zscore_threshold || "");
  const challenged1h = parseInt(form?.challenged_txn_1h_threshold || "", 10);
  const velocityZState = Number.isNaN(velocityZ)
    ? "unset"
    : velocityZ < 1.8
      ? "aggressive"
      : velocityZ > 2.6
        ? "lax"
        : "recommended";
  const challengedState = Number.isNaN(challenged1h)
    ? "unset"
    : challenged1h < 2
      ? "aggressive"
      : challenged1h > 5
        ? "lax"
        : "recommended";
  const guardrailTone =
    velocityZState === "aggressive" || challengedState === "aggressive"
      ? "border-amber-500/50 bg-amber-500/10 text-amber-700"
      : velocityZState === "lax" || challengedState === "lax"
        ? "border-rose-500/50 bg-rose-500/10 text-rose-700"
        : "border-emerald-500/50 bg-emerald-500/10 text-emerald-700";
  const velocityChipTone =
    velocityZState === "recommended"
      ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700"
      : velocityZState === "aggressive"
        ? "border-amber-500/50 bg-amber-500/10 text-amber-700"
        : velocityZState === "lax"
          ? "border-rose-500/50 bg-rose-500/10 text-rose-700"
          : "border-slate-600 bg-slate-900 text-slate-300";
  const challengedChipTone =
    challengedState === "recommended"
      ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700"
      : challengedState === "aggressive"
        ? "border-amber-500/50 bg-amber-500/10 text-amber-700"
        : challengedState === "lax"
          ? "border-rose-500/50 bg-rose-500/10 text-rose-700"
          : "border-slate-600 bg-slate-900 text-slate-300";
  const velocityStateLabel =
    velocityZState === "recommended"
      ? "Recommended"
      : velocityZState === "aggressive"
        ? "Too aggressive"
        : velocityZState === "lax"
          ? "Too lax"
          : "Unset";
  const challengedStateLabel =
    challengedState === "recommended"
      ? "Recommended"
      : challengedState === "aggressive"
        ? "Too aggressive"
        : challengedState === "lax"
          ? "Too lax"
          : "Unset";
  const guardrailMessage =
    velocityZState === "aggressive" || challengedState === "aggressive"
      ? "Current setup may increase false positives and customer friction."
      : velocityZState === "lax" || challengedState === "lax"
        ? "Current setup may let fraud bursts pass before challenge."
        : "Current setup is in recommended production range.";

  async function loadPolicy() {
    if (!tenantId) return;
    setLoadingPolicy(true);
    setError(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/tenants/${tenantId}/fraud-policy`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setPolicy(data);
      setForm({
        model_weight: data.model_weight != null ? String(data.model_weight) : "",
        iso_weight: data.iso_weight != null ? String(data.iso_weight) : "",
        rule_weight: data.rule_weight != null ? String(data.rule_weight) : "",
        network_weight: data.network_weight != null ? String(data.network_weight) : "",
        fraud_block_threshold: data.fraud_block_threshold != null ? String(data.fraud_block_threshold) : "",
        fraud_otp_threshold: data.fraud_otp_threshold != null ? String(data.fraud_otp_threshold) : "",
        shadow_mode: !!data.shadow_mode,
        kill_switch: !!data.kill_switch,
        limited_approval_max_amount: data.limited_approval_max_amount != null ? String(data.limited_approval_max_amount) : "",
        limited_approval_max_txn_1h: data.limited_approval_max_txn_1h != null ? String(data.limited_approval_max_txn_1h) : "",
        limited_approval_escalate_ratio: data.limited_approval_escalate_ratio != null ? String(data.limited_approval_escalate_ratio) : "",
        limited_approval_escalate_network_risk: data.limited_approval_escalate_network_risk != null ? String(data.limited_approval_escalate_network_risk) : "",
        approve_max_amount: data.approve_max_amount != null ? String(data.approve_max_amount) : "",
        approve_max_txn_1h: data.approve_max_txn_1h != null ? String(data.approve_max_txn_1h) : "",
        request_otp_block_amount: data.request_otp_block_amount != null ? String(data.request_otp_block_amount) : "",
        request_otp_block_txn_1h: data.request_otp_block_txn_1h != null ? String(data.request_otp_block_txn_1h) : "",
        request_otp_block_network_risk: data.request_otp_block_network_risk != null ? String(data.request_otp_block_network_risk) : "",
        velocity_zscore_threshold: data.velocity_zscore_threshold != null ? String(data.velocity_zscore_threshold) : "",
        challenged_txn_1h_threshold: data.challenged_txn_1h_threshold != null ? String(data.challenged_txn_1h_threshold) : "",
        heuristic_amount_threshold: data.heuristic_amount_threshold != null ? String(data.heuristic_amount_threshold) : "",
        heuristic_velocity_1h_threshold: data.heuristic_velocity_1h_threshold != null ? String(data.heuristic_velocity_1h_threshold) : "",
        heuristic_suspicious_countries: Array.isArray(data.heuristic_suspicious_countries)
          ? data.heuristic_suspicious_countries.join(",")
          : "",
        dynamic_threshold_enabled:
          data.dynamic_threshold_enabled != null ? !!data.dynamic_threshold_enabled : true,
        dynamic_threshold_min_samples: data.dynamic_threshold_min_samples != null ? String(data.dynamic_threshold_min_samples) : "",
        dynamic_threshold_block_percentile: data.dynamic_threshold_block_percentile != null ? String(data.dynamic_threshold_block_percentile) : "",
        dynamic_threshold_otp_percentile: data.dynamic_threshold_otp_percentile != null ? String(data.dynamic_threshold_otp_percentile) : "",
      });
    } catch (err) {
      setError(err.message || "Failed to load policy");
    } finally {
      setLoadingPolicy(false);
    }
  }

  async function savePolicy(e) {
    e.preventDefault();
    if (!tenantId) return;
    setLoading(true);
    setError(null);
    setSaved(false);
    try {
      const payload = {};
      if (form.model_weight !== "") payload.model_weight = parseFloat(form.model_weight);
      if (form.iso_weight !== "") payload.iso_weight = parseFloat(form.iso_weight);
      if (form.rule_weight !== "") payload.rule_weight = parseFloat(form.rule_weight);
      if (form.network_weight !== "") payload.network_weight = parseFloat(form.network_weight);
      if (form.fraud_block_threshold !== "") payload.fraud_block_threshold = parseFloat(form.fraud_block_threshold);
      if (form.fraud_otp_threshold !== "") payload.fraud_otp_threshold = parseFloat(form.fraud_otp_threshold);
      payload.shadow_mode = form.shadow_mode;
      payload.kill_switch = form.kill_switch;
      if (form.limited_approval_max_amount !== "") payload.limited_approval_max_amount = parseFloat(form.limited_approval_max_amount);
      if (form.limited_approval_max_txn_1h !== "") payload.limited_approval_max_txn_1h = parseFloat(form.limited_approval_max_txn_1h);
      if (form.limited_approval_escalate_ratio !== "") payload.limited_approval_escalate_ratio = parseFloat(form.limited_approval_escalate_ratio);
      if (form.limited_approval_escalate_network_risk !== "") payload.limited_approval_escalate_network_risk = parseFloat(form.limited_approval_escalate_network_risk);
      if (form.approve_max_amount !== "") payload.approve_max_amount = parseFloat(form.approve_max_amount);
      if (form.approve_max_txn_1h !== "") payload.approve_max_txn_1h = parseFloat(form.approve_max_txn_1h);
      if (form.request_otp_block_amount !== "") payload.request_otp_block_amount = parseFloat(form.request_otp_block_amount);
      if (form.request_otp_block_txn_1h !== "") payload.request_otp_block_txn_1h = parseFloat(form.request_otp_block_txn_1h);
      if (form.request_otp_block_network_risk !== "") payload.request_otp_block_network_risk = parseFloat(form.request_otp_block_network_risk);
      if (form.velocity_zscore_threshold !== "") payload.velocity_zscore_threshold = parseFloat(form.velocity_zscore_threshold);
      if (form.challenged_txn_1h_threshold !== "") payload.challenged_txn_1h_threshold = parseInt(form.challenged_txn_1h_threshold, 10);
      if (form.heuristic_amount_threshold !== "") payload.heuristic_amount_threshold = parseFloat(form.heuristic_amount_threshold);
      if (form.heuristic_velocity_1h_threshold !== "") payload.heuristic_velocity_1h_threshold = parseInt(form.heuristic_velocity_1h_threshold, 10);
      if (form.heuristic_suspicious_countries !== "") {
        payload.heuristic_suspicious_countries = form.heuristic_suspicious_countries
          .split(",")
          .map((s) => s.trim().toUpperCase())
          .filter(Boolean);
      }
      payload.dynamic_threshold_enabled = form.dynamic_threshold_enabled;
      if (form.dynamic_threshold_min_samples !== "") payload.dynamic_threshold_min_samples = parseInt(form.dynamic_threshold_min_samples, 10);
      if (form.dynamic_threshold_block_percentile !== "") payload.dynamic_threshold_block_percentile = parseFloat(form.dynamic_threshold_block_percentile);
      if (form.dynamic_threshold_otp_percentile !== "") payload.dynamic_threshold_otp_percentile = parseFloat(form.dynamic_threshold_otp_percentile);
      const res = await adminFetch(`${API_BASE}/api/v1/admin/tenants/${tenantId}/fraud-policy`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      // 202: the change loosens protection, so it was filed for a second person to approve
      // (Security & crisis screen) instead of being applied.
      if (res.status === 202 && data?.detail?.code === "SECOND_APPROVAL_REQUIRED") {
        const weakens = (data.detail.weakens || []).join("; ");
        setError(
          `Sent for second approval — nothing has changed yet. ${data.detail.message}` +
            (weakens ? ` (${weakens})` : "") +
            " A colleague can approve it under Security & crisis."
        );
        return;
      }
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : data?.detail?.message || res.statusText);
      setPolicy(data);
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } catch (err) {
      setError(err.message || "Failed to save");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (tenantId && fraudModelRegistered) loadPolicy();
  }, [tenantId, fraudModelRegistered]);

  if (platformTenantId && tenantRegLoading) {
    return (
      <div className="p-8">
        <p className="text-slate-500 text-2xs tracking-wider mb-4 uppercase">Fraud policy &amp; training</p>
        <p className="text-sm text-slate-400">Checking model registration…</p>
      </div>
    );
  }

  if (platformTenantId && !fraudModelRegistered) {
    return (
      <div className="p-8">
        <p className="text-slate-500 text-2xs tracking-wider mb-4 uppercase">Fraud policy &amp; training</p>
        <ModelRegistryGateNotice
          title="Fraud policy is not available yet"
          body="Fraud policy configures thresholds for a deployed fraud model. Register at least one fraud model for this bank in Model registry first; then you can load and edit policy here."
          onOpenRegistry={onOpenModelRegistry}
        />
      </div>
    );
  }

  return (
    <div className="p-8">
      <p className="text-slate-500 text-2xs tracking-wider mb-4 uppercase">Fraud policy &amp; training</p>
      <div className="space-y-4">
        <div className="rounded border border-slate-800 bg-slate-900/40 px-3 py-2 text-xs text-slate-400">
          {tenantId ? <>Bank policy loaded from selected bank: <span className="text-slate-200">{platformTenantName || tenantId}</span></> : "Select a bank at login to load policy."}
        </div>
        {error && (
          <div className="rounded-lg border border-red-500/50 bg-red-500/10 px-4 py-2 text-sm text-red-600">{error}</div>
        )}
        {policy != null && (
          <form onSubmit={savePolicy} className="space-y-5 rounded-xl border border-slate-700 bg-slate-900/60 p-5">
            <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/5 p-3">
              <label className="block text-2xs text-cyan-600 uppercase mb-1">Policy preset</label>
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={preset}
                  onChange={(e) => setPreset(e.target.value)}
                  className="rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
                >
                  {Object.entries(PRESETS).map(([k, p]) => (
                    <option key={k} value={k}>{p.label}</option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={() => setForm((f) => ({ ...f, ...PRESETS[preset].values }))}
                  className="px-3 py-2 rounded border border-cyan-400/70 text-xs text-cyan-700 hover:bg-cyan-500/10"
                >
                  Apply preset
                </button>
                <span className="text-xs text-slate-400">{PRESETS[preset].note}</span>
              </div>
            </div>
            <div className="rounded-xl border border-slate-700/90 bg-slate-950/40 p-4 space-y-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center rounded border border-slate-500/60 bg-slate-800/70 px-2 py-0.5 text-xs font-bold tracking-wider text-slate-200">GLOBAL</span>
              <div className="text-sm font-semibold text-slate-100">Global model mix & thresholds</div>
            </div>
            <div className="text-xs text-slate-400">Core model blending and base thresholds.</div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Model weight</label>
                <input type="number" step="0.01" value={form.model_weight} onChange={(e) => setForm((f) => ({ ...f, model_weight: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">ISO weight</label>
                <input type="number" step="0.01" value={form.iso_weight} onChange={(e) => setForm((f) => ({ ...f, iso_weight: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Rule weight</label>
                <input type="number" step="0.01" value={form.rule_weight} onChange={(e) => setForm((f) => ({ ...f, rule_weight: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Network weight</label>
                <input type="number" step="0.01" value={form.network_weight} onChange={(e) => setForm((f) => ({ ...f, network_weight: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Block threshold</label>
                <input type="number" step="0.01" value={form.fraud_block_threshold} onChange={(e) => setForm((f) => ({ ...f, fraud_block_threshold: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">OTP threshold</label>
                <input type="number" step="0.01" value={form.fraud_otp_threshold} onChange={(e) => setForm((f) => ({ ...f, fraud_otp_threshold: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
            </div>
            </div>
            <div className="rounded-xl border border-fuchsia-500/35 bg-fuchsia-500/5 p-4 space-y-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center rounded border border-fuchsia-400/70 bg-fuchsia-500/10 px-2 py-0.5 text-xs font-bold tracking-wider text-fuchsia-700">VELOCITY</span>
              <div className="text-sm font-bold text-fuchsia-700">ADAPTIVE VELOCITY CONTROLS</div>
            </div>
            <div className="text-xs text-fuchsia-700/70">Tune anomaly sensitivity to customer baseline and retry pressure.</div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              <div className={`rounded-md border px-2.5 py-1.5 text-xs ${velocityChipTone}`}>
                <span className="font-semibold">Velocity z-score:</span> {velocityStateLabel} <span className="opacity-80">(recommended 1.8 - 2.6)</span>
              </div>
              <div className={`rounded-md border px-2.5 py-1.5 text-xs ${challengedChipTone}`}>
                <span className="font-semibold">Challenged / 1h:</span> {challengedStateLabel} <span className="opacity-80">(recommended 2 - 5)</span>
              </div>
            </div>
            <div className={`rounded-md border px-3 py-2 text-xs ${guardrailTone}`}>
              {guardrailMessage}
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Velocity z-score threshold</label>
                <input type="number" step="0.1" value={form.velocity_zscore_threshold} onChange={(e) => setForm((f) => ({ ...f, velocity_zscore_threshold: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Challenged txn / 1h threshold</label>
                <input type="number" step="1" value={form.challenged_txn_1h_threshold} onChange={(e) => setForm((f) => ({ ...f, challenged_txn_1h_threshold: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mt-2">
              <div className="md:col-span-1">
                <label className="block text-2xs text-slate-500 uppercase mb-1">Heuristic amount threshold</label>
                <input type="number" step="1" value={form.heuristic_amount_threshold} onChange={(e) => setForm((f) => ({ ...f, heuristic_amount_threshold: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div className="md:col-span-1">
                <label className="block text-2xs text-slate-500 uppercase mb-1">Heuristic velocity 1h</label>
                <input type="number" step="1" value={form.heuristic_velocity_1h_threshold} onChange={(e) => setForm((f) => ({ ...f, heuristic_velocity_1h_threshold: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div className="md:col-span-1">
                <label className="block text-2xs text-slate-500 uppercase mb-1">Heuristic suspicious countries</label>
                <input type="text" value={form.heuristic_suspicious_countries} onChange={(e) => setForm((f) => ({ ...f, heuristic_suspicious_countries: e.target.value }))} placeholder="XX,RU,KP,IR" className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
            </div>
            <div className="mt-3">
              <label className="flex items-center gap-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={form.dynamic_threshold_enabled}
                  onChange={(e) => setForm((f) => ({ ...f, dynamic_threshold_enabled: e.target.checked }))}
                  className="rounded border-slate-600"
                />
                Rolling percentile thresholds (segment + country + channel)
              </label>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mt-2">
                <div>
                  <label className="block text-2xs text-slate-500 uppercase mb-1">Min samples</label>
                  <input
                    type="number"
                    step="1"
                    value={form.dynamic_threshold_min_samples}
                    disabled={!form.dynamic_threshold_enabled}
                    onChange={(e) => setForm((f) => ({ ...f, dynamic_threshold_min_samples: e.target.value }))}
                    className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm disabled:opacity-50"
                  />
                </div>
                <div>
                  <label className="block text-2xs text-slate-500 uppercase mb-1">Block percentile</label>
                  <input
                    type="number"
                    step="0.01"
                    value={form.dynamic_threshold_block_percentile}
                    disabled={!form.dynamic_threshold_enabled}
                    onChange={(e) => setForm((f) => ({ ...f, dynamic_threshold_block_percentile: e.target.value }))}
                    className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm disabled:opacity-50"
                  />
                </div>
                <div>
                  <label className="block text-2xs text-slate-500 uppercase mb-1">OTP percentile</label>
                  <input
                    type="number"
                    step="0.01"
                    value={form.dynamic_threshold_otp_percentile}
                    disabled={!form.dynamic_threshold_enabled}
                    onChange={(e) => setForm((f) => ({ ...f, dynamic_threshold_otp_percentile: e.target.value }))}
                    className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm disabled:opacity-50"
                  />
                </div>
              </div>
            </div>
            </div>

            <div className="rounded-xl border border-emerald-500/35 bg-emerald-500/5 p-4 space-y-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center rounded border border-emerald-400/70 bg-emerald-500/10 px-2 py-0.5 text-xs font-bold tracking-wider text-emerald-700">APPROVE</span>
              <div className="text-sm font-bold text-emerald-700">APPROVE DECISION CONTROLS</div>
            </div>
            <div className="text-xs text-emerald-700/70">Escalate APPROVE to OTP only when caps are exceeded.</div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Approve max amount</label>
                <input type="number" step="1" value={form.approve_max_amount} onChange={(e) => setForm((f) => ({ ...f, approve_max_amount: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Approve max txn / 1h</label>
                <input type="number" step="1" value={form.approve_max_txn_1h} onChange={(e) => setForm((f) => ({ ...f, approve_max_txn_1h: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
            </div>
            </div>

            <div className="rounded-xl border border-amber-500/35 bg-amber-500/5 p-4 space-y-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center rounded border border-amber-400/70 bg-amber-500/10 px-2 py-0.5 text-xs font-bold tracking-wider text-amber-700">OTP</span>
              <div className="text-sm font-bold text-amber-700">REQUEST_OTP DECISION CONTROLS</div>
            </div>
            <div className="text-xs text-amber-700/70">Escalate OTP challenges to BLOCK under hard-risk gates.</div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">OTP-&gt;BLOCK amount cap</label>
                <input type="number" step="1" value={form.request_otp_block_amount} onChange={(e) => setForm((f) => ({ ...f, request_otp_block_amount: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">OTP-&gt;BLOCK txn / 1h cap</label>
                <input type="number" step="1" value={form.request_otp_block_txn_1h} onChange={(e) => setForm((f) => ({ ...f, request_otp_block_txn_1h: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">OTP-&gt;BLOCK network risk</label>
                <input type="number" step="0.01" value={form.request_otp_block_network_risk} onChange={(e) => setForm((f) => ({ ...f, request_otp_block_network_risk: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
            </div>
            </div>

            <div className="rounded-xl border border-cyan-500/35 bg-cyan-500/5 p-4 space-y-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center rounded border border-cyan-400/70 bg-cyan-500/10 px-2 py-0.5 text-xs font-bold tracking-wider text-cyan-700">LIMITED</span>
              <div className="text-sm font-bold text-cyan-700">LIMITED_APPROVAL DECISION CONTROLS</div>
            </div>
            <div className="text-xs text-cyan-700/70">Caps and escalation for medium-risk approvals.</div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Limited max amount</label>
                <input type="number" step="1" value={form.limited_approval_max_amount} onChange={(e) => setForm((f) => ({ ...f, limited_approval_max_amount: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Limited max txn / 1h</label>
                <input type="number" step="1" value={form.limited_approval_max_txn_1h} onChange={(e) => setForm((f) => ({ ...f, limited_approval_max_txn_1h: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Limited escalate ratio</label>
                <input type="number" step="0.01" value={form.limited_approval_escalate_ratio} onChange={(e) => setForm((f) => ({ ...f, limited_approval_escalate_ratio: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
              <div>
                <label className="block text-2xs text-slate-500 uppercase mb-1">Limited network risk threshold</label>
                <input type="number" step="0.01" value={form.limited_approval_escalate_network_risk} onChange={(e) => setForm((f) => ({ ...f, limited_approval_escalate_network_risk: e.target.value }))} className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm" />
              </div>
            </div>
            </div>
            <div className="rounded-xl border border-slate-700/90 bg-slate-950/40 p-4 space-y-3">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center rounded border border-slate-500/60 bg-slate-800/70 px-2 py-0.5 text-xs font-bold tracking-wider text-slate-200">OPS</span>
              <div className="text-sm font-semibold text-slate-100">Operational switches</div>
            </div>
            {form.kill_switch && (
              <div className="rounded-md border border-red-500/60 bg-red-500/10 px-3 py-2 text-xs font-semibold text-red-700">
                Kill switch is ON: all transfers will be blocked regardless of other fields.
              </div>
            )}
            <label className="flex items-center gap-2 text-xs text-slate-300">
              <input type="checkbox" checked={form.shadow_mode} onChange={(e) => setForm((f) => ({ ...f, shadow_mode: e.target.checked }))} className="rounded border-slate-600" />
              Shadow mode
            </label>
            <label className="flex items-center gap-2 text-xs text-amber-600 font-medium">
              <input type="checkbox" checked={form.kill_switch} onChange={(e) => setForm((f) => ({ ...f, kill_switch: e.target.checked }))} className="rounded border-slate-600" />
              Kill switch (force BLOCK for all transactions)
            </label>
            </div>
            <button type="submit" disabled={loading} className="px-4 py-2 rounded-md border border-blue-500 bg-blue-500/10 text-blue-700 text-xs tracking-wider uppercase disabled:opacity-50">
              {loading ? "Saving…" : saved ? "Saved" : "Save policy"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}


export default FraudPolicyPanel;
