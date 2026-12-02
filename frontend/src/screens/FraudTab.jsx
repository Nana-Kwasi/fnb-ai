import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";
import ModelRegistryGateNotice from "../components/ModelRegistryGateNotice";

function FraudTab({ adminFetch, platformTenantId, activeBankName, fraudModelRegistered, tenantRegLoading, onOpenModelRegistry }) {
  const [alerts, setAlerts] = useState([]);
  const [alertsLoading, setAlertsLoading] = useState(false);
  const [alertsError, setAlertsError] = useState(null);
  const [customerRisk, setCustomerRisk] = useState(null);
  const [accountId, setAccountId] = useState("");
  const [deviceCheck, setDeviceCheck] = useState(null);
  const [deviceId, setDeviceId] = useState("");
  const [txForm, setTxForm] = useState({
    transaction_id: "",
    account_id: "",
    amount: 0,
    currency: "USD",
    merchant_category: "",
    location: "",
    device_id: "",
    ip_address: "",
  });
  const [txResult, setTxResult] = useState(null);
  const [txError, setTxError] = useState(null);
  const [txLoading, setTxLoading] = useState(false);
  const [stream, setStream] = useState([]);
  const [streamLoading, setStreamLoading] = useState(false);
  const [streamError, setStreamError] = useState(null);
  const [fraudSubTab, setFraudSubTab] = useState("main");
  const [networkGraph, setNetworkGraph] = useState(null);
  const [networkGraphLoading, setNetworkGraphLoading] = useState(false);
  const [rings, setRings] = useState([]);
  const [ringsLoading, setRingsLoading] = useState(false);
  const [ringsError, setRingsError] = useState(null);
  const [analytics, setAnalytics] = useState(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(false);
  const [featureImp, setFeatureImp] = useState([]);
  const [featureImpMeta, setFeatureImpMeta] = useState(null);
  const [featureImpLoading, setFeatureImpLoading] = useState(false);
  const [featureImpError, setFeatureImpError] = useState(null);
  const [reviewAlerts, setReviewAlerts] = useState([]);
  const [reviewAlertsLoading, setReviewAlertsLoading] = useState(false);
  const [reviewAlertsError, setReviewAlertsError] = useState(null);
  const [reviewTx, setReviewTx] = useState([]);
  const [reviewTxLoading, setReviewTxLoading] = useState(false);
  const [reviewTxError, setReviewTxError] = useState(null);
  const [reviewQueueMode, setReviewQueueMode] = useState("stepup-block");
  const [txDetail, setTxDetail] = useState(null);
  // Which half of an open alert is showing. Same split as the two desks: what the decision was,
  // and the evidence behind it.
  const [alertTab, setAlertTab] = useState("overview"); // overview | scoring
  const [txDetailLoading, setTxDetailLoading] = useState(false);
  const [txDetailError, setTxDetailError] = useState(null);
  const [alertsPage, setAlertsPage] = useState(1);
  const [reviewAlertsPage, setReviewAlertsPage] = useState(1);
  const [reviewTxPage, setReviewTxPage] = useState(1);
  const pageSize = 20;

  async function loadAlerts() {
    if (!platformTenantId) return;
    setAlertsLoading(true);
    setAlertsError(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/alerts`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setAlerts(Array.isArray(data) ? data : []);
      setAlertsPage(1);
    } catch (err) {
      setAlertsError(err.message || "Failed to load alerts");
    } finally {
      setAlertsLoading(false);
    }
  }

  async function loadReviewQueue() {
    if (!platformTenantId) return;
    setReviewAlertsLoading(true);
    setReviewAlertsError(null);
    setReviewTxLoading(true);
    setReviewTxError(null);
    try {
      const aRes = await adminFetch(`${API_BASE}/api/v1/fraud/alerts?status=OPEN`);
      const aData = await aRes.json();
      if (!aRes.ok) throw new Error(aData.detail || aRes.statusText);
      setReviewAlerts(Array.isArray(aData) ? aData : []);
      setReviewAlertsPage(1);
    } catch (err) {
      setReviewAlerts([]);
      setReviewAlertsError(err.message || "Failed to load OPEN alerts");
    } finally {
      setReviewAlertsLoading(false);
    }
    try {
      // Ask the server for the decisions this tab shows, rather than pulling a page of
      // recent activity and filtering it here. A tenant with 1,621 blocked payments whose
      // latest 200 were all OTP challenges produced an empty "blocked" tab under the old
      // approach — the rows existed, they were just outside the window that was fetched.
      const wanted = ["REQUEST_OTP", "BLOCK", "SOFT_DECLINE", "MANUAL_REVIEW", "LIMITED_APPROVAL"];
      const params = new URLSearchParams({
        limit: "200",
        decision: (activeReviewCfg?.decisions || wanted).join(","),
      }).toString();
      const tRes = await adminFetch(`${API_BASE}/api/v1/fraud/transactions?${params}`);
      const tData = await tRes.json();
      if (!tRes.ok) throw new Error(tData.detail || tRes.statusText);
      const rows = Array.isArray(tData) ? tData : [];
      setReviewTx(rows.filter((r) => wanted.includes(r?.decision)));
      setReviewTxPage(1);
    } catch (err) {
      setReviewTx([]);
      setReviewTxError(err.message || "Failed to load transactions");
    } finally {
      setReviewTxLoading(false);
    }
  }

  async function closeAlert(alertId) {
    if (!platformTenantId || !alertId) return;
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/alerts/${encodeURIComponent(alertId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: "CLOSED" }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.detail || res.statusText);
      // Refresh both alert list and transaction preview.
      await loadReviewQueue();
    } catch (err) {
      setReviewAlertsError(err.message || "Failed to close alert");
    }
  }

  async function labelOutcomeAndClose({ alertId, transactionId, classification }) {
    if (!platformTenantId || !alertId || !transactionId || !classification) return;
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/outcome`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          transaction_id: transactionId,
          classification,
          source: "FRAUD_OPS",
          notes: null,
        }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.detail || res.statusText);
      await closeAlert(alertId);
    } catch (err) {
      setReviewAlertsError(err.message || "Failed to label fraud outcome");
    }
  }

  async function labelOutcomeAndRefresh({ transactionId, classification }) {
    if (!platformTenantId || !transactionId || !classification) return;
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/outcome`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          transaction_id: transactionId,
          classification,
          source: "FRAUD_OPS",
          notes: null,
        }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.detail || res.statusText);
      await loadReviewQueue();
    } catch (err) {
      setReviewTxError(err.message || "Failed to label fraud outcome");
    }
  }

  async function loadCustomerRisk(e) {
    e.preventDefault();
    if (!platformTenantId || !accountId.trim()) return;
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/customer-risk/${encodeURIComponent(accountId)}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setCustomerRisk(data);
    } catch (err) {
      setCustomerRisk({ error: err.message });
    }
  }

  async function runDeviceCheck(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/device-check`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account_id: "demo", amount: 0, device_id: deviceId || undefined }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setDeviceCheck(data);
    } catch (err) {
      setDeviceCheck({ risk: "ERROR", reason: err.message });
    }
  }

  async function runTransactionScore(e) {
    e.preventDefault();
    if (!platformTenantId) return;
    setTxLoading(true);
    setTxError(null);
    setTxResult(null);
    try {
      const payload = {
        transaction_id: txForm.transaction_id || `demo-${Date.now()}`,
        account_id: txForm.account_id || "demo-account",
        amount: Number(txForm.amount) || 0,
        currency: txForm.currency || "USD",
        merchant_category: txForm.merchant_category || null,
        location: txForm.location || null,
        device_id: txForm.device_id || null,
        ip_address: txForm.ip_address || null,
        timestamp: new Date().toISOString(),
      };
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/score/detail`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setTxResult(data);
    } catch (err) {
      setTxError(err.message || "Failed to score transaction");
    } finally {
      setTxLoading(false);
    }
  }

  async function loadStream() {
    if (!platformTenantId) return;
    setStreamLoading(true);
    setStreamError(null);
    try {
      const params = new URLSearchParams({ limit: "50" }).toString();
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/transactions?${params}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setStream(Array.isArray(data) ? data : []);
    } catch (err) {
      setStreamError(err.message || "Failed to load transactions");
    } finally {
      setStreamLoading(false);
    }
  }

  async function loadNetworkGraph() {
    if (!platformTenantId) return;
    setNetworkGraphLoading(true);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/network/graph?since_days=30`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setNetworkGraph(data);
    } catch (err) {
      setNetworkGraph({ error: err.message });
    } finally {
      setNetworkGraphLoading(false);
    }
  }

  async function loadRings() {
    if (!platformTenantId) return;
    setRingsLoading(true);
    setRingsError(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/network/rings?since_days=30`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setRings(Array.isArray(data) ? data : []);
    } catch (err) {
      setRings([]);
      setRingsError(err.message || "Failed to load rings");
    } finally {
      setRingsLoading(false);
    }
  }

  async function loadAnalytics() {
    if (!platformTenantId) return;
    setAnalyticsLoading(true);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/network/analytics?since_days=30`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setAnalytics(data);
    } catch (err) {
      setAnalytics({ error: err.message });
    } finally {
      setAnalyticsLoading(false);
    }
  }

  async function loadFeatureImportances() {
    if (!platformTenantId) return;
    setFeatureImpLoading(true);
    setFeatureImpError(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/feature-importances`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      const feats = Array.isArray(data?.features)
        ? data.features
        : Array.isArray(data)
          ? data
          : [];
      setFeatureImp(feats);
      setFeatureImpMeta(data?.meta && typeof data.meta === "object" ? data.meta : null);
    } catch (err) {
      setFeatureImpError(err.message || "Failed to load feature importances");
      setFeatureImpMeta(null);
    } finally {
      setFeatureImpLoading(false);
    }
  }

  async function openTxDetail(transactionId) {
    if (!platformTenantId || !transactionId) return;
    setTxDetailLoading(true);
    setTxDetailError(null);
    // Each alert opens on Overview. Carrying the last one's tab over drops an analyst into a
    // SHAP dump for a transaction they have not read the decision on yet.
    setAlertTab("overview");
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/fraud/transactions/${encodeURIComponent(transactionId)}/detail`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setTxDetail(data);
    } catch (err) {
      setTxDetail(null);
      setTxDetailError(err.message || "Failed to load transaction detail");
    } finally {
      setTxDetailLoading(false);
    }
  }

  useEffect(() => {
    if (!platformTenantId) return;
    loadAlerts();
    loadReviewQueue();
    loadFeatureImportances();
    loadStream();
  }, [platformTenantId]);

  const reviewQueueConfig = {
    "stepup-block": {
      alertTypes: ["FRAUD_RISK_BLOCK", "STEP_UP_REQUIRED"],
      decisions: ["BLOCK", "REQUEST_OTP"],
      label: "BLOCK / REQUEST_OTP",
    },
    "soft-decline": {
      alertTypes: ["SOFT_DECLINE_REVIEW"],
      decisions: ["SOFT_DECLINE"],
      label: "SOFT_DECLINE",
    },
    "manual-review": {
      alertTypes: ["MANUAL_REVIEW_QUEUE"],
      decisions: ["MANUAL_REVIEW"],
      label: "MANUAL_REVIEW",
    },
    "limited-approval": {
      alertTypes: ["LIMITED_APPROVAL_WATCH"],
      decisions: ["LIMITED_APPROVAL"],
      label: "LIMITED_APPROVAL",
    },
    all: {
      alertTypes: null,
      decisions: null,
      label: "ALL OPEN",
    },
  };

  const activeReviewCfg = reviewQueueConfig[reviewQueueMode] || reviewQueueConfig["stepup-block"];

  // The queue is now fetched per tab, so changing tab has to refetch. The effect above only
  // watches the tenant, which was harmless while every tab filtered the same downloaded page
  // and is not any more: without this, switching to "blocked" would keep showing whichever
  // decisions were fetched on mount.
  useEffect(() => {
    if (!platformTenantId) return;
    loadReviewQueue();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reviewQueueMode]);

  const filteredReviewAlerts = Array.isArray(reviewAlerts)
    ? reviewAlerts.filter((a) => !activeReviewCfg.alertTypes || activeReviewCfg.alertTypes.includes(a.alert_type))
    : [];
  const filteredReviewTx = Array.isArray(reviewTx)
    ? reviewTx.filter((t) => !activeReviewCfg.decisions || activeReviewCfg.decisions.includes(t.decision))
    : [];

  const severityPillClass = (sev) => {
    const s = String(sev || "").toUpperCase();
    if (s === "CRITICAL") return "border-red-500/70 bg-red-500/10 text-red-700";
    if (s === "HIGH") return "border-amber-500/70 bg-amber-500/10 text-amber-700";
    if (s === "MEDIUM") return "border-cyan-500/60 bg-cyan-500/10 text-cyan-700";
    if (s === "LOW") return "border-slate-600 bg-black/[0.04] text-slate-200";
    return "border-slate-600 bg-black/[0.04] text-slate-200";
  };

  if (platformTenantId && tenantRegLoading) {
    return (
      <div className="px-10 py-8">
        <p className="text-sm text-slate-400">Checking fraud model registration…</p>
      </div>
    );
  }
  if (platformTenantId && !fraudModelRegistered) {
    return (
      <div className="px-10 py-8 space-y-4">
        <p className="text-slate-500 text-2xs tracking-wider uppercase">Fraud ops</p>
        <ModelRegistryGateNotice
          title="Fraud ops is not available for this bank yet"
          body="This workspace shows model-backed scores, feature importances, and fraud monitoring. Register at least one fraud model for this tenant in Model registry before using Fraud Ops."
          onOpenRegistry={onOpenModelRegistry}
        />
      </div>
    );
  }

  return (
    <div className="px-10 py-8 space-y-8">
      {!platformTenantId && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs text-amber-700/90">
          Select a bank at login to load Fraud Ops.
        </div>
      )}

      <div className="flex gap-2 flex-wrap border-b border-slate-800/70 pb-3">
        {["main", "review-queue", "network-graph", "ring-alerts", "network-analytics"].map((tab) => (
          <button
            key={tab}
            type="button"
            onClick={() => {
              setFraudSubTab(tab);
              // Close the open alert when the desk changes. It was staying open, so switching
              // from the review queue to the network graph left a transaction detail sitting
              // above a graph it has nothing to do with. The two desks clear their selection
              // the same way when the filter changes.
              setTxDetail(null);
            }}
            className={`px-3.5 py-2 rounded-full text-2xs uppercase tracking-[0.18em] transition ${
              fraudSubTab === tab
                ? "text-ink bg-gradient-to-r from-cyan-300 to-emerald-300 shadow-[0_8px_30px_rgba(56,189,248,0.18)]"
                : "text-slate-400 hover:text-slate-200 bg-black/0 hover:bg-black/[0.04]"
            }`}
          >
            {tab === "main"
              ? "Alerts & Simulator"
              : tab === "review-queue"
              ? "OTP / Blocked"
              : tab.replace(/-/g, " ")}
          </button>
        ))}
      </div>

      {/* ── Which half of the open alert: its own row, under the main tabs ────
          Placed here rather than inside the detail card so it reads as the second level of
          navigation it is, matching the fraud desk and the agent inbox. Only once an alert is
          clicked — there is nothing to divide until then. */}
      {txDetail && (
        <div className="flex items-center gap-1 border-b border-slate-800 -mt-2">
          {[
            ["overview", "Overview"],
            ["scoring", "Model evidence"],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setAlertTab(key)}
              aria-current={alertTab === key ? "page" : undefined}
              className={`relative px-4 py-2 text-sm transition-colors rounded-t-md focus:outline-none focus-visible:ring-2 focus-visible:ring-cyan-600 ${
                alertTab === key ? "text-slate-100" : "text-slate-500 hover:text-slate-300"
              }`}
            >
              {label}
              {alertTab === key && (
                <span className="absolute left-3 right-3 -bottom-px h-0.5 bg-cyan-600 rounded-full" />
              )}
            </button>
          ))}
          <span className="ml-auto pr-1 text-2xs text-slate-600 font-mono truncate max-w-[45%]">
            {txDetail.transaction_id}
          </span>
        </div>
      )}

      {txDetail && (
        <div className="rounded-2xl border border-slate-800 bg-slate-950/60 p-5">
          <div className="flex items-center justify-between gap-3 mb-3">
            <div>
              <p className="text-2xs text-slate-400 uppercase tracking-wider">Transaction detail</p>
              <p className="text-xs text-slate-500">{txDetail.transaction_id}</p>
            </div>
            <button
              type="button"
              onClick={() => setTxDetail(null)}
              className="px-3 py-1.5 rounded-md border border-slate-600 text-xs text-slate-300 hover:bg-black/[0.04]"
            >
              Close
            </button>
          </div>

          {txDetailError && <p className="text-xs text-red-600 mb-2">{txDetailError}</p>}
          {txDetailLoading && <p className="text-xs text-slate-500">Loading…</p>}

          {/* Overview: what the engine decided and what it decided it about. Hidden with a class
              rather than unmounted, so an expanded SHAP block on the other tab stays expanded. */}
          <div className={alertTab === "overview" ? "" : "hidden"}>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-2xs text-slate-500 uppercase mb-1">Decision</p>
              <p className="text-slate-100 font-semibold">{txDetail.decision ?? "—"}</p>
              <p className="text-slate-500 text-xs">Score: {txDetail.fraud_score ?? "—"}</p>
              <p className="text-slate-500 text-xs">Confidence: {txDetail.confidence ?? "—"}</p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-2xs text-slate-500 uppercase mb-1">Transaction</p>
              <p className="text-slate-200">{txDetail.currency} {Number(txDetail.amount || 0).toFixed(2)}</p>
              <p className="text-slate-500 text-xs">Account: {txDetail.account_id}</p>
              <p className="text-slate-500 text-xs">Status: {txDetail.status}</p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-2xs text-slate-500 uppercase mb-1">Meta</p>
              <p className="text-slate-500 text-xs">MCC: {txDetail.merchant_category ?? "—"}</p>
              <p className="text-slate-500 text-xs">Location: {txDetail.location_country ?? "—"}</p>
              <p className="text-slate-500 text-xs">Time: {txDetail.tx_timestamp ? new Date(txDetail.tx_timestamp).toLocaleString() : "—"}</p>
            </div>
          </div>

          {Array.isArray(txDetail.reasons) && txDetail.reasons.length > 0 && (
            <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs">
              <p className="text-2xs text-slate-500 uppercase mb-2">Reasons</p>
              <div className="flex flex-wrap gap-2">
                {txDetail.reasons.map((r, i) => (
                  <span key={i} className="px-2 py-1 rounded-full bg-black/[0.04] border border-slate-700 text-slate-200">
                    {r}
                  </span>
                ))}
              </div>
            </div>
          )}

          </div>{/* end Overview */}

          {/* Model evidence: the numbers behind the decision, and the raw vectors under them.
              Separated because an analyst triaging a queue wants the first tab, and an analyst
              arguing with a score wants this one — and putting both in one column meant
              scrolling past SHAP output to reach the reasons. */}
          <div className={alertTab === "scoring" ? "" : "hidden"}>
          <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-2xs text-slate-500 uppercase mb-2">Scores</p>
              <p className="text-slate-400">LGBM: <span className="text-slate-200">{txDetail.lgbm_score ?? "—"}</span></p>
              <p className="text-slate-400">Anomaly: <span className="text-slate-200">{txDetail.anomaly_score ?? "—"}</span></p>
              <p className="text-slate-400">Rule: <span className="text-slate-200">{txDetail.rule_score ?? "—"}</span></p>
              <p className="text-slate-400">Model version: <span className="text-slate-200">{txDetail.model_version ?? "—"}</span></p>
              <p className="text-slate-400">Latency: <span className="text-slate-200">{txDetail.processing_time_ms ?? "—"}ms</span></p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-2xs text-slate-500 uppercase mb-2">Raw</p>
              <details className="text-slate-300">
                <summary className="cursor-pointer text-slate-400 hover:text-slate-200">Feature vector</summary>
                <pre className="mt-2 text-xs overflow-auto max-h-64 bg-slate-950 p-2 rounded border border-slate-800">{JSON.stringify(txDetail.feature_vector || {}, null, 2)}</pre>
              </details>
              <details className="text-slate-300 mt-2">
                <summary className="cursor-pointer text-slate-400 hover:text-slate-200">SHAP values</summary>
                <pre className="mt-2 text-xs overflow-auto max-h-64 bg-slate-950 p-2 rounded border border-slate-800">{JSON.stringify(txDetail.shap_values || {}, null, 2)}</pre>
              </details>
            </div>
          </div>
          </div>{/* end Model evidence */}
        </div>
      )}

      {fraudSubTab === "review-queue" && (
        <div className="space-y-6">
          <div className="flex items-start justify-between gap-3 flex-wrap">
            <div className="space-y-2">
              <h3 className="text-sm font-semibold text-slate-200">Fraud Review Queue</h3>
              <div className="flex flex-wrap gap-2">
                {[
                  ["stepup-block", "Step-up / Block"],
                  ["soft-decline", "Soft decline"],
                  ["manual-review", "Manual review"],
                  ["limited-approval", "Limited approval"],
                  ["all", "All open"],
                ].map(([mode, label]) => (
                  <button
                    key={mode}
                    type="button"
                    onClick={() => { setReviewQueueMode(mode); setReviewAlertsPage(1); setReviewTxPage(1); }}
                    className={`px-3 py-1 rounded border text-2xs uppercase tracking-wider transition ${
                      reviewQueueMode === mode
                        ? "border-cyan-400/60 bg-cyan-400/10 text-cyan-700"
                        : "border-slate-600 bg-black/0 text-slate-400 hover:bg-black/[0.04]"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <button
              type="button"
              onClick={loadReviewQueue}
              disabled={!platformTenantId || reviewAlertsLoading || reviewTxLoading}
              className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50 h-fit"
            >
              {(reviewAlertsLoading || reviewTxLoading) ? "Loading…" : "Refresh"}
            </button>
          </div>

          <div className="rounded-lg border border-slate-700 bg-slate-900/60 overflow-x-auto">
            <div className="px-4 py-3 border-b border-slate-700">
              <p className="text-2xs text-slate-500 uppercase tracking-wider">OPEN fraud alerts ({activeReviewCfg.label})</p>
            </div>
            {reviewAlertsError && <p className="px-4 py-3 text-xs text-red-600">{reviewAlertsError}</p>}
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-700 text-slate-500 uppercase tracking-wider">
                  <th className="p-3">Alert</th>
                  <th className="p-3">Transaction</th>
                  <th className="p-3">Account</th>
                  <th className="p-3">Severity</th>
                  <th className="p-3">Action</th>
                  <th className="p-3">Created</th>
                </tr>
              </thead>
              <tbody>
                {filteredReviewAlerts.length === 0 && !reviewAlertsLoading && (
                  <tr><td colSpan={6} className="p-4 text-slate-500">No OPEN alerts.</td></tr>
                )}
                {filteredReviewAlerts
                  .slice((reviewAlertsPage - 1) * pageSize, reviewAlertsPage * pageSize)
                  .map((a) => (
                  <tr
                    key={a.alert_id}
                    className="border-b border-slate-800 hover:bg-black/[0.04] cursor-pointer"
                    onClick={() => openTxDetail(a.transaction_id)}
                  >
                    <td className="p-3 font-mono text-slate-400">{String(a.alert_id).slice(0, 8)}…</td>
                    <td className="p-3 font-mono">{String(a.transaction_id).slice(0, 8)}…</td>
                    <td className="p-3">{a.account_id ?? "—"}</td>
                    <td className="p-3">
                      <span className={`inline-flex items-center px-2 py-0.5 rounded border ${severityPillClass(a.severity)}`}>
                        {a.severity}
                      </span>
                    </td>
                    <td className="p-3">
                      <div className="flex flex-wrap gap-2 items-center">
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); labelOutcomeAndClose({ alertId: a.alert_id, transactionId: a.transaction_id, classification: "CONFIRMED_FRAUD" }); }}
                          className="px-2 py-1 rounded border border-red-500/60 text-xs text-red-700 hover:bg-red-500/10"
                        >
                          Fraud
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); labelOutcomeAndClose({ alertId: a.alert_id, transactionId: a.transaction_id, classification: "FALSE_POSITIVE" }); }}
                          className="px-2 py-1 rounded border border-amber-500/60 text-xs text-amber-700 hover:bg-amber-500/10"
                        >
                          False +
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); labelOutcomeAndClose({ alertId: a.alert_id, transactionId: a.transaction_id, classification: "CONFIRMED_LEGIT" }); }}
                          className="px-2 py-1 rounded border border-emerald-500/60 text-xs text-emerald-700 hover:bg-emerald-500/10"
                        >
                          Legit
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); closeAlert(a.alert_id); }}
                          className="px-2 py-1 rounded border border-slate-600 text-xs text-slate-300 hover:bg-black/[0.04]"
                        >
                          Close
                        </button>
                      </div>
                    </td>
                    <td className="p-3 text-slate-500">{a.created_at ? new Date(a.created_at).toLocaleString() : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {filteredReviewAlerts.length > pageSize && (
              <div className="flex justify-end items-center gap-3 px-4 py-2 border-t border-slate-800 text-xs text-slate-500">
                <span>
                  Page {reviewAlertsPage} of {Math.ceil(filteredReviewAlerts.length / pageSize)}
                </span>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={reviewAlertsPage === 1}
                    onClick={() => setReviewAlertsPage((p) => Math.max(1, p - 1))}
                    className="px-2 py-1 rounded border border-slate-600 disabled:opacity-40"
                  >
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={reviewAlertsPage >= Math.ceil(filteredReviewAlerts.length / pageSize)}
                    onClick={() =>
                      setReviewAlertsPage((p) => Math.min(Math.ceil(filteredReviewAlerts.length / pageSize), p + 1))
                    }
                    className="px-2 py-1 rounded border border-slate-600 disabled:opacity-40"
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-700 bg-slate-900/60 overflow-x-auto">
            <div className="px-4 py-3 border-b border-slate-700">
              <p className="text-2xs text-slate-500 uppercase tracking-wider">Recent scored transactions (filtered: {activeReviewCfg.label})</p>
            </div>
            {reviewTxError && <p className="px-4 py-3 text-xs text-red-600">{reviewTxError}</p>}
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-700 text-slate-500 uppercase tracking-wider">
                  <th className="p-3">Time</th>
                  <th className="p-3">Account</th>
                  <th className="p-3">Amount</th>
                  <th className="p-3">Decision</th>
                  <th className="p-3">Score</th>
                  <th className="p-3">Status</th>
                  <th className="p-3">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredReviewTx.length === 0 && !reviewTxLoading && (
                  <tr><td colSpan={7} className="p-4 text-slate-400">
                    {reviewTx.length === 0 ? (
                      /* Nothing actionable at all for this bank — almost always the wrong
                         bank is selected. Saying "no BLOCK decisions" here is true and
                         useless: it reads as a broken screen rather than an empty one. */
                      <>
                        <span className="text-slate-200">
                          {activeBankName || "This bank"} has no scored transactions yet.
                        </span>
                        <span className="block mt-1 text-xs text-slate-500">
                          Nothing has been through fraud scoring for it. Switch banks at the
                          top, or send a payment through the app or simulator to create some.
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="text-slate-200">
                          No {activeReviewCfg.label} decisions in the last 200 scored.
                        </span>
                        <span className="block mt-1 text-xs text-slate-500">
                          {activeBankName || "This bank"} has {reviewTx.length} recent
                          decision{reviewTx.length === 1 ? "" : "s"}, none of them{" "}
                          {activeReviewCfg.label}. Try another tab.
                        </span>
                      </>
                    )}
                  </td></tr>
                )}
                {filteredReviewTx
                  .slice((reviewTxPage - 1) * pageSize, reviewTxPage * pageSize)
                  .map((t) => (
                  <tr
                    key={t.transaction_id}
                    className="border-b border-slate-800 hover:bg-black/[0.04] cursor-pointer"
                    onClick={() => openTxDetail(t.transaction_id)}
                  >
                    <td className="p-3 text-slate-500">{t.created_at ? new Date(t.created_at).toLocaleString() : "—"}</td>
                    <td className="p-3">{t.account_id ?? "—"}</td>
                    <td className="p-3">{t.currency} {Number(t.amount || 0).toFixed(2)}</td>
                    <td className="p-3">{t.decision ?? "—"}</td>
                    <td className="p-3">{typeof t.fraud_score === "number" ? t.fraud_score.toFixed(3) : (t.fraud_score ?? "—")}</td>
                    <td className="p-3">{t.status ?? "—"}</td>
                    <td className="p-3">
                      <div className="flex flex-wrap gap-2 items-center">
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); labelOutcomeAndRefresh({ transactionId: t.transaction_id, classification: "CONFIRMED_FRAUD" }); }}
                          className="px-2 py-1 rounded border border-red-500/60 text-xs text-red-700 hover:bg-red-500/10"
                        >
                          Fraud
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); labelOutcomeAndRefresh({ transactionId: t.transaction_id, classification: "FALSE_POSITIVE" }); }}
                          className="px-2 py-1 rounded border border-amber-500/60 text-xs text-amber-700 hover:bg-amber-500/10"
                        >
                          False +
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); labelOutcomeAndRefresh({ transactionId: t.transaction_id, classification: "CONFIRMED_LEGIT" }); }}
                          className="px-2 py-1 rounded border border-emerald-500/60 text-xs text-emerald-700 hover:bg-emerald-500/10"
                        >
                          Legit
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {filteredReviewTx.length > pageSize && (
              <div className="flex justify-end items-center gap-3 px-4 py-2 border-t border-slate-800 text-xs text-slate-500">
                <span>
                  Page {reviewTxPage} of {Math.ceil(filteredReviewTx.length / pageSize)}
                </span>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={reviewTxPage === 1}
                    onClick={() => setReviewTxPage((p) => Math.max(1, p - 1))}
                    className="px-2 py-1 rounded border border-slate-600 disabled:opacity-40"
                  >
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={reviewTxPage >= Math.ceil(filteredReviewTx.length / pageSize)}
                    onClick={() =>
                      setReviewTxPage((p) => Math.min(Math.ceil(filteredReviewTx.length / pageSize), p + 1))
                    }
                    className="px-2 py-1 rounded border border-slate-600 disabled:opacity-40"
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {fraudSubTab === "network-graph" && (
        <div>
          <div className="flex items-center gap-3 mb-3">
            <h3 className="text-sm font-semibold text-slate-200">Fraud Network Graph</h3>
            <button
              type="button"
              onClick={loadNetworkGraph}
              disabled={!platformTenantId || networkGraphLoading}
              className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50"
            >
              <BusyLabel busy={networkGraphLoading} busyText="Loading…">Load graph</BusyLabel>
            </button>
          </div>
          {networkGraph?.error && <p className="text-xs text-red-600 mb-2">{networkGraph.error}</p>}
          {networkGraph?.nodes && (
            <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4 space-y-4">
              <div>
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Nodes ({networkGraph.nodes.length})</p>
                <div className="flex flex-wrap gap-2">
                  {networkGraph.nodes.slice(0, 80).map((n) => (
                    <span
                      key={n.id}
                      className={`px-2 py-1 rounded text-xs font-mono ${
                        n.type === "device" ? "bg-amber-500/20 text-amber-600" :
                        n.type === "ip" ? "bg-blue-500/20 text-blue-600" :
                        n.type === "merchant" ? "bg-purple-500/20 text-purple-600" : "bg-slate-600/50 text-slate-300"
                      }`}
                    >
                      {n.type}: {String(n.id).replace(/^(acc|dev|ip|merchant):/, "")}
                    </span>
                  ))}
                  {networkGraph.nodes.length > 80 && <span className="text-slate-500 text-xs">+{networkGraph.nodes.length - 80} more</span>}
                </div>
              </div>
              <div>
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Edges ({networkGraph.edges.length})</p>
                <div className="flex flex-wrap gap-2 text-xs font-mono text-slate-400">
                  {networkGraph.edges.slice(0, 50).map((e, i) => (
                    <span key={i} className="px-2 py-1 rounded bg-slate-800/70">{e.source} → {e.target}</span>
                  ))}
                  {networkGraph.edges.length > 50 && <span className="text-slate-500">+{networkGraph.edges.length - 50} more</span>}
                </div>
              </div>
            </div>
          )}
          {!networkGraph?.nodes && !networkGraph?.error && !networkGraphLoading && (
            <p className="text-xs text-slate-500">Click &quot;Load graph&quot; to fetch accounts, devices, IPs, merchants.</p>
          )}
        </div>
      )}

      {fraudSubTab === "ring-alerts" && (
        <div>
          <div className="flex items-center gap-3 mb-3">
            <h3 className="text-sm font-semibold text-slate-200">Fraud Ring Alerts</h3>
            <button
              type="button"
              onClick={loadRings}
              disabled={!platformTenantId || ringsLoading}
              className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50"
            >
              <BusyLabel busy={ringsLoading} busyText="Loading…">Refresh</BusyLabel>
            </button>
          </div>
          {ringsError && <p className="text-xs text-red-600 mb-2">{ringsError}</p>}
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-700 text-slate-500 uppercase tracking-wider">
                  <th className="p-3">Type</th>
                  <th className="p-3">Entity ID</th>
                  <th className="p-3">Account count</th>
                  <th className="p-3">Size / nodes</th>
                </tr>
              </thead>
              <tbody>
                {rings.length === 0 && !ringsLoading && (
                  <tr><td colSpan={4} className="p-4 text-slate-500">No rings detected (yet). Generate cross-account reuse (same device/IP across 3+ accounts) then refresh.</td></tr>
                )}
                {rings.map((r, i) => (
                  <tr key={i} className="border-b border-slate-800">
                    <td className="p-3">{r.type}</td>
                    <td className="p-3 font-mono">{r.entity_id ?? "—"}</td>
                    <td className="p-3">{r.account_count ?? "—"}</td>
                    <td className="p-3">{r.size ?? (r.nodes?.length ? String(r.nodes.length) : "—")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {fraudSubTab === "network-analytics" && (
        <div>
          <div className="flex items-center gap-3 mb-3">
            <h3 className="text-sm font-semibold text-slate-200">Network Risk Analytics</h3>
            <button
              type="button"
              onClick={loadAnalytics}
              disabled={!platformTenantId || analyticsLoading}
              className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50"
            >
              <BusyLabel busy={analyticsLoading} busyText="Loading…">Refresh</BusyLabel>
            </button>
          </div>
          {analytics?.error && <p className="text-xs text-red-600 mb-2">{analytics.error}</p>}
          {analytics?.accounts_per_device && (
            <div className="space-y-6">
              <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4">
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Accounts per device (top 20)</p>
                <ul className="space-y-1 text-xs">
                  {analytics.accounts_per_device.slice(0, 20).map((d, i) => (
                    <li key={i} className="flex justify-between"><span className="font-mono text-slate-400">{d.device_id}</span><span>{d.account_count}</span></li>
                  ))}
                </ul>
              </div>
              <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4">
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Shared IP usage (top 20)</p>
                <ul className="space-y-1 text-xs">
                  {analytics.shared_ip_usage?.slice(0, 20).map((s, i) => (
                    <li key={i} className="flex justify-between"><span className="font-mono text-slate-400">{s.ip}</span><span>{s.account_count}</span></li>
                  ))}
                </ul>
              </div>
              <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4">
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Fraud clusters</p>
                <ul className="space-y-1 text-xs">
                  {(analytics.fraud_clusters || []).map((c, i) => (
                    <li key={i}>{c.type}: {c.entity_id ?? "—"} ({c.account_count ?? 0} accounts)</li>
                  ))}
                  {(!analytics.fraud_clusters || analytics.fraud_clusters.length === 0) && <li className="text-slate-500">None</li>}
                </ul>
              </div>
              <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4">
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">High-risk merchants</p>
                <ul className="space-y-1 text-xs">
                  {(analytics.high_risk_merchants || []).slice(0, 20).map((m, i) => (
                    <li key={i} className="flex justify-between"><span className="font-mono text-slate-400">{m.merchant_id}</span><span>{(m.fraud_rate * 100).toFixed(1)}% ({m.total_transactions} tx)</span></li>
                  ))}
                  {(!analytics.high_risk_merchants || analytics.high_risk_merchants.length === 0) && <li className="text-slate-500">None</li>}
                </ul>
              </div>
            </div>
          )}
          {!analytics?.accounts_per_device && !analytics?.error && !analyticsLoading && (
            <p className="text-xs text-slate-500">Click &quot;Refresh&quot; to load network analytics.</p>
          )}
        </div>
      )}

      {fraudSubTab === "main" && (
      <>
      <div>
        <div className="flex items-center gap-3 mb-3">
          <h3 className="text-sm font-semibold text-slate-200">Fraud Alerts</h3>
          <button
            type="button"
            onClick={loadAlerts}
            disabled={!platformTenantId || alertsLoading}
            className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50"
          >
            <BusyLabel busy={alertsLoading} busyText="Loading…">Refresh</BusyLabel>
          </button>
        </div>
        {alertsError && <p className="text-xs text-red-600 mb-2">{alertsError}</p>}
        <div className="rounded-lg border border-slate-700 bg-slate-900/60 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-700 text-slate-500 uppercase tracking-wider">
                <th className="p-3">Alert ID</th>
                <th className="p-3">Transaction</th>
                <th className="p-3">Account</th>
                <th className="p-3">Type</th>
                <th className="p-3">Severity</th>
                <th className="p-3">Status</th>
                <th className="p-3">Created</th>
              </tr>
            </thead>
            <tbody>
              {alerts.length === 0 && !alertsLoading && (
                <tr><td colSpan={7} className="p-4 text-slate-500">No alerts found. Click Refresh.</td></tr>
              )}
              {alerts
                .slice((alertsPage - 1) * pageSize, alertsPage * pageSize)
                .map((a) => (
                <tr
                  key={a.alert_id}
                  className="border-b border-slate-800 hover:bg-black/[0.04] cursor-pointer"
                  onClick={() => openTxDetail(a.transaction_id)}
                >
                  <td className="p-3 font-mono text-slate-400">{String(a.alert_id).slice(0, 8)}…</td>
                  <td className="p-3 font-mono">{String(a.transaction_id).slice(0, 8)}…</td>
                  <td className="p-3">{a.account_id ?? "—"}</td>
                  <td className="p-3">{a.alert_type}</td>
                  <td className="p-3">{a.severity}</td>
                  <td className="p-3">{a.status}</td>
                  <td className="p-3 text-slate-500">{a.created_at ? new Date(a.created_at).toLocaleString() : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {alerts.length > pageSize && (
            <div className="flex justify-end items-center gap-3 px-4 py-2 border-t border-slate-800 text-xs text-slate-500">
              <span>
                Page {alertsPage} of {Math.ceil(alerts.length / pageSize)}
              </span>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={alertsPage === 1}
                  onClick={() => setAlertsPage((p) => Math.max(1, p - 1))}
                  className="px-2 py-1 rounded border border-slate-600 disabled:opacity-40"
                >
                  Prev
                </button>
                <button
                  type="button"
                  disabled={alertsPage >= Math.ceil(alerts.length / pageSize)}
                  onClick={() =>
                    setAlertsPage((p) => Math.min(Math.ceil(alerts.length / pageSize), p + 1))
                  }
                  className="px-2 py-1 rounded border border-slate-600 disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      <div>
        <h3 className="text-sm font-semibold text-slate-200 mb-3">Customer Risk Profile</h3>
        <form onSubmit={loadCustomerRisk} className="flex gap-2 mb-2">
          <input
            type="text"
            value={accountId}
            onChange={(e) => setAccountId(e.target.value)}
            placeholder="Account ID"
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm w-48"
          />
          <button type="submit" disabled={!platformTenantId} className="px-4 py-2 rounded border border-slate-600 text-xs uppercase text-slate-300 disabled:opacity-50">Lookup</button>
        </form>
        {customerRisk && !customerRisk.error && (
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4 text-xs space-y-1">
            <p><span className="text-slate-500">Risk score:</span> {customerRisk.risk_score}</p>
            <p><span className="text-slate-500">Avg transaction:</span> {customerRisk.avg_transaction ?? "—"}</p>
            <p><span className="text-slate-500">Max transaction:</span> {customerRisk.max_transaction ?? "—"}</p>
            <p><span className="text-slate-500">Usual location:</span> {customerRisk.usual_location ?? "—"}</p>
          </div>
        )}
        {customerRisk?.error && <p className="text-red-600 text-xs">{customerRisk.error}</p>}
      </div>

      <div>
        <h3 className="text-sm font-semibold text-slate-200 mb-3">Device Check</h3>
        <form onSubmit={runDeviceCheck} className="flex gap-2 mb-2">
          <input
            type="text"
            value={deviceId}
            onChange={(e) => setDeviceId(e.target.value)}
            placeholder="Device ID"
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200 text-sm w-48"
          />
          <button type="submit" disabled={!platformTenantId} className="px-4 py-2 rounded border border-slate-600 text-xs uppercase text-slate-300 disabled:opacity-50">Check</button>
        </form>
        {deviceCheck && (
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4 text-xs">
            <p><span className="text-slate-500">Risk:</span> {deviceCheck.risk}</p>
            <p><span className="text-slate-500">Known:</span> {deviceCheck.is_known ? "Yes" : "No"}</p>
            {deviceCheck.reason && <p className="text-slate-400">{deviceCheck.reason}</p>}
          </div>
        )}
      </div>

      <div>
        <h3 className="text-sm font-semibold text-slate-200 mb-3">Transaction Fraud Simulator</h3>
        <form onSubmit={runTransactionScore} className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-3 text-xs">
          <input
            type="text"
            placeholder="Account ID"
            value={txForm.account_id}
            onChange={(e) => setTxForm((f) => ({ ...f, account_id: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <input
            type="number"
            step="0.01"
            placeholder="Amount"
            value={txForm.amount}
            onChange={(e) => setTxForm((f) => ({ ...f, amount: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <input
            type="text"
            placeholder="Currency (USD)"
            value={txForm.currency}
            onChange={(e) => setTxForm((f) => ({ ...f, currency: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <input
            type="text"
            placeholder="Merchant category (e.g. GAMBLING)"
            value={txForm.merchant_category}
            onChange={(e) => setTxForm((f) => ({ ...f, merchant_category: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <input
            type="text"
            placeholder="Location country code (e.g. GH)"
            value={txForm.location}
            onChange={(e) => setTxForm((f) => ({ ...f, location: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <input
            type="text"
            placeholder="Device ID"
            value={txForm.device_id}
            onChange={(e) => setTxForm((f) => ({ ...f, device_id: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <input
            type="text"
            placeholder="IP address (optional)"
            value={txForm.ip_address}
            onChange={(e) => setTxForm((f) => ({ ...f, ip_address: e.target.value }))}
            className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-2 text-slate-200"
          />
          <button
            type="submit"
            disabled={!platformTenantId || txLoading}
            className="md:col-span-3 px-4 py-2 rounded border border-slate-600 text-xs uppercase text-slate-300 disabled:opacity-50"
          >
            <BusyLabel busy={txLoading} busyText="Scoring…">Score transaction</BusyLabel>
          </button>
        </form>
        {txError && <p className="text-xs text-red-600 mb-2">{txError}</p>}
        {txResult && (
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4 text-xs space-y-1">
            <p><span className="text-slate-500">Decision:</span> {txResult.decision}</p>
            <p><span className="text-slate-500">Risk score:</span> {txResult.risk_score}</p>
            <p><span className="text-slate-500">Model score:</span> {txResult.model_score}</p>
            <p><span className="text-slate-500">Anomaly score:</span> {txResult.anomaly_score ?? "—"}</p>
            <p><span className="text-slate-500">Rule score:</span> {txResult.rule_score}</p>
            {txResult.network_risk_score != null && <p><span className="text-slate-500">Network risk score:</span> {txResult.network_risk_score}</p>}
            <p><span className="text-slate-500">Reasons:</span> {txResult.reasons?.join("; ")}</p>
          </div>
        )}
      </div>

      <div>
        <div className="flex items-center gap-3 mb-3 mt-6">
          <h3 className="text-sm font-semibold text-slate-200">Model Feature Importance</h3>
          <button
            type="button"
            onClick={loadFeatureImportances}
            disabled={!platformTenantId || featureImpLoading}
            className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50"
          >
            {featureImpLoading ? "Loading…" : featureImp.length ? "Refresh" : "Load"}
          </button>
        </div>
        {featureImpError && <p className="text-xs text-red-600 mb-2">{featureImpError}</p>}
        {featureImpMeta && (
          <p className="text-xs text-slate-500 mb-2">
            {featureImpMeta.resolved_from === "routed_artifact" && (
              <>
                Showing importances from the{" "}
                <span className="text-slate-300">routed fraud artifact</span>
                {featureImpMeta.route_source ? (
                  <>
                    {" "}
                    (<span className="font-mono text-slate-400">{featureImpMeta.route_source}</span>
                    {featureImpMeta.model_version ? (
                      <>
                        , <span className="font-mono text-slate-400">{featureImpMeta.model_version}</span>
                      </>
                    ) : null}
                    )
                  </>
                ) : null}
                {featureImpMeta.artifact_uri ? (
                  <>
                    {" "}
                    ·{" "}
                    <span className="font-mono text-slate-500 break-all">{featureImpMeta.artifact_uri}</span>
                  </>
                ) : null}
              </>
            )}
            {featureImpMeta.resolved_from === "global_default" && (
              <>
                Showing importances from the{" "}
                <span className="text-slate-300">default bundled fraud model</span>
                {featureImpMeta.reason ? (
                  <>
                    {" "}
                    (<span className="text-slate-400">{String(featureImpMeta.reason).replace(/_/g, " ")}</span>)
                  </>
                ) : null}
                {featureImpMeta.route_source && featureImpMeta.route_source !== "tenant" ? (
                  <>
                    {" "}
                    · route <span className="font-mono text-slate-500">{featureImpMeta.route_source}</span>
                  </>
                ) : null}
              </>
            )}
            {featureImpMeta.resolved_from === "none" && (
              <span className="text-amber-700/90">
                No feature importances JSON found for the routed bundle or the default model path.
                {featureImpMeta.reason ? ` (${String(featureImpMeta.reason).replace(/_/g, " ")})` : null}
              </span>
            )}
          </p>
        )}
        {featureImp.length > 0 && (
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-4">
            <p className="text-2xs text-slate-500 uppercase tracking-wider mb-2">Top features (by gain)</p>
            <ul className="space-y-1 text-xs">
              {featureImp.slice(0, 20).map((f, i) => (
                <li key={f.feature} className="flex items-center gap-2">
                  <span className="w-6 text-right text-slate-500">{String(i + 1).padStart(2, "0")}.</span>
                  <span className="flex-1 font-mono text-slate-300">{f.feature}</span>
                  <span className="text-slate-400">{f.importance_gain.toFixed(3)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {!featureImp.length && !featureImpError && !featureImpLoading && (
          <p className="text-xs text-slate-500">
            Click &quot;Load&quot; to fetch LightGBM gain importances for the fraud bundle routed for this bank
            (falls back to the platform default if the bundle has no feature_importances.json).
          </p>
        )}
      </div>

      <div>
        <div className="flex items-center gap-3 mb-3 mt-6">
          <h3 className="text-sm font-semibold text-slate-200">Recent Transactions (Monitor)</h3>
          <button
            type="button"
            onClick={loadStream}
            disabled={!platformTenantId || streamLoading}
            className="px-3 py-1.5 rounded border border-slate-600 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-50"
          >
            <BusyLabel busy={streamLoading} busyText="Loading…">Refresh</BusyLabel>
          </button>
        </div>
        {streamError && <p className="text-xs text-red-600 mb-2">{streamError}</p>}
        <div className="rounded-lg border border-slate-700 bg-slate-900/60 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-700 text-slate-500 uppercase tracking-wider">
                <th className="p-3">Time</th>
                <th className="p-3">Account</th>
                <th className="p-3">Amount</th>
                <th className="p-3">Channel</th>
                <th className="p-3">Decision</th>
                <th className="p-3">Fraud score</th>
              </tr>
            </thead>
            <tbody>
              {stream.length === 0 && !streamLoading && (
                <tr>
                  <td colSpan={6} className="p-4 text-slate-500">
                    No transactions. Use the mobile app or simulator to generate activity.
                  </td>
                </tr>
              )}
              {stream.map((tx) => (
                <tr key={tx.transaction_id} className="border-b border-slate-800">
                  <td className="p-3 text-slate-400">
                    {tx.created_at ? new Date(tx.created_at).toLocaleString() : "—"}
                  </td>
                  <td className="p-3">{tx.account_id}</td>
                  <td className="p-3">
                    {tx.currency} {tx.amount.toFixed(2)}
                  </td>
                  <td className="p-3">{tx.channel || "—"}</td>
                  <td className="p-3">{tx.decision || "PENDING"}</td>
                  <td className="p-3">
                    {tx.fraud_score != null ? tx.fraud_score.toFixed(3) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      </>
      )}
    </div>
  );
}

/** Bundled paths the API can resolve locally (fraud = directory with lgb_fraud.txt; care = joblib file). */


export default FraudTab;
