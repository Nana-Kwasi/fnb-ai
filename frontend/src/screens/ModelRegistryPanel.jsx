import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";

const REGISTRY_DEFAULT_ARTIFACT_URI = {
  fraud: "models/fraud",
  care: "app/ml/models/care_intent_model.joblib",
};


function defaultRegistryArtifactUri(mt) {
  return REGISTRY_DEFAULT_ARTIFACT_URI[mt] || REGISTRY_DEFAULT_ARTIFACT_URI.fraud;
}


function ModelRegistryPanel({ adminFetch, platformTenantId }) {
  const [modelType, setModelType] = useState(
    () => localStorage.getItem("bankai_registry_model_type") || "fraud",
  );
  const [entries, setEntries] = useState([]);
  const [mappers, setMappers] = useState([]);
  const [calibrations, setCalibrations] = useState([]);
  const [traces, setTraces] = useState([]);
  const [rollbackEvents, setRollbackEvents] = useState([]);
  const [promotionEvents, setPromotionEvents] = useState([]);
  const [modelKpis, setModelKpis] = useState(null);
  const [finetuneRuns, setFinetuneRuns] = useState([]);
  const [championChallengerKpi, setChampionChallengerKpi] = useState(null);
  const [championChallengerKpi72h, setChampionChallengerKpi72h] = useState(null);
  const [isolationReadiness, setIsolationReadiness] = useState(null);
  const [cutoverGate, setCutoverGate] = useState(null);
  const [jobRuns, setJobRuns] = useState([]);
  const [jobRunNameFilter, setJobRunNameFilter] = useState("");
  const [jobRunStatusFilter, setJobRunStatusFilter] = useState("all");
  const [jobRunLimit, setJobRunLimit] = useState("30");
  const [cutoverRunning, setCutoverRunning] = useState(false);
  const [guardrailRunning, setGuardrailRunning] = useState(false);
  const [evaluatorRunning, setEvaluatorRunning] = useState(false);
  const [challengerPolicy, setChallengerPolicy] = useState(null);
  const [policyForm, setPolicyForm] = useState({
    min_compared: "",
    max_block_rate_delta: "",
    max_otp_rate_delta: "",
    max_disagree_rate: "",
    cooldown_hours: "",
    candidate_min_age_hours: "",
  });
  const [eligibility, setEligibility] = useState(null);
  const [finetuneForm, setFinetuneForm] = useState({
    upload_id: "",
    candidate_version: "",
    artifact_uri: "",
    auto_activate: false,
  });
  const [traceRouteFilter, setTraceRouteFilter] = useState(
    () => localStorage.getItem("bankai_trace_route_filter") || "all",
  );
  const [traceTimeWindow, setTraceTimeWindow] = useState(null);
  const [prefsNotice, setPrefsNotice] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [registryForm, setRegistryForm] = useState(() => ({
    version: "",
    artifact_uri: defaultRegistryArtifactUri(localStorage.getItem("bankai_registry_model_type") || "fraud"),
    feature_contract_version: "v1",
    mapper_version: "v1",
    status: "shadow",
  }));
  const [mapperForm, setMapperForm] = useState({
    mapper_version: "",
    contract_version: "v1",
    mapping_json: "{}",
    is_active: true,
  });
  const [calibrationForm, setCalibrationForm] = useState({
    model_version: "",
    calibration_version: "",
    method: "platt",
    params_json: '{"a":1.0,"b":0.0}',
    status: "shadow",
  });
  const [mapperDryRunRaw, setMapperDryRunRaw] = useState("{}");
  const [mapperDryRunOut, setMapperDryRunOut] = useState(null);
  const [mapperTesting, setMapperTesting] = useState(false);

  const activeMapper = Array.isArray(mappers) ? mappers.find((m) => m.is_active) : null;
  const activeModel = Array.isArray(entries) ? entries.find((e) => e.status === "active") : null;
  const routeCounts = traces.reduce(
    (acc, t) => {
      const src = String(t?.trace_json?.route_source || "").toLowerCase();
      if (src === "tenant") acc.tenant += 1;
      else if (src === "global") acc.global += 1;
      else if (src === "fallback") acc.fallback += 1;
      return acc;
    },
    { tenant: 0, global: 0, fallback: 0 },
  );
  const filteredTraces = traces.filter((t) => {
    if (traceRouteFilter === "all") return true;
    const routeOk = String(t?.trace_json?.route_source || "").toLowerCase() === traceRouteFilter;
    if (!routeOk) return false;
    if (!traceTimeWindow) return true;
    const ts = new Date(t?.created_at || "").getTime();
    if (!Number.isFinite(ts)) return false;
    return ts > Number(traceTimeWindow.start) && ts <= Number(traceTimeWindow.end);
  });
  const strictReady = Boolean(platformTenantId && activeModel && activeMapper);
  const fraudSamplePayload = JSON.stringify(
    {
      txn: {
        transaction_id: "txn-1001",
        account_id: "acct-7781",
        amount: 245.75,
        currency: "USD",
        channel: "mobile_app",
        device_id: "ios-445",
        ip_address: "197.210.1.40",
        merchant_id: "mid-4421",
        location_country: "GH",
        tx_timestamp: "2026-03-13T10:12:03Z",
        velocity_1h: 2,
      },
    },
    null,
    2,
  );
  const careSamplePayload = JSON.stringify(
    {
      care: {
        session_id: "sess-009",
        customer_id: "cust-225",
        message_text: "I was charged twice for the same transfer.",
        channel: "mobile_app",
        language: "en",
        intent_metadata: { priority: "high" },
        message_ts: "2026-03-13T10:12:03Z",
      },
    },
    null,
    2,
  );

  useEffect(() => {
    localStorage.setItem("bankai_trace_route_filter", traceRouteFilter);
  }, [traceRouteFilter]);
  useEffect(() => {
    localStorage.setItem("bankai_registry_model_type", modelType);
  }, [modelType]);

  function resetPanelPreferences() {
    localStorage.removeItem("bankai_registry_model_type");
    localStorage.removeItem("bankai_trace_route_filter");
    setModelType("fraud");
    setTraceRouteFilter("all");
    setPrefsNotice(true);
    setTimeout(() => setPrefsNotice(false), 1800);
  }

  function loadSamplePayload() {
    setMapperDryRunRaw(modelType === "fraud" ? fraudSamplePayload : careSamplePayload);
  }

  const toErr = (val, fallback) => {
    if (typeof val === "string" && val.trim()) return val;
    if (Array.isArray(val)) return val.map((x) => (typeof x === "string" ? x : JSON.stringify(x))).join("; ");
    if (val && typeof val === "object") {
      if (typeof val.detail === "string") return val.detail;
      return JSON.stringify(val);
    }
    return fallback;
  };

  async function loadAll() {
    if (!platformTenantId) return;
    setLoading(true);
    setError(null);
    try {
      const qRegistry = new URLSearchParams({
        tenant_id: platformTenantId,
        model_type: modelType,
        limit: "80",
      }).toString();
      const qMapper = new URLSearchParams({
        tenant_id: platformTenantId,
        model_type: modelType,
        limit: "80",
      }).toString();
      const qTrace = new URLSearchParams({
        tenant_id: platformTenantId,
        model_type: modelType,
        limit: "120",
      }).toString();
      const qCal = new URLSearchParams({
        tenant_id: platformTenantId,
        model_type: modelType,
        limit: "50",
      }).toString();
      const qRollback = new URLSearchParams({
        event_type: "MODEL_AUTO_ROLLBACK",
        tenant_id: platformTenantId,
        limit: "20",
      }).toString();
      const qPromotion = new URLSearchParams({
        event_type: "MODEL_AUTO_PROMOTED",
        tenant_id: platformTenantId,
        limit: "20",
      }).toString();
      const qRuns = new URLSearchParams({
        model_type: modelType,
        tenant_id: platformTenantId,
        limit: "40",
      }).toString();
      const [r1, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, r12, r13, r14, r15] = await Promise.all([
        adminFetch(`${API_BASE}/api/v1/admin/model-registry?${qRegistry}`),
        adminFetch(`${API_BASE}/api/v1/admin/tenant-mappers?${qMapper}`),
        adminFetch(`${API_BASE}/api/v1/admin/inference-trace?${qTrace}`),
        adminFetch(`${API_BASE}/api/v1/admin/calibration?${qCal}`),
        adminFetch(`${API_BASE}/api/v1/admin/audit/events?${qRollback}`),
        adminFetch(`${API_BASE}/api/v1/admin/training/${modelType}/tenant-eligibility?tenant_id=${encodeURIComponent(platformTenantId)}&min_rows_required=500`),
        adminFetch(`${API_BASE}/api/v1/admin/training/uploads?${qRuns}`),
        adminFetch(`${API_BASE}/api/v1/admin/monitoring/champion-challenger?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=${encodeURIComponent(modelType)}&window_hours=24`),
        adminFetch(`${API_BASE}/api/v1/admin/audit/events?${qPromotion}`),
        adminFetch(`${API_BASE}/api/v1/admin/monitoring/challenger-policy?tenant_id=${encodeURIComponent(platformTenantId)}`),
        adminFetch(`${API_BASE}/api/v1/admin/monitoring/champion-challenger?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=${encodeURIComponent(modelType)}&window_hours=72`),
        adminFetch(`${API_BASE}/api/v1/admin/monitoring/model-kpis?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=${encodeURIComponent(modelType)}&days=30`),
        adminFetch(`${API_BASE}/api/v1/admin/monitoring/isolation-readiness?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=${encodeURIComponent(modelType)}`),
        adminFetch(`${API_BASE}/api/v1/admin/monitoring/cutover-gate?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=${encodeURIComponent(modelType)}`),
        adminFetch(
          `${API_BASE}/api/v1/admin/monitoring/job-runs?${new URLSearchParams({
            limit: String(Math.max(1, Number(jobRunLimit) || 30)),
            ...(jobRunNameFilter.trim() ? { job_name: jobRunNameFilter.trim() } : {}),
            ...(jobRunStatusFilter !== "all" ? { status: jobRunStatusFilter } : {}),
          }).toString()}`
        ),
      ]);
      const [d1, d2, d3, d4, d5, d6, d7, d8, d9, d10, d11, d12, d13, d14, d15] = await Promise.all([
        r1.json().catch(() => []),
        r2.json().catch(() => []),
        r3.json().catch(() => []),
        r4.json().catch(() => []),
        r5.json().catch(() => []),
        r6.json().catch(() => ({})),
        r7.json().catch(() => []),
        r8.json().catch(() => ({})),
        r9.json().catch(() => []),
        r10.json().catch(() => ({})),
        r11.json().catch(() => ({})),
        r12.json().catch(() => ({})),
        r13.json().catch(() => ({})),
        r14.json().catch(() => ({})),
        r15.json().catch(() => []),
      ]);
      if (!r1.ok) throw new Error(toErr(d1, "Failed to load model registry"));
      if (!r2.ok) throw new Error(toErr(d2, "Failed to load tenant mappers"));
      if (!r3.ok) throw new Error(toErr(d3, "Failed to load inference traces"));
      if (!r4.ok) throw new Error(toErr(d4, "Failed to load calibrations"));
      setEntries(Array.isArray(d1) ? d1 : []);
      setMappers(Array.isArray(d2) ? d2 : []);
      setTraces(Array.isArray(d3) ? d3 : []);
      setCalibrations(Array.isArray(d4) ? d4 : []);
      setRollbackEvents(Array.isArray(d5) ? d5 : []);
      setEligibility(r6 && typeof d6 === "object" ? d6 : null);
      setFinetuneRuns(Array.isArray(d7) ? d7 : []);
      setChampionChallengerKpi(r8.ok && d8 && typeof d8 === "object" ? d8 : null);
      setPromotionEvents(Array.isArray(d9) ? d9 : []);
      setChallengerPolicy(r10.ok && d10 && typeof d10 === "object" ? d10 : null);
      setChampionChallengerKpi72h(r11.ok && d11 && typeof d11 === "object" ? d11 : null);
      setModelKpis(r12.ok && d12 && typeof d12 === "object" ? d12 : null);
      setIsolationReadiness(r13.ok && d13 && typeof d13 === "object" ? d13 : null);
      setCutoverGate(r14.ok && d14 && typeof d14 === "object" ? d14 : null);
      setJobRuns(Array.isArray(d15) ? d15 : []);
    } catch (e) {
      setError(e.message || "Failed to load");
      setEntries([]);
      setMappers([]);
      setCalibrations([]);
      setTraces([]);
      setRollbackEvents([]);
      setEligibility(null);
      setFinetuneRuns([]);
      setChampionChallengerKpi(null);
      setPromotionEvents([]);
      setChallengerPolicy(null);
      setChampionChallengerKpi72h(null);
      setModelKpis(null);
      setIsolationReadiness(null);
      setCutoverGate(null);
      setJobRuns([]);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, [platformTenantId, modelType, jobRunNameFilter, jobRunStatusFilter, jobRunLimit]);

  useEffect(() => {
    setRegistryForm((f) => {
      const t = f.artifact_uri.trim();
      if (!t) return { ...f, artifact_uri: defaultRegistryArtifactUri(modelType) };
      const known = new Set(Object.values(REGISTRY_DEFAULT_ARTIFACT_URI));
      if (known.has(t)) return { ...f, artifact_uri: defaultRegistryArtifactUri(modelType) };
      return f;
    });
  }, [modelType]);

  async function createRegistryEntry(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    setError(null);
    const payload = {
      tenant_id: platformTenantId,
      model_type: modelType,
      version: registryForm.version.trim(),
      artifact_uri: registryForm.artifact_uri.trim(),
      feature_contract_version: registryForm.feature_contract_version.trim() || "v1",
      mapper_version: registryForm.mapper_version.trim() || "v1",
      status: registryForm.status,
      metadata_json: {},
    };
    const r = await adminFetch(`${API_BASE}/api/v1/admin/model-registry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to create model entry"));
      return;
    }
    setRegistryForm((f) => ({
      ...f,
      version: "",
      artifact_uri: defaultRegistryArtifactUri(modelType),
    }));
    await loadAll();
  }

  async function activateModel(entryId) {
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/model-registry/${encodeURIComponent(entryId)}/activate`, {
      method: "POST",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to activate model"));
      return;
    }
    await loadAll();
  }

  async function rollbackModel(entryId) {
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/model-registry/${encodeURIComponent(entryId)}/rollback`, {
      method: "POST",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to rollback model"));
      return;
    }
    await loadAll();
  }

  async function promoteModel(entryId) {
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/model-registry/${encodeURIComponent(entryId)}/promote`, {
      method: "POST",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to promote model"));
      return;
    }
    await loadAll();
  }

  async function pauseModel(entryId) {
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/model-registry/${encodeURIComponent(entryId)}/pause`, {
      method: "POST",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to pause model"));
      return;
    }
    await loadAll();
  }

  async function createMapper(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    setError(null);
    let mappingJson = {};
    try {
      mappingJson = mapperForm.mapping_json?.trim() ? JSON.parse(mapperForm.mapping_json) : {};
    } catch {
      setError("Mapper JSON is invalid.");
      return;
    }
    const payload = {
      tenant_id: platformTenantId,
      model_type: modelType,
      mapper_version: mapperForm.mapper_version.trim(),
      contract_version: mapperForm.contract_version.trim() || "v1",
      mapping_json: mappingJson,
      is_active: !!mapperForm.is_active,
    };
    const r = await adminFetch(`${API_BASE}/api/v1/admin/tenant-mappers`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to create mapper"));
      return;
    }
    setMapperForm((f) => ({ ...f, mapper_version: "", mapping_json: "{}" }));
    await loadAll();
  }

  async function validateMapperDraft() {
    setError(null);
    setMapperDryRunOut(null);
    let mappingJson = {};
    try {
      mappingJson = mapperForm.mapping_json?.trim() ? JSON.parse(mapperForm.mapping_json) : {};
    } catch {
      setError("Mapper JSON is invalid.");
      return;
    }
    setMapperTesting(true);
    try {
      const r = await adminFetch(`${API_BASE}/api/v1/admin/tenant-mappers/validate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model_type: modelType,
          contract_version: mapperForm.contract_version || "v1",
          mapping_json: mappingJson,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(toErr(d, "Mapper validation failed"));
      setMapperDryRunOut({ mode: "validate", ...d });
    } catch (e) {
      setError(e.message || "Mapper validation failed");
    } finally {
      setMapperTesting(false);
    }
  }

  async function dryRunMapperDraft() {
    setError(null);
    setMapperDryRunOut(null);
    let mappingJson = {};
    let rawPayload = {};
    try {
      mappingJson = mapperForm.mapping_json?.trim() ? JSON.parse(mapperForm.mapping_json) : {};
      rawPayload = mapperDryRunRaw?.trim() ? JSON.parse(mapperDryRunRaw) : {};
    } catch {
      setError("Mapper JSON or raw payload JSON is invalid.");
      return;
    }
    setMapperTesting(true);
    try {
      const r = await adminFetch(`${API_BASE}/api/v1/admin/tenant-mappers/dry-run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model_type: modelType,
          contract_version: mapperForm.contract_version || "v1",
          mapping_json: mappingJson,
          raw_payload: rawPayload,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(toErr(d, "Mapper dry-run failed"));
      setMapperDryRunOut({ mode: "dry-run", ...d });
    } catch (e) {
      setError(e.message || "Mapper dry-run failed");
    } finally {
      setMapperTesting(false);
    }
  }

  async function activateMapper(mapperId) {
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/tenant-mappers/${encodeURIComponent(mapperId)}/activate`, {
      method: "POST",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to activate mapper"));
      return;
    }
    await loadAll();
  }

  async function createCalibration(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    setError(null);
    let paramsJson = {};
    try {
      paramsJson = calibrationForm.params_json?.trim() ? JSON.parse(calibrationForm.params_json) : {};
    } catch {
      setError("Calibration params JSON is invalid.");
      return;
    }
    const r = await adminFetch(`${API_BASE}/api/v1/admin/calibration`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tenant_id: platformTenantId,
        model_type: modelType,
        model_version: calibrationForm.model_version.trim(),
        calibration_version: calibrationForm.calibration_version.trim(),
        method: calibrationForm.method,
        params_json: paramsJson,
        status: calibrationForm.status,
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to create calibration"));
      return;
    }
    setCalibrationForm((f) => ({ ...f, calibration_version: "", params_json: '{"a":1.0,"b":0.0}' }));
    await loadAll();
  }

  async function activateCalibration(id) {
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/calibration/${encodeURIComponent(id)}/activate`, {
      method: "POST",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to activate calibration"));
      return;
    }
    await loadAll();
  }

  async function runGuardrailsNow() {
    setGuardrailRunning(true);
    setError(null);
    try {
      const r = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/model-guardrails/run`, { method: "POST" });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(toErr(d, "Failed to run guardrails"));
      await loadAll();
    } catch (e) {
      setError(e.message || "Failed to run guardrails");
    } finally {
      setGuardrailRunning(false);
    }
  }

  async function runChallengerEvaluatorNow() {
    setEvaluatorRunning(true);
    setError(null);
    try {
      const r = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/challenger-evaluator/run`, { method: "POST" });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(toErr(d, "Failed to run challenger evaluator"));
      await loadAll();
    } catch (e) {
      setError(e.message || "Failed to run challenger evaluator");
    } finally {
      setEvaluatorRunning(false);
    }
  }

  async function runCutoverExecute() {
    if (!platformTenantId) return;
    setCutoverRunning(true);
    setError(null);
    try {
      const r = await adminFetch(
        `${API_BASE}/api/v1/admin/monitoring/cutover-execute?tenant_id=${encodeURIComponent(platformTenantId)}&model_type=${encodeURIComponent(modelType)}`,
        { method: "POST" },
      );
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(toErr(d, "Failed to execute cutover"));
      if (!d.executed) throw new Error((d.blockers || []).join(" | ") || "Cutover blocked by gate");
      await loadAll();
    } catch (e) {
      setError(e.message || "Failed to execute cutover");
    } finally {
      setCutoverRunning(false);
    }
  }

  async function copyText(value) {
    const text = String(value || "").trim();
    if (!text) return;
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return;
      }
    } catch {
      // fall through to legacy copy
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "absolute";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    } catch {
      // ignore copy failures
    }
  }

  async function saveChallengerPolicy(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    setError(null);
    const payload = {};
    ["min_compared", "max_block_rate_delta", "max_otp_rate_delta", "max_disagree_rate", "cooldown_hours", "candidate_min_age_hours"].forEach((k) => {
      const raw = String(policyForm[k] || "").trim();
      if (!raw) return;
      const v = Number(raw);
      if (!Number.isNaN(v)) payload[k] = v;
    });
    const r = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/challenger-policy?tenant_id=${encodeURIComponent(platformTenantId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to save challenger policy"));
      return;
    }
    await loadAll();
  }

  async function resetChallengerPolicy() {
    if (!platformTenantId) return;
    setError(null);
    const r = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/challenger-policy?tenant_id=${encodeURIComponent(platformTenantId)}`, {
      method: "DELETE",
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(toErr(d, "Failed to reset challenger policy"));
      return;
    }
    setPolicyForm({
      min_compared: "",
      max_block_rate_delta: "",
      max_otp_rate_delta: "",
      max_disagree_rate: "",
      cooldown_hours: "",
      candidate_min_age_hours: "",
    });
    await loadAll();
  }

  const disagreeTrend = (() => {
    const now = Date.now();
    const buckets = [];
    for (let i = 11; i >= 0; i -= 1) {
      const end = now - i * 6 * 60 * 60 * 1000;
      const start = end - 6 * 60 * 60 * 1000;
      buckets.push({ start, end, total: 0, disagree: 0 });
    }
    (traces || []).forEach((t) => {
      const ts = new Date(t.created_at || "").getTime();
      if (!Number.isFinite(ts)) return;
      const champ = String(t?.decision || "").toUpperCase();
      const cand = String(t?.trace_json?.mapper_validation?.shadow?.candidate_decision || "").toUpperCase();
      if (!champ || !cand) return;
      const b = buckets.find((x) => ts > x.start && ts <= x.end);
      if (!b) return;
      b.total += 1;
      if (champ !== cand) b.disagree += 1;
    });
    return buckets.map((b) => ({
      start: b.start,
      end: b.end,
      total: b.total,
      disagree: b.disagree,
      rate: b.total > 0 ? b.disagree / b.total : 0,
    }));
  })();
  const sparkPoints = disagreeTrend
    .map((v, i) => `${(i / Math.max(1, disagreeTrend.length - 1)) * 100},${100 - Math.max(0, Math.min(1, v.rate)) * 100}`)
    .join(" ");
  const latestDisagreeRate = disagreeTrend.length > 0 ? Number(disagreeTrend[disagreeTrend.length - 1].rate || 0) : 0;
  const sparkColor =
    latestDisagreeRate >= 0.25 ? "#f43f5e" : latestDisagreeRate >= 0.12 ? "#f59e0b" : "#22d3ee";

  async function startTenantFineTune(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    setError(null);
    try {
      const fd = new FormData();
      fd.append("tenant_id", platformTenantId);
      fd.append("upload_id", finetuneForm.upload_id.trim());
      fd.append("candidate_version", finetuneForm.candidate_version.trim());
      fd.append("artifact_uri", finetuneForm.artifact_uri.trim());
      fd.append("auto_activate", finetuneForm.auto_activate ? "true" : "false");
      const r = await adminFetch(`${API_BASE}/api/v1/admin/training/${modelType}/tenant-finetune/start`, {
        method: "POST",
        body: fd,
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(toErr(d, "Failed to start tenant fine-tune"));
      await loadAll();
    } catch (e2) {
      setError(e2.message || "Failed to start tenant fine-tune");
    }
  }

  function useLatestTrainedUpload() {
    const latest = (finetuneRuns || []).find((r) => r.status === "TRAINED");
    if (!latest?.id) {
      setError("No TRAINED upload found for this tenant/model yet.");
      return;
    }
    setFinetuneForm((f) => ({
      ...f,
      upload_id: latest.id,
      candidate_version: f.candidate_version || `${modelType}-tenant-${new Date().toISOString().slice(0, 10).replace(/-/g, "")}`,
    }));
  }

  return (
    <div className="space-y-6">
      <p className="text-slate-400 text-2xs tracking-wider uppercase">Model registry & mapper routing</p>
      {!platformTenantId && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs text-amber-700/90">
          Select a bank at login to manage registry and mappers.
        </div>
      )}
      {platformTenantId && !activeMapper && (
        <div className="rounded-lg border border-rose-500/50 bg-rose-500/10 p-3 text-xs text-rose-700">
          No active {modelType} mapper for this tenant. If strict mapper enforcement is enabled, scoring will be rejected.
        </div>
      )}
      {platformTenantId && (
        <div
          className={`rounded-lg border p-3 text-xs ${
            strictReady
              ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700"
              : "border-amber-500/50 bg-amber-500/10 text-amber-700"
          }`}
        >
          Strict-mode readiness:{" "}
          <span className="font-semibold">{strictReady ? "Ready" : "Not ready"}</span>
          {" · "}
          active model: <span className="font-semibold">{activeModel ? "yes" : "no"}</span>
          {" · "}
          active mapper: <span className="font-semibold">{activeMapper ? "yes" : "no"}</span>
        </div>
      )}
      {error && <div className="rounded-lg border border-rose-500/50 bg-rose-500/10 p-3 text-xs text-rose-700">{error}</div>}
      {prefsNotice && (
        <div className="rounded-lg border border-cyan-500/50 bg-cyan-500/10 p-3 text-xs text-cyan-700">
          Panel preferences reset.
        </div>
      )}

      <div className="flex items-center gap-3">
        <label className="text-xs text-slate-400 uppercase tracking-wider">Model type</label>
        <select
          value={modelType}
          onChange={(e) => setModelType(e.target.value)}
          className="rounded border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-200"
        >
          <option value="fraud">fraud</option>
          <option value="care">care</option>
        </select>
        <button
          type="button"
          onClick={loadAll}
          disabled={!platformTenantId || loading}
          className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Loading…">Refresh</BusyLabel>
        </button>
        <button
          type="button"
          onClick={resetPanelPreferences}
          className="px-3 py-1.5 rounded border border-slate-700 text-xs text-slate-300 hover:bg-slate-800"
        >
          Reset panel prefs
        </button>
        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            onClick={() => setTraceRouteFilter("tenant")}
            className={`px-2 py-1 rounded border text-xs ${
              traceRouteFilter === "tenant"
                ? "ring-1 ring-emerald-400/60 border-emerald-500/80 bg-emerald-500/10 text-emerald-700"
                : routeCounts.tenant > 0
                  ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700"
                  : "border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            tenant: {routeCounts.tenant}
          </button>
          <button
            type="button"
            onClick={() => setTraceRouteFilter("global")}
            className={`px-2 py-1 rounded border text-xs ${
              traceRouteFilter === "global"
                ? "ring-1 ring-amber-400/60 border-amber-500/80 bg-amber-500/10 text-amber-700"
                : routeCounts.global > 0
                  ? "border-amber-500/50 bg-amber-500/10 text-amber-700"
                  : "border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            global: {routeCounts.global}
          </button>
          <button
            type="button"
            onClick={() => setTraceRouteFilter("fallback")}
            className={`px-2 py-1 rounded border text-xs ${
              traceRouteFilter === "fallback"
                ? "ring-1 ring-rose-400/60 border-rose-500/80 bg-rose-500/10 text-rose-700"
                : routeCounts.fallback > 0
                  ? "border-rose-500/50 bg-rose-500/10 text-rose-700"
                  : "border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            fallback: {routeCounts.fallback}
          </button>
          <button
            type="button"
            onClick={() => setTraceRouteFilter("all")}
            className={`px-2 py-1 rounded border text-xs ${
              traceRouteFilter === "all"
                ? "ring-1 ring-cyan-400/60 border-cyan-500/80 bg-cyan-500/10 text-cyan-700"
                : "border-slate-700 bg-slate-900 text-slate-300"
            }`}
          >
            all: {traces.length}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        <form onSubmit={createRegistryEntry} className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
          <p className="text-xs text-slate-400 uppercase tracking-wider">Create model entry</p>
          <input
            required
            value={registryForm.version}
            onChange={(e) => setRegistryForm((f) => ({ ...f, version: e.target.value }))}
            placeholder="version (e.g. fraud-v3.2.1)"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <input
            required
            value={registryForm.artifact_uri}
            onChange={(e) => setRegistryForm((f) => ({ ...f, artifact_uri: e.target.value }))}
            placeholder="Folder or file: models/fraud | s3://bucket/prefix | file:///abs/path"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <p className="text-xs text-slate-500">
            Fraud: directory containing lgb_fraud.txt (and optional isolation_forest.joblib). Care: path to care_intent_model.joblib.
            Defaults pre-filled for local bundles; change for per-tenant S3 or another path.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <input
              value={registryForm.feature_contract_version}
              onChange={(e) => setRegistryForm((f) => ({ ...f, feature_contract_version: e.target.value }))}
              placeholder="contract version"
              className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
            />
            <input
              value={registryForm.mapper_version}
              onChange={(e) => setRegistryForm((f) => ({ ...f, mapper_version: e.target.value }))}
              placeholder="mapper version"
              className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
            />
            <select
              value={registryForm.status}
              onChange={(e) => setRegistryForm((f) => ({ ...f, status: e.target.value }))}
              className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
            >
              <option value="shadow">shadow</option>
              <option value="active">active</option>
              <option value="disabled">disabled</option>
            </select>
          </div>
          <button
            type="submit"
            disabled={!platformTenantId}
            className="px-4 py-2 rounded bg-cyan-500/90 text-white text-xs font-semibold uppercase tracking-wider disabled:opacity-50"
          >
            Create entry
          </button>
        </form>

        <form onSubmit={createMapper} className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
          <p className="text-xs text-slate-400 uppercase tracking-wider">Create mapper</p>
          <input
            required
            value={mapperForm.mapper_version}
            onChange={(e) => setMapperForm((f) => ({ ...f, mapper_version: e.target.value }))}
            placeholder="mapper version (e.g. mapper-v7)"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <input
            value={mapperForm.contract_version}
            onChange={(e) => setMapperForm((f) => ({ ...f, contract_version: e.target.value }))}
            placeholder="contract version"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <textarea
            value={mapperForm.mapping_json}
            onChange={(e) => setMapperForm((f) => ({ ...f, mapping_json: e.target.value }))}
            placeholder='{"amount":"txn.amount","currency":"txn.ccy"}'
            className="w-full h-28 rounded border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono"
          />
          <textarea
            value={mapperDryRunRaw}
            onChange={(e) => setMapperDryRunRaw(e.target.value)}
            placeholder='Dry-run raw payload JSON, e.g. {"txn":{"amount":120}}'
            className="w-full h-24 rounded border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono"
          />
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={loadSamplePayload}
              className="px-3 py-1.5 rounded border border-slate-600 text-slate-200 text-xs uppercase"
            >
              Use sample payload
            </button>
            <button
              type="button"
              onClick={validateMapperDraft}
              disabled={mapperTesting}
              className="px-3 py-1.5 rounded border border-indigo-600/70 text-indigo-700 text-xs uppercase disabled:opacity-50"
            >
              {mapperTesting ? "Running..." : "Validate mapper"}
            </button>
            <button
              type="button"
              onClick={dryRunMapperDraft}
              disabled={mapperTesting}
              className="px-3 py-1.5 rounded border border-amber-600/70 text-amber-700 text-xs uppercase disabled:opacity-50"
            >
              {mapperTesting ? "Running..." : "Dry-run"}
            </button>
          </div>
          {mapperDryRunOut && (
            <div className="rounded border border-slate-700 bg-slate-950/60 p-2 text-xs">
              <div className={`${mapperDryRunOut.valid ? "text-emerald-600" : "text-rose-600"}`}>
                {mapperDryRunOut.mode === "dry-run" ? "Dry-run" : "Validate"}: {mapperDryRunOut.valid ? "valid" : "invalid"}
              </div>
              {Array.isArray(mapperDryRunOut.errors) && mapperDryRunOut.errors.length > 0 && (
                <div className="mt-1 text-rose-600">{mapperDryRunOut.errors.join(" | ")}</div>
              )}
              {mapperDryRunOut.canonical_payload && (
                <pre className="mt-2 max-h-44 overflow-auto rounded bg-slate-950 p-2 text-xs text-slate-300">
                  {JSON.stringify(mapperDryRunOut.canonical_payload, null, 2)}
                </pre>
              )}
            </div>
          )}
          <label className="flex items-center gap-2 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={mapperForm.is_active}
              onChange={(e) => setMapperForm((f) => ({ ...f, is_active: e.target.checked }))}
            />
            Activate immediately
          </label>
          <button
            type="submit"
            disabled={!platformTenantId}
            className="px-4 py-2 rounded bg-emerald-500/90 text-white text-xs font-semibold uppercase tracking-wider disabled:opacity-50"
          >
            Create mapper
          </button>
        </form>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        <form onSubmit={createCalibration} className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
          <p className="text-xs text-slate-400 uppercase tracking-wider">Calibration & guardrails</p>
          {eligibility && (
            <div className={`rounded border p-2 text-xs ${eligibility.eligible ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700" : "border-amber-500/50 bg-amber-500/10 text-amber-700"}`}>
              Fine-tune eligibility ({modelType}): {eligibility.eligible ? "eligible" : "not eligible"} · rows {eligibility.rows_available}/{eligibility.min_rows_required}
            </div>
          )}
          <input
            required
            value={calibrationForm.model_version}
            onChange={(e) => setCalibrationForm((f) => ({ ...f, model_version: e.target.value }))}
            placeholder="model version (must match active model)"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <input
              required
              value={calibrationForm.calibration_version}
              onChange={(e) => setCalibrationForm((f) => ({ ...f, calibration_version: e.target.value }))}
              placeholder="calibration version"
              className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
            />
            <select value={calibrationForm.method} onChange={(e) => setCalibrationForm((f) => ({ ...f, method: e.target.value }))} className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm">
              <option value="none">none</option>
              <option value="platt">platt</option>
              <option value="isotonic">isotonic</option>
            </select>
            <select value={calibrationForm.status} onChange={(e) => setCalibrationForm((f) => ({ ...f, status: e.target.value }))} className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm">
              <option value="shadow">shadow</option>
              <option value="active">active</option>
              <option value="disabled">disabled</option>
            </select>
          </div>
          <textarea value={calibrationForm.params_json} onChange={(e) => setCalibrationForm((f) => ({ ...f, params_json: e.target.value }))} className="w-full h-20 rounded border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono" />
          <div className="flex gap-2">
            <button type="submit" className="px-4 py-2 rounded bg-indigo-500/90 text-white text-xs font-semibold uppercase tracking-wider">Create calibration</button>
            <button type="button" onClick={runGuardrailsNow} disabled={guardrailRunning} className="px-4 py-2 rounded border border-rose-500/50 text-rose-700 text-xs font-semibold uppercase tracking-wider disabled:opacity-50">
              <BusyLabel busy={guardrailRunning} busyText="Running…">Run guardrails now</BusyLabel>
            </button>
            <button type="button" onClick={runChallengerEvaluatorNow} disabled={evaluatorRunning} className="px-4 py-2 rounded border border-emerald-500/50 text-emerald-700 text-xs font-semibold uppercase tracking-wider disabled:opacity-50">
              <BusyLabel busy={evaluatorRunning} busyText="Running…">Run challenger evaluator</BusyLabel>
            </button>
          </div>
          {challengerPolicy && (
            <div className="rounded border border-slate-700 bg-slate-950/50 p-2 text-xs text-slate-300">
              Auto-promote policy: {challengerPolicy.enabled ? "enabled" : "disabled"} · window {challengerPolicy.window_hours}h · min compared {challengerPolicy.min_compared} · max block delta {Number(challengerPolicy.max_block_rate_delta).toFixed(4)} · max otp delta {Number(challengerPolicy.max_otp_rate_delta).toFixed(4)} · max disagree {Number(challengerPolicy.max_disagree_rate).toFixed(4)} · cooldown {challengerPolicy.cooldown_hours}h · min-age {challengerPolicy.candidate_min_age_hours}h
            </div>
          )}
          <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
            <input value={policyForm.min_compared} onChange={(e) => setPolicyForm((f) => ({ ...f, min_compared: e.target.value }))} placeholder="min compared" className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs" />
            <input value={policyForm.max_block_rate_delta} onChange={(e) => setPolicyForm((f) => ({ ...f, max_block_rate_delta: e.target.value }))} placeholder="max block delta" className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs" />
            <input value={policyForm.max_otp_rate_delta} onChange={(e) => setPolicyForm((f) => ({ ...f, max_otp_rate_delta: e.target.value }))} placeholder="max otp delta" className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs" />
            <input value={policyForm.max_disagree_rate} onChange={(e) => setPolicyForm((f) => ({ ...f, max_disagree_rate: e.target.value }))} placeholder="max disagree" className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs" />
            <input value={policyForm.cooldown_hours} onChange={(e) => setPolicyForm((f) => ({ ...f, cooldown_hours: e.target.value }))} placeholder="cooldown hours" className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs" />
            <input value={policyForm.candidate_min_age_hours} onChange={(e) => setPolicyForm((f) => ({ ...f, candidate_min_age_hours: e.target.value }))} placeholder="candidate min-age hours" className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs" />
            <button type="button" onClick={(e) => saveChallengerPolicy(e)} className="px-3 py-1.5 rounded border border-cyan-500/50 text-cyan-700 text-xs uppercase">Save tenant override</button>
            <button type="button" onClick={resetChallengerPolicy} className="px-3 py-1.5 rounded border border-slate-600 text-slate-300 text-xs uppercase">Reset to global</button>
          </div>
        </form>

        <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
          <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Calibrations</div>
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
                <th className="p-3">Version</th>
                <th className="p-3">Method</th>
                <th className="p-3">Status</th>
                <th className="p-3">Created</th>
                <th className="p-3">Action</th>
              </tr>
            </thead>
            <tbody>
              {calibrations.length === 0 && <tr><td colSpan={5} className="p-4 text-slate-500">No calibrations yet.</td></tr>}
              {calibrations.map((c) => (
                <tr key={c.id} className="border-b border-slate-800/70">
                  <td className="p-3 text-slate-200">{c.calibration_version}</td>
                  <td className="p-3">{c.method}</td>
                  <td className="p-3">{c.status}</td>
                  <td className="p-3 text-slate-400">{c.created_at ? new Date(c.created_at).toLocaleString() : "—"}</td>
                  <td className="p-3"><button type="button" onClick={() => activateCalibration(c.id)} disabled={c.status === "active"} className="px-2 py-1 rounded border border-indigo-500/50 text-indigo-700 disabled:opacity-50">Activate</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <form onSubmit={startTenantFineTune} className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
        <p className="text-xs text-slate-400 uppercase tracking-wider">Phase 3 tenant fine-tune start</p>
        <button
          type="button"
          onClick={useLatestTrainedUpload}
          className="px-3 py-1.5 rounded border border-slate-700 text-slate-200 text-xs uppercase"
        >
          Use latest trained upload
        </button>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
          <input
            required
            value={finetuneForm.upload_id}
            onChange={(e) => setFinetuneForm((f) => ({ ...f, upload_id: e.target.value }))}
            placeholder="tenant upload_id"
            className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <input
            required
            value={finetuneForm.candidate_version}
            onChange={(e) => setFinetuneForm((f) => ({ ...f, candidate_version: e.target.value }))}
            placeholder={`${modelType}-tenant-vX`}
            className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <input
            required
            value={finetuneForm.artifact_uri}
            onChange={(e) => setFinetuneForm((f) => ({ ...f, artifact_uri: e.target.value }))}
            placeholder="artifact_uri (s3://... or file://...)"
            className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
        </div>
        <label className="flex items-center gap-2 text-xs text-slate-300">
          <input
            type="checkbox"
            checked={finetuneForm.auto_activate}
            onChange={(e) => setFinetuneForm((f) => ({ ...f, auto_activate: e.target.checked }))}
          />
          Auto-activate candidate immediately
        </label>
        <button type="submit" className="px-4 py-2 rounded bg-fuchsia-500/90 text-white text-xs font-semibold uppercase tracking-wider">
          Start tenant fine-tune
        </button>
      </form>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Fine-tune runs ({modelType})</div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Upload</th>
              <th className="p-3">Status</th>
              <th className="p-3">Rows</th>
              <th className="p-3">Trained at</th>
              <th className="p-3">Error</th>
            </tr>
          </thead>
          <tbody>
            {finetuneRuns.length === 0 && <tr><td colSpan={5} className="p-4 text-slate-500">No fine-tune runs yet.</td></tr>}
            {finetuneRuns.map((r) => (
              <tr key={r.id} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-200">{r.id}</td>
                <td className="p-3">
                  <span
                    className={`px-2 py-0.5 rounded border text-2xs uppercase tracking-wider ${
                      r.status === "TRAINED"
                        ? "border-emerald-500/60 bg-emerald-500/10 text-emerald-700"
                        : r.status === "TRAINING"
                          ? "border-cyan-500/60 bg-cyan-500/10 text-cyan-700"
                          : r.status === "FAILED"
                            ? "border-rose-500/60 bg-rose-500/10 text-rose-700"
                            : "border-slate-500/60 bg-slate-900/35 text-slate-200"
                    }`}
                  >
                    {r.status === "TRAINED"
                      ? "Ready"
                      : r.status === "TRAINING"
                        ? "Training"
                        : r.status === "FAILED"
                          ? "Failed"
                          : r.status === "UPLOADED"
                            ? "Queued"
                            : r.status}
                  </span>
                </td>
                <td className="p-3">{r.row_count}</td>
                <td className="p-3 text-slate-400">{r.last_retrained_at ? new Date(r.last_retrained_at).toLocaleString() : "—"}</td>
                <td className="p-3 text-rose-600">{r.last_error || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Model entries</div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Version</th>
              <th className="p-3">Status</th>
              <th className="p-3">Contract</th>
              <th className="p-3">Mapper</th>
              <th className="p-3">Created</th>
              <th className="p-3">Actions</th>
            </tr>
          </thead>
          <tbody>
            {entries.length === 0 && (
              <tr>
                <td colSpan={6} className="p-4 text-slate-500">No model entries yet.</td>
              </tr>
            )}
            {entries.map((row) => (
              <tr key={row.id} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-200">{row.version}</td>
                <td className="p-3">{row.status}</td>
                <td className="p-3">{row.feature_contract_version}</td>
                <td className="p-3">{row.mapper_version}</td>
                <td className="p-3 text-slate-400">{row.created_at ? new Date(row.created_at).toLocaleString() : "—"}</td>
                <td className="p-3">
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => activateModel(row.id)}
                      className="px-2 py-1 rounded border border-cyan-500/50 text-cyan-700"
                    >
                      Activate
                    </button>
                    <button
                      type="button"
                      onClick={() => rollbackModel(row.id)}
                      className="px-2 py-1 rounded border border-amber-500/50 text-amber-700"
                    >
                      Force rollback
                    </button>
                    {row.status !== "active" && (
                      <>
                        <button
                          type="button"
                          onClick={() => promoteModel(row.id)}
                          className="px-2 py-1 rounded border border-emerald-500/50 text-emerald-700"
                        >
                          Promote
                        </button>
                        <button
                          type="button"
                          onClick={() => pauseModel(row.id)}
                          className="px-2 py-1 rounded border border-slate-600 text-slate-300"
                        >
                          Pause
                        </button>
                      </>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
        <p className="text-xs text-slate-400 uppercase tracking-wider mb-3">Champion vs challenger (24h)</p>
        {!championChallengerKpi ? (
          <p className="text-xs text-slate-500">No comparison data yet.</p>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-slate-400">Compared traces</div>
              <div className="text-slate-100 mt-1">{championChallengerKpi.compared_traces}/{championChallengerKpi.total_traces}</div>
              <div className="text-slate-500 mt-1">Disagree: {championChallengerKpi.disagree_rate != null ? `${(Number(championChallengerKpi.disagree_rate) * 100).toFixed(2)}%` : "—"}</div>
              <div className="text-slate-500">72h disagree: {championChallengerKpi72h?.disagree_rate != null ? `${(Number(championChallengerKpi72h.disagree_rate) * 100).toFixed(2)}%` : "—"}</div>
              <div className="mt-2 rounded border border-slate-700 bg-slate-950 p-1">
                <svg viewBox="0 0 100 100" className="w-full h-12">
                  <polyline fill="none" stroke={sparkColor} strokeWidth="2.5" points={sparkPoints} />
                  {disagreeTrend.map((b, i) => {
                    const x = (i / Math.max(1, disagreeTrend.length - 1)) * 100;
                    const y = 100 - Math.max(0, Math.min(1, b.rate)) * 100;
                    const s = new Date(b.start).toLocaleString();
                    const e = new Date(b.end).toLocaleString();
                    return (
                      <circle
                        key={`${b.start}-${i}`}
                        cx={x}
                        cy={y}
                        r={traceTimeWindow && Number(traceTimeWindow.start) === Number(b.start) ? "2.6" : "1.8"}
                        fill={sparkColor}
                        className="cursor-pointer"
                        onClick={() => {
                          if (traceTimeWindow && Number(traceTimeWindow.start) === Number(b.start)) {
                            setTraceTimeWindow(null);
                          } else {
                            setTraceTimeWindow({ start: b.start, end: b.end });
                          }
                        }}
                      >
                        <title>{`window: ${s} - ${e}\ncompared: ${b.total}\ndisagree: ${(b.rate * 100).toFixed(2)}%`}</title>
                      </circle>
                    );
                  })}
                </svg>
              </div>
              <div className="mt-1 flex items-center gap-3 text-xs text-slate-400">
                <span className="inline-flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-full bg-cyan-400" /> low (&lt;12%)</span>
                <span className="inline-flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-full bg-amber-400" /> medium (12-25%)</span>
                <span className="inline-flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-full bg-rose-400" /> high (&gt;=25%)</span>
              </div>
              {traceTimeWindow && (
                <div className="mt-1 text-xs text-cyan-600">
                  Trace window filter active: {new Date(traceTimeWindow.start).toLocaleString()} - {new Date(traceTimeWindow.end).toLocaleString()}
                  <button type="button" onClick={() => setTraceTimeWindow(null)} className="ml-2 underline text-cyan-700">clear</button>
                </div>
              )}
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-cyan-600">Champion {championChallengerKpi.champion_model_version || "—"}</div>
              <div className="text-slate-300 mt-1">Block {(Number(championChallengerKpi.champion_block_rate || 0) * 100).toFixed(2)}%</div>
              <div className="text-slate-300">OTP {(Number(championChallengerKpi.champion_otp_rate || 0) * 100).toFixed(2)}%</div>
              <div className="text-slate-300">Approve {(Number(championChallengerKpi.champion_approve_rate || 0) * 100).toFixed(2)}%</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-emerald-600">Challenger {championChallengerKpi.challenger_model_version || "—"}</div>
              <div className="text-slate-300 mt-1">Block {championChallengerKpi.challenger_block_rate != null ? `${(Number(championChallengerKpi.challenger_block_rate) * 100).toFixed(2)}%` : "—"}</div>
              <div className="text-slate-300">OTP {championChallengerKpi.challenger_otp_rate != null ? `${(Number(championChallengerKpi.challenger_otp_rate) * 100).toFixed(2)}%` : "—"}</div>
              <div className="text-slate-300">Approve {championChallengerKpi.challenger_approve_rate != null ? `${(Number(championChallengerKpi.challenger_approve_rate) * 100).toFixed(2)}%` : "—"}</div>
            </div>
          </div>
        )}
      </div>

      {isolationReadiness && (
        <div className={`rounded-xl border p-4 ${isolationReadiness.ready_for_strict_cutover ? "border-emerald-500/50 bg-emerald-500/10" : "border-amber-500/50 bg-amber-500/10"}`}>
          <p className="text-xs uppercase tracking-wider text-slate-300">Isolation readiness</p>
          <p className={`text-sm mt-1 ${isolationReadiness.ready_for_strict_cutover ? "text-emerald-700" : "text-amber-700"}`}>
            {isolationReadiness.ready_for_strict_cutover ? "Ready for strict cutover" : "Not ready for strict cutover"}
          </p>
          <div className="mt-2 grid grid-cols-1 md:grid-cols-3 gap-2 text-xs text-slate-300">
            <div>strict mapper: <span className="font-semibold">{String(isolationReadiness.strict_mapper_enforcement)}</span></div>
            <div>model fallback: <span className="font-semibold">{String(isolationReadiness.allow_model_fallback)}</span></div>
            <div>active model/mapper: <span className="font-semibold">{String(isolationReadiness.has_active_model)}/{String(isolationReadiness.has_active_mapper)}</span></div>
            <div>artifact check: <span className="font-semibold">{isolationReadiness.artifact_check}</span></div>
            <div>artifact exists: <span className="font-semibold">{isolationReadiness.artifact_exists == null ? "unknown" : String(isolationReadiness.artifact_exists)}</span></div>
            <div>model version: <span className="font-semibold">{isolationReadiness.active_model_version || "—"}</span></div>
          </div>
        </div>
      )}

      {cutoverGate && (
        <div className={`rounded-xl border p-4 ${cutoverGate.pass_gate ? "border-emerald-500/50 bg-emerald-500/10" : "border-rose-500/50 bg-rose-500/10"}`}>
          <p className="text-xs uppercase tracking-wider text-slate-300">Production cutover gate</p>
          <p className={`text-sm mt-1 ${cutoverGate.pass_gate ? "text-emerald-700" : "text-rose-700"}`}>
            {cutoverGate.pass_gate ? "PASS" : "BLOCKED"}
          </p>
          <div className="mt-2 text-xs text-slate-300 grid grid-cols-1 md:grid-cols-3 gap-2">
            <div>fallback traces (24h): <span className="font-semibold">{cutoverGate.fallback_trace_count_24h ?? 0}</span></div>
            <div>labeled (30d): <span className="font-semibold">{cutoverGate.latest_labeled_count_30d ?? 0}</span></div>
            <div>precision (30d): <span className="font-semibold">{cutoverGate.latest_precision_30d == null ? "—" : `${(Number(cutoverGate.latest_precision_30d) * 100).toFixed(2)}%`}</span></div>
            <div>last cutover at: <span className="font-semibold">{cutoverGate.last_executed_at ? new Date(cutoverGate.last_executed_at).toLocaleString() : "—"}</span></div>
            <div>
              last cutover by: <span className="font-semibold">{cutoverGate.last_executed_by || "—"}</span>
              {cutoverGate.last_executed_by && (
                <button
                  type="button"
                  onClick={() => copyText(cutoverGate.last_executed_by)}
                  className="ml-2 px-1.5 py-0.5 rounded border border-slate-600 text-2xs text-slate-300 uppercase"
                >
                  Copy
                </button>
              )}
            </div>
          </div>
          {Array.isArray(cutoverGate.blockers) && cutoverGate.blockers.length > 0 && (
            <div className="mt-3">
              <p className="text-2xs uppercase tracking-wider text-rose-700">Blockers</p>
              <ul className="mt-1 list-disc list-inside text-xs text-rose-700 space-y-1">
                {cutoverGate.blockers.map((b, i) => <li key={`b-${i}`}>{b}</li>)}
              </ul>
            </div>
          )}
          {Array.isArray(cutoverGate.warnings) && cutoverGate.warnings.length > 0 && (
            <div className="mt-3">
              <p className="text-2xs uppercase tracking-wider text-amber-700">Warnings</p>
              <ul className="mt-1 list-disc list-inside text-xs text-amber-700 space-y-1">
                {cutoverGate.warnings.map((w, i) => <li key={`w-${i}`}>{w}</li>)}
              </ul>
            </div>
          )}
          <div className="mt-3">
            <button
              type="button"
              onClick={runCutoverExecute}
              disabled={cutoverRunning || !cutoverGate.pass_gate}
              className="px-3 py-1.5 rounded border border-emerald-500/50 text-emerald-700 text-xs uppercase disabled:opacity-50"
            >
              <BusyLabel busy={cutoverRunning} busyText="Executing…">Execute cutover</BusyLabel>
            </button>
          </div>
        </div>
      )}

      {modelKpis && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-3">Labeled quality snapshot (30d)</p>
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3 text-xs">
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-slate-400">Precision</div>
              <div className="text-emerald-600 mt-1">{modelKpis.precision_proxy == null ? "—" : `${(Number(modelKpis.precision_proxy) * 100).toFixed(2)}%`}</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-slate-400">Recall</div>
              <div className="text-cyan-600 mt-1">{modelKpis.recall_proxy == null ? "—" : `${(Number(modelKpis.recall_proxy) * 100).toFixed(2)}%`}</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-slate-400">False positive rate</div>
              <div className="text-rose-600 mt-1">{modelKpis.fpr_proxy == null ? "—" : `${(Number(modelKpis.fpr_proxy) * 100).toFixed(2)}%`}</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-slate-400">Labeled</div>
              <div className="text-slate-100 mt-1">{modelKpis.labeled_count ?? 0}</div>
            </div>
            <div className="rounded border border-slate-700 bg-slate-950/50 p-3">
              <div className="text-slate-400">AUC</div>
              <div className="text-fuchsia-600 mt-1">{modelKpis.auc_proxy == null ? "—" : Number(modelKpis.auc_proxy).toFixed(3)}</div>
            </div>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Recent auto-rollbacks</div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Time</th>
              <th className="p-3">From</th>
              <th className="p-3">To</th>
              <th className="p-3">Block rate</th>
              <th className="p-3">Alert rate</th>
            </tr>
          </thead>
          <tbody>
            {rollbackEvents.length === 0 && <tr><td colSpan={5} className="p-4 text-slate-500">No rollback events yet.</td></tr>}
            {rollbackEvents.map((ev, i) => (
              <tr key={`${ev.created_at}-${i}`} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-400">{ev.created_at ? new Date(ev.created_at).toLocaleString() : "—"}</td>
                <td className="p-3 text-slate-200">{ev?.event_data?.from_model_version || "—"}</td>
                <td className="p-3 text-slate-200">{ev?.event_data?.to_model_version || "—"}</td>
                <td className="p-3">{ev?.event_data?.block_rate != null ? `${(Number(ev.event_data.block_rate) * 100).toFixed(2)}%` : "—"}</td>
                <td className="p-3">{ev?.event_data?.alert_rate != null ? `${(Number(ev.event_data.alert_rate) * 100).toFixed(2)}%` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Recent auto-promotions</div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Time</th>
              <th className="p-3">From</th>
              <th className="p-3">To</th>
              <th className="p-3">Compared</th>
              <th className="p-3">Disagree</th>
              <th className="p-3">Precision delta</th>
            </tr>
          </thead>
          <tbody>
            {promotionEvents.length === 0 && <tr><td colSpan={6} className="p-4 text-slate-500">No auto-promotion events yet.</td></tr>}
            {promotionEvents.map((ev, i) => (
              <tr key={`${ev.created_at}-${i}`} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-400">{ev.created_at ? new Date(ev.created_at).toLocaleString() : "—"}</td>
                <td className="p-3 text-slate-200">{ev?.event_data?.from_model_version || "—"}</td>
                <td className="p-3 text-slate-200">{ev?.event_data?.to_model_version || "—"}</td>
                <td className="p-3">{ev?.event_data?.compared_traces ?? "—"}</td>
                <td className="p-3">{ev?.event_data?.disagree_rate != null ? `${(Number(ev.event_data.disagree_rate) * 100).toFixed(2)}%` : "—"}</td>
                <td className="p-3">
                  {ev?.event_data?.champion_precision != null && ev?.event_data?.challenger_precision != null
                    ? `${((Number(ev.event_data.challenger_precision) - Number(ev.event_data.champion_precision)) * 100).toFixed(2)}%`
                    : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Tenant mappers</div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Version</th>
              <th className="p-3">Contract</th>
              <th className="p-3">Active</th>
              <th className="p-3">Created</th>
              <th className="p-3">Actions</th>
            </tr>
          </thead>
          <tbody>
            {mappers.length === 0 && (
              <tr>
                <td colSpan={5} className="p-4 text-slate-500">No mapper entries yet.</td>
              </tr>
            )}
            {mappers.map((row) => (
              <tr key={row.id} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-200">{row.mapper_version}</td>
                <td className="p-3">{row.contract_version}</td>
                <td className="p-3">{row.is_active ? "yes" : "no"}</td>
                <td className="p-3 text-slate-400">{row.created_at ? new Date(row.created_at).toLocaleString() : "—"}</td>
                <td className="p-3">
                  <button
                    type="button"
                    onClick={() => activateMapper(row.id)}
                    disabled={!!row.is_active}
                    className="px-2 py-1 rounded border border-cyan-500/50 text-cyan-700 disabled:opacity-50"
                  >
                    Activate
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Recent job runs</div>
        <div className="px-4 py-2 border-b border-slate-800 flex flex-wrap items-center gap-2 text-xs">
          <input
            value={jobRunNameFilter}
            onChange={(e) => setJobRunNameFilter(e.target.value)}
            placeholder="filter job name"
            className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
          />
          <select
            value={jobRunStatusFilter}
            onChange={(e) => setJobRunStatusFilter(e.target.value)}
            className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
          >
            <option value="all">all statuses</option>
            <option value="started">started</option>
            <option value="success">success</option>
            <option value="failed">failed</option>
          </select>
          <input
            value={jobRunLimit}
            onChange={(e) => setJobRunLimit(e.target.value)}
            placeholder="limit"
            className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200"
          />
          <button
            type="button"
            onClick={loadAll}
            disabled={!platformTenantId || loading}
            className="px-2 py-1 rounded border border-slate-600 text-xs text-slate-300 disabled:opacity-50"
          >
            Apply
          </button>
        </div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Started</th>
              <th className="p-3">Job</th>
              <th className="p-3">Status</th>
              <th className="p-3">Duration</th>
              <th className="p-3">Trigger</th>
              <th className="p-3">Error</th>
            </tr>
          </thead>
          <tbody>
            {jobRuns.length === 0 && (
              <tr>
                <td colSpan={6} className="p-4 text-slate-500">No job runs yet.</td>
              </tr>
            )}
            {jobRuns.map((jr) => (
              <tr key={jr.id} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-400">{jr.started_at ? new Date(jr.started_at).toLocaleString() : "—"}</td>
                <td className="p-3 text-slate-200">{jr.job_name || "—"}</td>
                <td className="p-3">
                  <span
                    className={`px-2 py-0.5 rounded border text-2xs uppercase tracking-wider ${
                      jr.status === "success"
                        ? "border-emerald-500/60 bg-emerald-500/10 text-emerald-700"
                        : jr.status === "failed"
                          ? "border-rose-500/60 bg-rose-500/10 text-rose-700"
                          : "border-cyan-500/60 bg-cyan-500/10 text-cyan-700"
                    }`}
                  >
                    {jr.status || "started"}
                  </span>
                </td>
                <td className="p-3">{jr.duration_ms != null ? `${jr.duration_ms}ms` : "—"}</td>
                <td className="p-3">{jr.trigger_source || "—"}</td>
                <td className="p-3 text-rose-600">{jr.error_summary || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-xs text-slate-400 uppercase tracking-wider">Recent inference traces</div>
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
              <th className="p-3">Time</th>
              <th className="p-3">Model</th>
              <th className="p-3">Mapper</th>
              <th className="p-3">Contract</th>
              <th className="p-3">Decision</th>
              <th className="p-3">Route</th>
              <th className="p-3">Latency</th>
            </tr>
          </thead>
          <tbody>
            {filteredTraces.length === 0 && (
              <tr>
                <td colSpan={7} className="p-4 text-slate-500">
                  {traces.length === 0 ? "No inference traces yet." : "No traces match current route filter."}
                </td>
              </tr>
            )}
            {filteredTraces.map((row) => (
              <tr key={row.id} className="border-b border-slate-800/70">
                <td className="p-3 text-slate-400">{row.created_at ? new Date(row.created_at).toLocaleString() : "—"}</td>
                <td className="p-3 text-slate-200">{row.model_version || "—"}</td>
                <td className="p-3">{row.mapper_version || "—"}</td>
                <td className="p-3">{row.contract_version || "—"}</td>
                <td className="p-3">{row.decision || "—"}</td>
                <td className="p-3">{row?.trace_json?.route_source || "—"}</td>
                <td className="p-3">{row.processing_ms != null ? `${row.processing_ms}ms` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}


export default ModelRegistryPanel;
