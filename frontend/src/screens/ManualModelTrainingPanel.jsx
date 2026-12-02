import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";
import ModelRegistryGateNotice from "../components/ModelRegistryGateNotice";

function ManualModelTrainingPanel({ adminFetch, platformTenantId, fraudModelRegistered, careModelRegistered, tenantRegLoading, onOpenModelRegistry }) {
  const [modelType, setModelType] = useState("fraud");
  const [contractVersion, setContractVersion] = useState("v1");
  const [file, setFile] = useState(null);
  const [uploads, setUploads] = useState([]);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState(null);
  const [testModal, setTestModal] = useState(null);
  const [testLoadingId, setTestLoadingId] = useState(null);
  const [trainPendingId, setTrainPendingId] = useState(null);
  const [labelMapModal, setLabelMapModal] = useState(null);
  const [labelMapLoadingId, setLabelMapLoadingId] = useState(null);
  const [careHoldoutFile, setCareHoldoutFile] = useState(null);
  const [careHoldoutTesting, setCareHoldoutTesting] = useState(false);
  const [saveDefaultHoldout, setSaveDefaultHoldout] = useState(true);
  const [useDefaultHoldout, setUseDefaultHoldout] = useState(false);
  const [fraudHoldoutFile, setFraudHoldoutFile] = useState(null);
  const [fraudHoldoutTesting, setFraudHoldoutTesting] = useState(false);
  const [saveFraudDefaultHoldout, setSaveFraudDefaultHoldout] = useState(true);
  const [useFraudDefaultHoldout, setUseFraudDefaultHoldout] = useState(false);
  const [fraudDriftStatus, setFraudDriftStatus] = useState(null);
  const [splitLoadingId, setSplitLoadingId] = useState(null);
  const [qualityLoadingId, setQualityLoadingId] = useState(null);
  const [reportLoadingId, setReportLoadingId] = useState(null);
  const [qualityModal, setQualityModal] = useState(null);
  const [qualityByUpload, setQualityByUpload] = useState({});
  const [recoCfg, setRecoCfg] = useState({
    trust_green_min: "0.72",
    dup_green_max: "0.45",
    trust_amber_min: "0.52",
  });
  const [recoCfgLoading, setRecoCfgLoading] = useState(false);
  // Which threshold button is mid-flight, and which one just succeeded. The result banner
  // renders at the top of a long page, so a save could complete with no visible change
  // anywhere near the button that was clicked.
  const [recoCfgBusy, setRecoCfgBusy] = useState(null); // "save" | "reset" | null
  const [recoCfgSaved, setRecoCfgSaved] = useState(null);

  async function loadUploads(nextModel = modelType) {
    try {
      const tid = platformTenantId ? `&tenant_id=${encodeURIComponent(platformTenantId)}` : "";
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/uploads?model_type=${nextModel}&limit=30${tid}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      const list = Array.isArray(data) ? data : [];
      setUploads(list);
      if (nextModel === "care" && list.length) {
        const qualityPairs = await Promise.all(
          list.map(async (u) => {
            try {
              const r = await adminFetch(
                `${API_BASE}/api/v1/admin/training/care/data-quality?upload_id=${u.id}`
              );
              const j = await r.json();
              if (!r.ok) return [u.id, null];
              return [u.id, j];
            } catch {
              return [u.id, null];
            }
          })
        );
        setQualityByUpload(Object.fromEntries(qualityPairs.filter(([_, q]) => !!q)));
      } else if (nextModel !== "care") {
        setQualityByUpload({});
      }
    } catch (err) {
      setMsg(err.message || "Failed to load uploads");
    }
  }

  useEffect(() => {
    loadUploads(modelType);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modelType, platformTenantId]);

  useEffect(() => {
    if (modelType !== "fraud") return;
    let alive = true;
    const load = async () => {
      try {
        const res = await adminFetch(`${API_BASE}/api/v1/admin/monitoring/fraud-drift-status`);
        const data = await res.json();
        if (!res.ok) return;
        if (alive) setFraudDriftStatus(data);
      } catch {
        // ignore badge failures
      }
    };
    load();
    const id = setInterval(load, 30000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [modelType]);

  useEffect(() => {
    if (modelType !== "care") return;
    (async () => {
      try {
        setRecoCfgLoading(true);
        const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/retrain-reco-config`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || res.statusText);
        setRecoCfg({
          trust_green_min: String(data.trust_green_min ?? "0.72"),
          dup_green_max: String(data.dup_green_max ?? "0.45"),
          trust_amber_min: String(data.trust_amber_min ?? "0.52"),
        });
      } catch (err) {
        setMsg(err.message || "Failed to load recommendation config");
      } finally {
        setRecoCfgLoading(false);
      }
    })();
  }, [modelType]);

  const trainingInFlight = uploads.some((u) => u.status === "TRAINING");
  useEffect(() => {
    if (!trainingInFlight) return;
    const id = setInterval(() => loadUploads(modelType), 3000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trainingInFlight, modelType]);

  async function onUpload() {
    if (!file) return;
    setLoading(true);
    setMsg(null);
    try {
      const form = new FormData();
      form.append("model_type", modelType);
      form.append("contract_version", contractVersion);
      form.append("file", file);
      if (platformTenantId) form.append("tenant_id", platformTenantId);
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/upload`, {
        method: "POST",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) {
        // A contract rejection arrives as an object, not a string. Passing it to Error()
        // produced "[object Object]" — so a file rejected for missing columns looked like
        // a button that did nothing, and there was no way to learn which columns.
        const d = data?.detail;
        if (d && typeof d === "object" && Array.isArray(d.errors)) {
          const missing = new Set();
          d.errors.forEach((e) => {
            String(e).split("\n").forEach((line) => {
              const m = line.match(/^([a-z_]+)$/);
              if (m) missing.add(m[1]);
            });
          });
          const cols = missing.size ? ` Missing column(s): ${[...missing].join(", ")}.` : "";
          throw new Error(
            `File rejected — it does not match the ${d.contract_version || "v1"} ` +
            `${modelType} format.${cols} First problem: ${String(d.errors[0]).split("\n")[0]}`
          );
        }
        throw new Error(typeof d === "string" ? d : res.statusText);
      }
      setMsg(`Uploaded ${data.filename} (${data.row_count} rows).`);
      setFile(null);
      await loadUploads(modelType);
    } catch (err) {
      setMsg(err.message || "Upload failed");
    } finally {
      setLoading(false);
    }
  }

  async function triggerTrain(uploadId, asChallenger = false) {
    setTrainPendingId(uploadId);
    setLoading(true);
    setMsg(null);
    try {
      const form = new FormData();
      form.append("upload_id", uploadId);
      if (asChallenger) form.append("as_challenger", "true");
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/${modelType}/trigger`, {
        method: "POST",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setMsg(
        asChallenger
          ? "Challenger training started — it will register as a shadow model to compare against the champion."
          : data.message || "Training started."
      );
      await loadUploads(modelType);
    } catch (err) {
      setMsg(err.message || "Failed to start training");
    } finally {
      setLoading(false);
      setTrainPendingId(null);
    }
  }

  async function testUpload(uploadId) {
    setTestLoadingId(uploadId);
    setMsg(null);
    try {
      const form = new FormData();
      form.append("upload_id", uploadId);
      form.append("sample_max", modelType === "fraud" ? "120" : "300");
      const testPath =
        modelType === "fraud"
          ? `${API_BASE}/api/v1/admin/training/fraud/test-upload`
          : `${API_BASE}/api/v1/admin/training/care/test-upload`;
      const res = await adminFetch(testPath, {
        method: "POST",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setTestModal(data);
      setMsg(
        data.retrain_locked
          ? "Quality thresholds met — further manual training on this upload is disabled."
          : "Evaluation complete. You can train again if needed."
      );
      await loadUploads(modelType);
    } catch (err) {
      setMsg(err.message || "Test failed");
    } finally {
      setTestLoadingId(null);
    }
  }

  async function showLabelMap(uploadId) {
    setLabelMapLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/label-mapping?upload_id=${uploadId}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setLabelMapModal(data);
    } catch (err) {
      setMsg(err.message || "Failed to load label mapping");
    } finally {
      setLabelMapLoadingId(null);
    }
  }

  async function testCareExternalHoldout() {
    if (!careHoldoutFile && !useDefaultHoldout) return;
    setCareHoldoutTesting(true);
    setMsg(null);
    try {
      const form = new FormData();
      if (careHoldoutFile) form.append("file", careHoldoutFile);
      form.append("sample_max", "1000");
      form.append("use_default", useDefaultHoldout ? "true" : "false");
      form.append("save_as_default", saveDefaultHoldout ? "true" : "false");
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/test-external`, {
        method: "POST",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setTestModal(data);
      setMsg("External holdout evaluation complete.");
    } catch (err) {
      setMsg(err.message || "External holdout test failed");
    } finally {
      setCareHoldoutTesting(false);
    }
  }

  async function testFraudExternalHoldout() {
    if (!fraudHoldoutFile && !useFraudDefaultHoldout) return;
    setFraudHoldoutTesting(true);
    setMsg(null);
    try {
      const form = new FormData();
      if (fraudHoldoutFile) form.append("file", fraudHoldoutFile);
      form.append("sample_max", "1200");
      form.append("use_default", useFraudDefaultHoldout ? "true" : "false");
      form.append("save_as_default", saveFraudDefaultHoldout ? "true" : "false");
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/fraud/test-external`, {
        method: "POST",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setTestModal(data);
      setMsg("Fraud external holdout evaluation complete.");
    } catch (err) {
      setMsg(err.message || "Fraud external holdout test failed");
    } finally {
      setFraudHoldoutTesting(false);
    }
  }

  async function autoSplitCareUpload(uploadId) {
    setSplitLoadingId(uploadId);
    setMsg(null);
    try {
      const form = new FormData();
      form.append("upload_id", uploadId);
      form.append("test_ratio", "0.2");
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/split-upload`, {
        method: "POST",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setUseDefaultHoldout(true);
      setMsg(
        `Split done. Train rows: ${data.train_rows}, test rows: ${data.test_rows}. Default holdout is now ready.`
      );
    } catch (err) {
      setMsg(err.message || "Auto split failed");
    } finally {
      setSplitLoadingId(null);
    }
  }

  async function analyzeCareDataQuality(uploadId) {
    setQualityLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/data-quality?upload_id=${uploadId}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setQualityModal(data);
      setQualityByUpload((prev) => ({ ...prev, [uploadId]: data }));
    } catch (err) {
      setMsg(err.message || "Data quality analysis failed");
    } finally {
      setQualityLoadingId(null);
    }
  }

  async function analyzeFraudDataQuality(uploadId) {
    setQualityLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/fraud/data-quality?upload_id=${uploadId}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setQualityModal(data);
    } catch (err) {
      setMsg(err.message || "Fraud data quality analysis failed");
    } finally {
      setQualityLoadingId(null);
    }
  }

  async function downloadFraudValidationReport(uploadId) {
    setReportLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/training/fraud/validation-report?upload_id=${uploadId}&method=holdout`
      );
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const j = await res.json();
          detail = j.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `fraud-validation-${uploadId.slice(0, 8)}.html`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setMsg(err.message || "Validation report failed");
    } finally {
      setReportLoadingId(null);
    }
  }

  async function downloadFraudFairnessAudit(uploadId) {
    setReportLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/training/fraud/fairness-audit?upload_id=${uploadId}`
      );
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const j = await res.json();
          detail = j.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `fairness-audit-${uploadId.slice(0, 8)}.html`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setMsg(err.message || "Fairness audit failed");
    } finally {
      setReportLoadingId(null);
    }
  }

  async function downloadFraudModelCard(uploadId) {
    setReportLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/training/fraud/model-card?upload_id=${uploadId}`
      );
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const j = await res.json();
          detail = j.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `model-card-fraud-${uploadId.slice(0, 8)}.html`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setMsg(err.message || "Model card failed");
    } finally {
      setReportLoadingId(null);
    }
  }

  async function downloadFraudModelCardPdf(uploadId) {
    setReportLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/training/fraud/model-card.pdf?upload_id=${uploadId}`
      );
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const j = await res.json();
          detail = j.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `model-card-fraud-${uploadId.slice(0, 8)}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setMsg(err.message || "Model card PDF failed");
    } finally {
      setReportLoadingId(null);
    }
  }

  async function downloadCareValidationReport(uploadId) {
    setReportLoadingId(uploadId);
    setMsg(null);
    try {
      const res = await adminFetch(
        `${API_BASE}/api/v1/admin/training/care/validation-report?upload_id=${uploadId}`
      );
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const j = await res.json();
          detail = j.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `care-validation-${uploadId.slice(0, 8)}.html`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setMsg(err.message || "Validation report failed");
    } finally {
      setReportLoadingId(null);
    }
  }

  async function saveCareRecoConfig() {
    setMsg(null);
    setRecoCfgBusy("save");
    setRecoCfgSaved(null);
    try {
      const form = new FormData();
      form.append("trust_green_min", String(Number(recoCfg.trust_green_min)));
      form.append("dup_green_max", String(Number(recoCfg.dup_green_max)));
      form.append("trust_amber_min", String(Number(recoCfg.trust_amber_min)));
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/retrain-reco-config`, {
        method: "PATCH",
        body: form,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setRecoCfg({
        trust_green_min: String(data.trust_green_min),
        dup_green_max: String(data.dup_green_max),
        trust_amber_min: String(data.trust_amber_min),
      });
      setMsg("Recommendation thresholds saved.");
      setRecoCfgSaved("save");
      setTimeout(() => setRecoCfgSaved((v) => (v === "save" ? null : v)), 2500);
      await loadUploads("care");
    } catch (err) {
      setMsg(err.message || "Failed to save recommendation config");
    } finally {
      setRecoCfgBusy(null);
    }
  }

  async function resetCareRecoConfig() {
    setMsg(null);
    setRecoCfgBusy("reset");
    setRecoCfgSaved(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/training/care/retrain-reco-config/reset`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setRecoCfg({
        trust_green_min: String(data.trust_green_min),
        dup_green_max: String(data.dup_green_max),
        trust_amber_min: String(data.trust_amber_min),
      });
      setMsg("Recommendation thresholds reset to env defaults.");
      setRecoCfgSaved("reset");
      setTimeout(() => setRecoCfgSaved((v) => (v === "reset" ? null : v)), 2500);
      await loadUploads("care");
    } catch (err) {
      setMsg(err.message || "Failed to reset recommendation config");
    } finally {
      setRecoCfgBusy(null);
    }
  }

  if (tenantRegLoading && platformTenantId) {
    return (
      <div className="space-y-4 p-2">
        <p className="text-sm text-slate-400">Checking model registration for this bank…</p>
      </div>
    );
  }
  if (platformTenantId && modelType === "fraud" && !fraudModelRegistered) {
    return (
      <div className="space-y-4">
        <ModelRegistryGateNotice
          title="Fraud training is locked"
          body="Register at least one fraud model for this bank in Model registry before uploading tenant training data or triggering fraud training."
          onOpenRegistry={onOpenModelRegistry}
        />
      </div>
    );
  }
  if (platformTenantId && modelType === "care" && !careModelRegistered) {
    return (
      <div className="space-y-4">
        <ModelRegistryGateNotice
          title="Care training is locked"
          body="Register at least one care model for this bank in Model registry before uploading care training data."
          onOpenRegistry={onOpenModelRegistry}
        />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <style>{`
        @keyframes manualTrainIndeterminate {
          0% { left: -45%; }
          100% { left: 100%; }
        }
      `}</style>
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center rounded-md border border-cyan-500/50 bg-cyan-500/5 px-2.5 py-1 text-xs font-bold tracking-wider text-cyan-700">
          Manual · CSV upload
        </span>
        <span className="text-xs text-slate-500 max-w-xl">
          File → stored rows → import + trainer subprocess. Distinct from the DB-wide &quot;Trigger fraud train&quot; below.
        </span>
      </div>
      <div className="rounded-xl border border-slate-700 bg-slate-900/60 p-4 space-y-3">
        <div className="text-xs uppercase tracking-wider text-slate-400">Upload dataset for manual training</div>
        {platformTenantId ? (
          <p className="text-xs text-slate-500">
            File is stored under the <span className="text-slate-300">selected bank</span> (needed for tenant fine-tune / eligibility).
          </p>
        ) : (
          <p className="text-xs text-amber-600/90">
            No bank selected — upload is <span className="font-semibold">global</span> and won&apos;t count for per-bank Phase 3 eligibility. Choose a bank on Home first.
          </p>
        )}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <div>
            <label className="block text-2xs text-slate-500 uppercase mb-1">Model</label>
            <select
              value={modelType}
              onChange={(e) => setModelType(e.target.value)}
              className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
            >
              <option value="fraud">Fraud model</option>
              <option value="care">Customer care model</option>
            </select>
          </div>
          <div>
            <label className="block text-2xs text-slate-500 uppercase mb-1">Contract</label>
            <select
              value={contractVersion}
              onChange={(e) => setContractVersion(e.target.value)}
              className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
            >
              <option value="v1">v1</option>
            </select>
          </div>
          <div className="md:col-span-2">
            <label className="block text-2xs text-slate-500 uppercase mb-1">Data file</label>
            <input
              type="file"
              accept={modelType === "fraud" ? ".csv" : ".csv,.jsonl"}
              onChange={(e) => setFile(e.target.files?.[0] || null)}
              className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
            />
          </div>
        </div>
        <button
          type="button"
          onClick={onUpload}
          disabled={loading || !file}
          className="px-4 py-2 rounded-md border border-cyan-500 bg-cyan-500/10 text-cyan-700 text-xs tracking-wider uppercase disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Uploading…">Upload file</BusyLabel>
        </button>
        {msg && <div className="text-xs text-slate-300">{msg}</div>}
      </div>
      {modelType === "care" && (
        <div className="rounded-xl border border-indigo-500/50 bg-indigo-500/5 p-4 space-y-3">
          <div className="text-xs uppercase tracking-wider text-indigo-600">External holdout test (care)</div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
            <div className="md:col-span-2">
              <label className="block text-2xs text-slate-500 uppercase mb-1">Holdout file (.csv or .jsonl)</label>
              <input
                type="file"
                accept=".csv,.jsonl"
                onChange={(e) => setCareHoldoutFile(e.target.files?.[0] || null)}
                className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
              />
            </div>
            <button
              type="button"
              onClick={testCareExternalHoldout}
              disabled={(!careHoldoutFile && !useDefaultHoldout) || careHoldoutTesting || loading}
              className="px-4 py-2 rounded-md border border-indigo-500 bg-indigo-500/10 text-indigo-700 text-xs tracking-wider uppercase disabled:opacity-50"
            >
              {careHoldoutTesting ? "Testing..." : "Test external"}
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={saveDefaultHoldout}
                onChange={(e) => setSaveDefaultHoldout(e.target.checked)}
                className="rounded border-slate-600"
              />
              Save selected file as default holdout
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={useDefaultHoldout}
                onChange={(e) => setUseDefaultHoldout(e.target.checked)}
                className="rounded border-slate-600"
              />
              Use default holdout when no file selected
            </label>
          </div>
        </div>
      )}
      {modelType === "fraud" && (
        <div className="rounded-xl border border-cyan-500/50 bg-cyan-500/5 p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="text-xs uppercase tracking-wider text-cyan-600">External holdout test (fraud)</div>
            {fraudDriftStatus?.status && (
              <span
                className={`px-2 py-0.5 rounded border text-2xs uppercase tracking-wider ${
                  fraudDriftStatus.status === "red"
                    ? "border-rose-500/60 bg-rose-500/10 text-rose-700"
                    : fraudDriftStatus.status === "yellow"
                    ? "border-amber-500/60 bg-amber-500/10 text-amber-700"
                    : fraudDriftStatus.status === "green"
                    ? "border-emerald-500/60 bg-emerald-500/10 text-emerald-700"
                    : "border-slate-500/60 bg-slate-900/35 text-slate-200"
                }`}
                title={fraudDriftStatus.checked_at ? `Last drift check: ${new Date(fraudDriftStatus.checked_at).toLocaleString()}` : ""}
              >
                drift: {fraudDriftStatus.status}
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
            <div className="md:col-span-2">
              <label className="block text-2xs text-slate-500 uppercase mb-1">Holdout file (.csv/.jsonl)</label>
              <input
                type="file"
                accept=".csv,.jsonl"
                onChange={(e) => setFraudHoldoutFile(e.target.files?.[0] || null)}
                className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
              />
            </div>
            <button
              type="button"
              onClick={testFraudExternalHoldout}
              disabled={(!fraudHoldoutFile && !useFraudDefaultHoldout) || fraudHoldoutTesting || loading}
              className="px-4 py-2 rounded-md border border-cyan-500 bg-cyan-500/10 text-cyan-700 text-xs tracking-wider uppercase disabled:opacity-50"
            >
              {fraudHoldoutTesting ? "Testing..." : "Test external"}
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={saveFraudDefaultHoldout}
                onChange={(e) => setSaveFraudDefaultHoldout(e.target.checked)}
                className="rounded border-slate-600"
              />
              Save selected file as default holdout
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={useFraudDefaultHoldout}
                onChange={(e) => setUseFraudDefaultHoldout(e.target.checked)}
                className="rounded border-slate-600"
              />
              Use default holdout when no file selected
            </label>
          </div>
        </div>
      )}
      {modelType === "care" && (
        <div className="rounded-xl border border-fuchsia-500/50 bg-fuchsia-500/5 p-4 space-y-3">
          <div className="text-xs uppercase tracking-wider text-fuchsia-600">
            Retrain recommendation thresholds (live)
          </div>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
            <div>
              <label className="block text-2xs text-slate-500 uppercase mb-1">Green min trust</label>
              <input
                type="number"
                step="0.01"
                value={recoCfg.trust_green_min}
                onChange={(e) => setRecoCfg((s) => ({ ...s, trust_green_min: e.target.value }))}
                className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
              />
            </div>
            <div>
              <label className="block text-2xs text-slate-500 uppercase mb-1">Green max duplicate</label>
              <input
                type="number"
                step="0.01"
                value={recoCfg.dup_green_max}
                onChange={(e) => setRecoCfg((s) => ({ ...s, dup_green_max: e.target.value }))}
                className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
              />
            </div>
            <div>
              <label className="block text-2xs text-slate-500 uppercase mb-1">Amber min trust</label>
              <input
                type="number"
                step="0.01"
                value={recoCfg.trust_amber_min}
                onChange={(e) => setRecoCfg((s) => ({ ...s, trust_amber_min: e.target.value }))}
                className="w-full rounded border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm"
              />
            </div>
            <div className="flex items-end gap-2">
              <button
                type="button"
                onClick={saveCareRecoConfig}
                disabled={loading || recoCfgLoading || recoCfgBusy !== null}
                className="w-full px-4 py-2 rounded-md border border-fuchsia-500 bg-fuchsia-500/10 text-fuchsia-700 text-xs tracking-wider uppercase disabled:opacity-50"
              >
                {recoCfgBusy === "save"
                  ? "Saving..."
                  : recoCfgSaved === "save"
                    ? "Saved ✓"
                    : recoCfgLoading
                      ? "Loading..."
                      : "Save thresholds"}
              </button>
              <button
                type="button"
                onClick={resetCareRecoConfig}
                disabled={loading || recoCfgLoading || recoCfgBusy !== null}
                className="w-full px-4 py-2 rounded-md border border-slate-500 bg-slate-900/60 text-slate-200 text-xs tracking-wider uppercase disabled:opacity-50"
              >
                {recoCfgBusy === "reset" ? "Resetting..." : recoCfgSaved === "reset" ? "Reset ✓" : "Reset defaults"}
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-slate-700 bg-slate-900/60 p-4">
        <div className="text-xs uppercase tracking-wider text-slate-400 mb-3">Uploaded datasets ({modelType})</div>
        <div className="overflow-auto rounded border border-slate-800">
          <table className="w-full text-sm">
            <thead className="bg-slate-950 text-slate-400 uppercase text-2xs tracking-wider">
              <tr>
                <th className="p-2 text-left">File</th>
                <th className="p-2 text-left">Rows</th>
                <th className="p-2 text-left">Status</th>
                <th className="p-2 text-left">Created</th>
                <th className="p-2 text-left">Action</th>
              </tr>
            </thead>
            <tbody>
              {uploads.map((u) => (
                <tr key={u.id} className="border-t border-slate-800">
                  <td className="p-2 font-mono text-xs">{u.filename}</td>
                  <td className="p-2">{u.row_count}</td>
                  <td className="p-2 min-w-[140px]">
                    {u.status === "TRAINING" ? (
                      <div className="space-y-1">
                        <div className="text-xs font-semibold tracking-wider text-slate-200">Training</div>
                        <div className="relative h-2 w-full overflow-hidden rounded-full bg-slate-800">
                          <div
                            className="absolute top-0 bottom-0 w-2/5 rounded-full bg-gradient-to-r from-emerald-600 to-cyan-400"
                            style={{
                              animation: "manualTrainIndeterminate 1.4s ease-in-out infinite",
                            }}
                          />
                        </div>
                      </div>
                    ) : (
                      <div className="flex flex-col gap-0.5">
                        <span>{u.status}</span>
                        {u.status === "FAILED" && u.last_error && (
                          <span className="text-xs text-rose-600/90">{u.last_error}</span>
                        )}
                        {u.eval_summary?.accuracy != null && (
                          <span className="text-xs text-slate-500">
                            last test: acc {(u.eval_summary.accuracy * 100).toFixed(1)}%
                            {u.eval_summary.auc != null ? ` · AUC ${u.eval_summary.auc.toFixed(3)}` : ""}
                          </span>
                        )}
                        {u.last_retrained_at && (
                          <span className="text-xs text-slate-500">
                            last retrained: {new Date(u.last_retrained_at).toLocaleString()}
                            {u.last_training_duration_s != null
                              ? ` · duration: ${u.last_training_duration_s.toFixed(1)}s`
                              : ""}
                          </span>
                        )}
                        {u.retrain_locked && (
                          <span className="text-xs font-medium text-amber-600/90">Retrain locked</span>
                        )}
                        {modelType === "care" && qualityByUpload[u.id] && (() => {
                          const rec = qualityByUpload[u.id];
                          if (!rec?.retrain_recommendation) return null;
                          const label =
                            rec.retrain_recommendation === "retrain_now"
                              ? "Retrain now"
                              : rec.retrain_recommendation === "retrain_optional"
                              ? "Retrain optional"
                              : "Fix data first";
                          const cls =
                            rec.retrain_recommendation === "retrain_now"
                              ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-700"
                              : rec.retrain_recommendation === "retrain_optional"
                              ? "border-amber-500/50 bg-amber-500/10 text-amber-700"
                              : "border-rose-500/50 bg-rose-500/10 text-rose-700";
                          return (
                            <span
                              className={`inline-flex w-fit items-center rounded border px-1.5 py-0.5 text-xs font-medium ${cls}`}
                              title={rec.retrain_recommendation_note || ""}
                            >
                              {label}
                            </span>
                          );
                        })()}
                      </div>
                    )}
                  </td>
                  <td className="p-2">{u.created_at ? new Date(u.created_at).toLocaleString() : "—"}</td>
                  <td className="p-2">
                    <div className="flex flex-wrap gap-1.5">
                      <button
                        type="button"
                        onClick={() => triggerTrain(u.id)}
                        disabled={
                          loading ||
                          trainPendingId === u.id ||
                          u.status === "TRAINING" ||
                          (modelType === "fraud" && u.retrain_locked)
                        }
                        title={
                          u.retrain_locked
                            ? "Quality gate passed on last test — upload a new file to train again."
                            : undefined
                        }
                        className="px-2.5 py-1.5 rounded border border-emerald-500/60 bg-emerald-500/10 text-emerald-700 text-2xs uppercase tracking-wider disabled:opacity-40 disabled:cursor-not-allowed"
                      >
                        {trainPendingId === u.id
                          ? "Starting..."
                          : u.status === "TRAINED"
                          ? `Retrain ${modelType}`
                          : `Train ${modelType}`}
                      </button>
                      {/* A challenger only means something when there is a champion to compare
                          it against. Offering it for a tenant with no registered model of this
                          type invites training a shadow model that shadows nothing. */}
                      {u.status === "TRAINED" &&
                        (modelType === "fraud" ? fraudModelRegistered : careModelRegistered) && (
                        <button
                          type="button"
                          onClick={() => triggerTrain(u.id, true)}
                          disabled={loading || trainPendingId === u.id || u.status === "TRAINING"}
                          title="Train a challenger from this dataset — registers as a shadow model to compare against the live champion (does not replace it)"
                          className="px-2.5 py-1.5 rounded border border-purple-500/60 bg-purple-500/10 text-purple-700 text-2xs uppercase tracking-wider disabled:opacity-40 disabled:cursor-not-allowed"
                        >
                          {trainPendingId === u.id ? "Starting..." : "Train challenger"}
                        </button>
                      )}
                      {u.status === "TRAINED" && (
                        <button
                          type="button"
                          onClick={() => testUpload(u.id)}
                          disabled={testLoadingId === u.id || loading}
                          className="px-2.5 py-1.5 rounded border border-sky-500/60 bg-sky-500/10 text-sky-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {testLoadingId === u.id ? "Testing…" : "Test"}
                        </button>
                      )}
                      {modelType === "care" && (
                        <button
                          type="button"
                          onClick={() => showLabelMap(u.id)}
                          disabled={labelMapLoadingId === u.id || loading}
                          className="px-2.5 py-1.5 rounded border border-indigo-500/60 bg-indigo-500/10 text-indigo-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {labelMapLoadingId === u.id ? "Loading…" : "Label map"}
                        </button>
                      )}
                      {modelType === "care" && (
                        <button
                          type="button"
                          onClick={() => autoSplitCareUpload(u.id)}
                          disabled={splitLoadingId === u.id || loading}
                          title={
                            u.status === "TRAINED"
                              ? "Writes this upload's held-out rows to a file so Test external can score against them. Training already held these rows back, so Test on upload does not need this."
                              : "Splits this upload 80/20 and saves the 20% as the default external holdout file."
                          }
                          className="px-2.5 py-1.5 rounded border border-violet-500/60 bg-violet-500/10 text-violet-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {splitLoadingId === u.id ? "Splitting…" : u.status === "TRAINED" ? "Export holdout" : "Auto split"}
                        </button>
                      )}
                      {modelType === "care" && (
                        <button
                          type="button"
                          onClick={() => analyzeCareDataQuality(u.id)}
                          disabled={qualityLoadingId === u.id || loading}
                          className="px-2.5 py-1.5 rounded border border-fuchsia-500/60 bg-fuchsia-500/10 text-fuchsia-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {qualityLoadingId === u.id ? "Analyzing…" : "Data quality"}
                        </button>
                      )}
                      {modelType === "care" && u.status === "TRAINED" && (
                        <button
                          type="button"
                          onClick={() => downloadCareValidationReport(u.id)}
                          disabled={reportLoadingId === u.id || loading}
                          title="Download an honest holdout validation report (HTML) to share with a bank"
                          className="px-2.5 py-1.5 rounded border border-emerald-500/60 bg-emerald-500/10 text-emerald-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {reportLoadingId === u.id ? "Building…" : "Validation report"}
                        </button>
                      )}
                      {modelType === "fraud" && (
                        <button
                          type="button"
                          onClick={() => analyzeFraudDataQuality(u.id)}
                          disabled={qualityLoadingId === u.id || loading}
                          className="px-2.5 py-1.5 rounded border border-fuchsia-500/60 bg-fuchsia-500/10 text-fuchsia-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {qualityLoadingId === u.id ? "Analyzing…" : "Data quality"}
                        </button>
                      )}
                      {modelType === "fraud" && u.status === "TRAINED" && (
                        <button
                          type="button"
                          onClick={() => downloadFraudValidationReport(u.id)}
                          disabled={reportLoadingId === u.id || loading}
                          title="Download an honest holdout validation report (HTML) to share with a bank"
                          className="px-2.5 py-1.5 rounded border border-emerald-500/60 bg-emerald-500/10 text-emerald-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {reportLoadingId === u.id ? "Building…" : "Validation report"}
                        </button>
                      )}
                      {modelType === "fraud" && u.status === "TRAINED" && (
                        <button
                          type="button"
                          onClick={() => downloadFraudModelCard(u.id)}
                          disabled={reportLoadingId === u.id || loading}
                          title="Download the model card — the governance document a model-risk committee reads"
                          className="px-2.5 py-1.5 rounded border border-teal-500/60 bg-teal-500/10 text-teal-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {reportLoadingId === u.id ? "Building…" : "Model card"}
                        </button>
                      )}
                      {modelType === "fraud" && u.status === "TRAINED" && (
                        <button
                          type="button"
                          onClick={() => downloadFraudModelCardPdf(u.id)}
                          disabled={reportLoadingId === u.id || loading}
                          title="Download the model card as a PDF to share with a model-risk committee"
                          className="px-2.5 py-1.5 rounded border border-teal-500/40 bg-teal-500/10 text-teal-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {reportLoadingId === u.id ? "Building…" : "Model card (PDF)"}
                        </button>
                      )}
                      {modelType === "fraud" && u.status === "TRAINED" && (
                        <button
                          type="button"
                          onClick={() => downloadFraudFairnessAudit(u.id)}
                          disabled={reportLoadingId === u.id || loading}
                          title="Download the bias/fairness audit — decision & error rates across customer segments"
                          className="px-2.5 py-1.5 rounded border border-amber-500/60 bg-amber-500/10 text-amber-700 text-2xs uppercase tracking-wider disabled:opacity-50"
                        >
                          {reportLoadingId === u.id ? "Building…" : "Fairness audit"}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {!uploads.length && (
                <tr>
                  <td colSpan={5} className="p-3 text-xs text-slate-500">No uploads yet.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
      {testModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog">
          <div className="max-h-[85vh] w-full max-w-lg overflow-auto rounded-xl border border-slate-600 bg-slate-950 p-5 shadow-xl">
            <div className="flex items-start justify-between gap-2 mb-3">
              <div className="text-sm font-semibold text-slate-100">
                {modelType === "fraud" ? "Fraud model — test on upload" : "Care model — test on upload"}
              </div>
              <button
                type="button"
                onClick={() => setTestModal(null)}
                className="text-slate-400 hover:text-slate-200 text-lg leading-none"
              >
                ×
              </button>
            </div>
            <p className="text-xs text-slate-400 mb-3">
              Scored {testModal.n_scored} rows (skipped {testModal.n_skipped}).
              {modelType === "fraud" ? (
                <>
                  {" "}
                  Thresholds use env <code className="text-slate-300">FRAUD_UPLOAD_LOCK_MIN_*</code>.
                </>
              ) : (
                <>
                  {" "}
                  {testModal.upload_id === "external_holdout"
                    ? "Using external holdout file."
                    : testModal.sampled
                      ? `Sampled ${testModal.n_scored} of ${testModal.holdout_total} held-out rows.`
                      : "Scored every held-out row."}
                  {testModal.scored_model ? ` Scored with the ${testModal.scored_model}.` : ""}
                </>
              )}
            </p>
            <div className="grid grid-cols-2 gap-2 text-xs mb-4">
              <div className="rounded border border-slate-700 p-2">
                <div className="text-slate-500 uppercase text-2xs">Accuracy</div>
                <div className="text-slate-100 font-mono">{(testModal.accuracy * 100).toFixed(2)}%</div>
              </div>
              <div className="rounded border border-slate-700 p-2">
                <div className="text-slate-500 uppercase text-2xs">AUC</div>
                <div className="text-slate-100 font-mono">{testModal.auc != null ? testModal.auc.toFixed(4) : "—"}</div>
              </div>
            </div>
            <div className="rounded-md border border-slate-700/80 bg-slate-900/40 px-3 py-2 text-xs text-slate-200 mb-3">
              {modelType === "fraud" ? (
                <>
                  {testModal.accuracy >= 0.93
                    ? "The fraud brain got most answers right, like scoring above 9/10 in class."
                    : testModal.accuracy >= 0.85
                    ? "The fraud brain is okay, like around 8/10 in class, but it still makes some mistakes."
                    : "The fraud brain is struggling right now, like below 8/10 in class."}{" "}
                  {testModal.auc != null && testModal.auc >= 0.9
                    ? "It also separates bad vs good payments really well."
                    : testModal.auc != null
                    ? "It can tell some bad vs good payments apart, but not strongly yet."
                    : "We could not compute the separation score this time."}
                </>
              ) : (
                <>
                  {testModal.accuracy >= 0.9
                    ? "The care brain understood almost everything you taught it."
                    : testModal.accuracy >= 0.8
                    ? "The care brain understood most things, but still gets confused sometimes."
                    : "The care brain is still learning and gets many prompts wrong."}
                </>
              )}
            </div>
            {/* retrain_locked is a fraud-only gate — the care evaluator always returns false.
                Branching on it meant every care result, including a perfect one, was captioned
                "Below quality thresholds". Care now reads its own accuracy. */}
            {testModal.retrain_locked ? (
              <div className="rounded-md border border-amber-500/50 bg-amber-500/5 px-3 py-2 text-xs text-amber-700 mb-3">
                Retrain locked for this upload — manual train button disabled until you upload a new dataset.
              </div>
            ) : modelType === "fraud" ? (
              <div className="rounded-md border border-slate-600 bg-slate-900/50 px-3 py-2 text-xs text-slate-300 mb-3">
                Below quality thresholds — you can run manual train again if you want a new model.
              </div>
            ) : testModal.accuracy >= 0.9 ? (
              <div className="rounded-md border border-emerald-600/50 bg-emerald-500/5 px-3 py-2 text-xs text-emerald-700 mb-3">
                Above quality thresholds — this model is ready to serve. Scores this high on a dataset written to a
                template are an upper bound; real customer wording will be messier.
              </div>
            ) : testModal.accuracy >= 0.8 ? (
              <div className="rounded-md border border-slate-600 bg-slate-900/50 px-3 py-2 text-xs text-slate-300 mb-3">
                Usable, with room to improve — add more examples for the intents scoring lowest below, then train again.
              </div>
            ) : (
              <div className="rounded-md border border-amber-500/50 bg-amber-500/5 px-3 py-2 text-xs text-amber-700 mb-3">
                Below quality thresholds — add more examples for the weak intents below and run manual train again.
              </div>
            )}
            <div className="text-2xs uppercase tracking-wider text-slate-500 mb-1">Sample predictions</div>
            <div className="max-h-48 overflow-auto rounded border border-slate-800 font-mono text-xs">
              {(testModal.samples || []).map((s, i) => (
                <div key={i} className="border-b border-slate-800/80 px-2 py-1 text-slate-300">
                  {modelType === "fraud" ? (
                    <>
                      {s.external_tx_id?.slice(0, 12)}… label={s.label} p={s.fraud_proba?.toFixed(4)} →{" "}
                      {s.predicted_fraud ? "FRAUD" : "legit"}
                    </>
                  ) : (
                    <>
                      "{s.text}" · label={s.label} → {s.predicted_intent} {s.correct ? "✓" : "✗"}
                    </>
                  )}
                </div>
              ))}
            </div>
            {modelType === "care" && testModal.per_intent?.length > 0 && (
              <>
                <div className="text-2xs uppercase tracking-wider text-slate-500 mt-3 mb-1">
                  Per-intent precision / recall
                </div>
                <div className="overflow-auto rounded border border-slate-800">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-900 text-slate-400 uppercase">
                      <tr>
                        <th className="p-1.5 text-left">Intent</th>
                        <th className="p-1.5 text-right">Precision</th>
                        <th className="p-1.5 text-right">Recall</th>
                        <th className="p-1.5 text-right">F1</th>
                        <th className="p-1.5 text-right">Support</th>
                      </tr>
                    </thead>
                    <tbody>
                      {testModal.per_intent.map((m, i) => (
                        <tr key={i} className="border-t border-slate-800">
                          <td className="p-1.5 text-slate-200">{m.intent}</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.precision * 100).toFixed(1)}%</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.recall * 100).toFixed(1)}%</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.f1 * 100).toFixed(1)}%</td>
                          <td className="p-1.5 text-right text-slate-300">{m.support}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
            {testModal.threshold_metrics?.length > 0 && (
              <>
                <div className="text-2xs uppercase tracking-wider text-slate-500 mt-3 mb-1">
                  Threshold sweep (fraud)
                </div>
                <div className="overflow-auto rounded border border-slate-800">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-900 text-slate-400 uppercase">
                      <tr>
                        <th className="p-1.5 text-right">Threshold</th>
                        <th className="p-1.5 text-right">Accuracy</th>
                        <th className="p-1.5 text-right">Precision</th>
                        <th className="p-1.5 text-right">Recall</th>
                        <th className="p-1.5 text-right">F1</th>
                      </tr>
                    </thead>
                    <tbody>
                      {testModal.threshold_metrics.map((m, i) => (
                        <tr key={i} className="border-t border-slate-800">
                          <td className="p-1.5 text-right text-slate-200">{m.threshold.toFixed(2)}</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.accuracy * 100).toFixed(1)}%</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.precision * 100).toFixed(1)}%</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.recall * 100).toFixed(1)}%</td>
                          <td className="p-1.5 text-right text-slate-300">{(m.f1 * 100).toFixed(1)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
            {testModal.segments && (
              <>
                <div className="text-2xs uppercase tracking-wider text-slate-500 mt-3 mb-1">
                  Segment metrics (fraud)
                </div>
                <div className="overflow-auto rounded border border-slate-800 p-2 text-xs text-slate-300 space-y-2">
                  {["channel", "amount_bucket"].map((k) => (
                    <div key={k}>
                      <div className="text-slate-500 mb-1">{k}</div>
                      <table className="w-full text-sm">
                        <thead className="text-slate-500">
                          <tr>
                            <th className="p-1 text-left">Segment</th>
                            <th className="p-1 text-right">N</th>
                            <th className="p-1 text-right">Acc</th>
                            <th className="p-1 text-right">Prec</th>
                            <th className="p-1 text-right">Rec</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(testModal.segments[k] || []).slice(0, 8).map((r, i) => (
                            <tr key={i} className="border-t border-slate-800">
                              <td className="p-1">{r.segment}</td>
                              <td className="p-1 text-right">{r.n}</td>
                              <td className="p-1 text-right">{(r.accuracy * 100).toFixed(1)}%</td>
                              <td className="p-1 text-right">{(r.precision * 100).toFixed(1)}%</td>
                              <td className="p-1 text-right">{(r.recall * 100).toFixed(1)}%</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}
                </div>
              </>
            )}
            {testModal.confusion?.labels?.length > 0 && (
              <>
                <div className="text-2xs uppercase tracking-wider text-slate-500 mt-3 mb-1">Confusion matrix</div>
                <div className="overflow-auto rounded border border-slate-800 p-2 text-xs text-slate-300">
                  <div className="mb-1 text-slate-500">Rows = true label, Columns = predicted label</div>
                  <table className="text-sm">
                    <thead>
                      <tr>
                        <th className="p-1 text-left text-slate-500">true \ pred</th>
                        {testModal.confusion.labels.map((l, i) => (
                          <th key={i} className="p-1 text-left text-slate-500">{l}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {testModal.confusion.matrix.map((row, ri) => (
                        <tr key={ri}>
                          <td className="p-1 text-slate-500">{testModal.confusion.labels[ri]}</td>
                          {row.map((v, ci) => (
                            <td key={ci} className="p-1">{v}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        </div>
      )}
      {labelMapModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog">
          <div className="max-h-[85vh] w-full max-w-xl overflow-auto rounded-xl border border-slate-600 bg-slate-950 p-5 shadow-xl">
            <div className="flex items-start justify-between gap-2 mb-3">
              <div className="text-sm font-semibold text-slate-100">Care label mapping</div>
              <button
                type="button"
                onClick={() => setLabelMapModal(null)}
                className="text-slate-400 hover:text-slate-200 text-lg leading-none"
              >
                ×
              </button>
            </div>
            <p className="text-xs text-slate-400 mb-3">
              Total rows: {labelMapModal.total_rows} · Ignored: {labelMapModal.ignored_rows}
            </p>
            <div className="overflow-auto rounded border border-slate-800">
              <table className="w-full text-sm">
                <thead className="bg-slate-900 text-slate-400 uppercase tracking-wider">
                  <tr>
                    <th className="p-2 text-left">Raw label</th>
                    <th className="p-2 text-left">Mapped intent</th>
                    <th className="p-2 text-right">Count</th>
                  </tr>
                </thead>
                <tbody>
                  {(labelMapModal.rows || []).map((r, i) => (
                    <tr key={i} className="border-t border-slate-800">
                      <td className="p-2 font-mono text-xs text-slate-200">{r.raw_label}</td>
                      <td className="p-2 text-slate-200">{r.mapped_intent}</td>
                      <td className="p-2 text-right text-slate-300">{r.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
      {qualityModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog">
          <div className="max-h-[85vh] w-full max-w-xl overflow-auto rounded-xl border border-slate-600 bg-slate-950 p-5 shadow-xl">
            <div className="flex items-start justify-between gap-2 mb-3">
              <div className="text-sm font-semibold text-slate-100">
                {modelType === "fraud" ? "Fraud data quality" : "Care data quality"}
              </div>
              <button
                type="button"
                onClick={() => setQualityModal(null)}
                className="text-slate-400 hover:text-slate-200 text-lg leading-none"
              >
                ×
              </button>
            </div>
            {qualityModal.intent_balance_entropy_norm != null ? (
              <div className="grid grid-cols-2 gap-2 text-xs mb-3">
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Duplicate rate</div>
                  <div className="text-slate-100 font-mono">{(qualityModal.duplicate_rate * 100).toFixed(1)}%</div>
                </div>
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Intent balance</div>
                  <div className="text-slate-100 font-mono">{(qualityModal.intent_balance_entropy_norm * 100).toFixed(1)}%</div>
                </div>
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Trust score</div>
                  <div className="text-slate-100 font-mono">{(qualityModal.trustworthiness_score * 100).toFixed(1)}%</div>
                </div>
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Hard/easy estimate</div>
                  <div className="text-slate-100">{qualityModal.difficulty_estimate}</div>
                </div>
              </div>
            ) : (
              <div className="grid grid-cols-2 gap-2 text-xs mb-3">
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Duplicate tx ids</div>
                  <div className="text-slate-100 font-mono">
                    {(qualityModal.duplicate_external_tx_rate * 100).toFixed(1)}%
                  </div>
                </div>
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Class balance</div>
                  <div className="text-slate-100 font-mono">
                    {(qualityModal.class_balance_entropy_norm * 100).toFixed(1)}%
                  </div>
                </div>
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Missing critical</div>
                  <div className="text-slate-100 font-mono">
                    {(qualityModal.missing_critical_fields_rate * 100).toFixed(1)}%
                  </div>
                </div>
                <div className="rounded border border-slate-700 p-2">
                  <div className="text-slate-500 uppercase text-2xs">Trust score</div>
                  <div className="text-slate-100 font-mono">
                    {(qualityModal.trustworthiness_score * 100).toFixed(1)}%
                  </div>
                </div>
              </div>
            )}
            <div className="rounded border border-slate-700 bg-slate-900/30 p-2 text-xs text-slate-300 mb-3">
              {qualityModal.summary}
            </div>
            <div className="text-2xs uppercase tracking-wider text-slate-500 mb-1">
              {qualityModal.intent_counts ? "Intent balance detail" : "Channel distribution"}
            </div>
            <div className="overflow-auto rounded border border-slate-800">
              <table className="w-full text-sm">
                <thead className="bg-slate-900 text-slate-400 uppercase">
                  <tr>
                    <th className="p-2 text-left">{qualityModal.intent_counts ? "Intent" : "Channel"}</th>
                    <th className="p-2 text-right">Rows</th>
                    <th className="p-2 text-right">Percent</th>
                  </tr>
                </thead>
                <tbody>
                  {(qualityModal.intent_counts || qualityModal.channel_counts || []).map((r, i) => (
                    <tr key={i} className="border-t border-slate-800">
                      <td className="p-2 text-slate-200">{r.intent || r.channel}</td>
                      <td className="p-2 text-right text-slate-300">{r.count}</td>
                      <td className="p-2 text-right text-slate-300">{r.pct.toFixed(2)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}


export default ManualModelTrainingPanel;
