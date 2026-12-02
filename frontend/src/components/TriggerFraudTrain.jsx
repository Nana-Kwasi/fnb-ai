import { useState, useEffect } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";

function TriggerFraudTrain({ adminFetch }) {
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState(null);
  const [status, setStatus] = useState(null);
  const [polling, setPolling] = useState(false);
  const [pollMs, setPollMs] = useState(5000);
  const [pollStartAt, setPollStartAt] = useState(null);

  async function loadStatus() {
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/fraud-train-status`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setStatus(data);
    } catch {
      // best-effort only
    }
  }

  useEffect(() => {
    loadStatus();
  }, []);

  // Visibility-aware polling with exponential backoff.
  useEffect(() => {
    if (!polling) return;
    let timeout = null;
    let cancelled = false;

    const tick = async () => {
      if (cancelled) return;
      // don't poll when tab is hidden
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        timeout = setTimeout(tick, pollMs);
        return;
      }
      await loadStatus();
      timeout = setTimeout(tick, pollMs);
    };

    timeout = setTimeout(tick, pollMs);
    return () => {
      cancelled = true;
      if (timeout) clearTimeout(timeout);
    };
  }, [polling, pollMs]);

  useEffect(() => {
    if (!polling) return;
    const s = status?.state;
    if (s === "done" || s === "error") {
      setPolling(false);
      return;
    }
    if (!pollStartAt) return;
    const elapsed = Date.now() - pollStartAt;
    // 0-30s: 5s, 30-90s: 10s, 90-300s: 20s, 5m+: 30s
    const next =
      elapsed < 30_000 ? 5000 : elapsed < 90_000 ? 10_000 : elapsed < 300_000 ? 20_000 : 30_000;
    if (next !== pollMs) setPollMs(next);
    // stop polling after 15 minutes regardless
    if (elapsed > 15 * 60 * 1000) setPolling(false);
  }, [status, polling, pollStartAt, pollMs]);

  async function trigger() {
    setLoading(true);
    setMessage(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/trigger-fraud-train`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || data.message || res.statusText);
      setMessage(data.message || "Training started.");
      setPollStartAt(Date.now());
      setPollMs(5000);
      setPolling(true);
    } catch (err) {
      setMessage(err.message || "Request failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <span className="inline-flex items-center rounded-md border border-amber-500/50 bg-amber-500/5 px-2.5 py-1 text-xs font-bold tracking-wider text-amber-700">
          Retrain from database
        </span>
        <span className="text-xs text-slate-500 max-w-xl">
          Trains over labelled <code className="text-slate-400">FraudOutcome</code> rows already in the database — not
          tied to a CSV upload above. The same job runs automatically on the platform schedule; this button runs it now.
        </span>
      </div>
      <p className="text-2xs text-slate-500 uppercase mb-2">Trigger fraud train</p>
      <button
        type="button"
        onClick={trigger}
        disabled={loading}
        className="px-4 py-2 rounded-md border border-amber-500/60 bg-amber-500/10 text-amber-700 text-xs tracking-wider uppercase disabled:opacity-50"
      >
        <BusyLabel busy={loading} busyText="Starting…">Trigger fraud train</BusyLabel>
      </button>
      {message && <p className="mt-2 text-xs text-slate-400">{message}</p>}
      {status && (
        <p className="mt-1 text-xs text-slate-500">
          Status:{" "}
          <span className="text-slate-200">
            {status.state === "running"
              ? "Training in progress…"
              : status.state === "done"
              ? "Done"
              : status.state === "idle"
              ? "Idle"
              : status.state}
          </span>
          {status.started_at && (
            <> · started {new Date(status.started_at).toLocaleString()}</>
          )}
          {status.finished_at && status.state === "done" && (
            <> · finished {new Date(status.finished_at).toLocaleString()}</>
          )}
        </p>
      )}
    </div>
  );
}


export default TriggerFraudTrain;
