import { useState } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";

function OnboardBankForm({ adminFetch, className = "", onCreated }) {
  const [name, setName] = useState("");
  const [countryCode, setCountryCode] = useState("GH");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError(null);
    setResult(null);
    setLoading(true);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/onboard`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), country_code: countryCode.trim() }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setResult(data);
      if (typeof onCreated === "function") onCreated(data);
    } catch (err) {
      setError(err.message || "Request failed");
    } finally {
      setLoading(false);
    }
  }

  function copyKey() {
    if (!result?.api_key) return;
    navigator.clipboard.writeText(result.api_key);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div className={className}>
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-2xs tracking-wider text-slate-500 uppercase mb-1.5">Bank name</label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Bank A"
            required
            className="w-full rounded-lg border border-slate-700 bg-slate-950/60 px-4 py-2.5 text-slate-100 placeholder-slate-500 focus:border-cyan-400 focus:outline-none"
          />
        </div>
        <div>
          <label className="block text-2xs tracking-wider text-slate-500 uppercase mb-1.5">Country code</label>
          <input
            type="text"
            value={countryCode}
            onChange={(e) => setCountryCode(e.target.value)}
            placeholder="e.g. GH"
            required
            maxLength={2}
            className="w-full rounded-lg border border-slate-700 bg-slate-950/60 px-4 py-2.5 text-slate-100 placeholder-slate-500 focus:border-cyan-400 focus:outline-none uppercase"
          />
        </div>
        {error && (
          <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-sm text-red-700">{error}</div>
        )}
        <button
          type="submit"
          disabled={loading}
          className="px-6 py-2.5 rounded-md border border-cyan-400/80 bg-cyan-500/10 text-cyan-700 text-xs tracking-wider uppercase disabled:opacity-50"
        >
          <BusyLabel busy={loading} busyText="Creating…">Onboard bank</BusyLabel>
        </button>
      </form>
      {result && (
        <div className="mt-6 rounded-xl border border-emerald-400/40 bg-emerald-500/10 p-5 space-y-3">
          <div className="text-2xs tracking-wider text-emerald-600 uppercase">Created</div>
          <div>
            <div className="text-2xs text-slate-400 uppercase mb-1">Bank ID</div>
            <code className="text-sm text-slate-100 break-all">{result.bank_id}</code>
          </div>
          <div>
            <div className="text-2xs text-slate-400 uppercase mb-1">API Key (use in X-API-Key header)</div>
            <div className="flex items-center gap-2">
              <code className="flex-1 text-sm text-slate-100 break-all bg-slate-950/80 rounded px-2 py-1.5">
                {result.api_key}
              </code>
              <button
                type="button"
                onClick={copyKey}
                className="px-3 py-1.5 rounded border border-emerald-400/70 text-xs text-emerald-700 hover:bg-emerald-500/10"
              >
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}


export default OnboardBankForm;
