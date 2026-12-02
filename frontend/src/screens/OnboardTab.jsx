import { useState } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";
import OnboardBankForm from "../components/OnboardBankForm";

function OnboardTab({ adminFetch }) {
  const [banks, setBanks] = useState([]);
  const [banksLoading, setBanksLoading] = useState(false);
  const [banksError, setBanksError] = useState(null);
  const [selectedBank, setSelectedBank] = useState(null);
  const [rotateLoading, setRotateLoading] = useState(false);
  const [rotateError, setRotateError] = useState(null);
  const [rotateResult, setRotateResult] = useState(null);

  async function loadBanks() {
    setBanksLoading(true);
    setBanksError(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/tenants`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setBanks(Array.isArray(data) ? data : []);
    } catch (err) {
      setBanksError(err.message || "Failed to load banks");
    } finally {
      setBanksLoading(false);
    }
  }

  async function rotateKey(id) {
    if (!id) return;
    setRotateLoading(true);
    setRotateError(null);
    setRotateResult(null);
    try {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/tenants/${id}/api-key`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      setRotateResult(data);
    } catch (err) {
      setRotateError(err.message || "Failed to rotate key");
    } finally {
      setRotateLoading(false);
    }
  }

  return (
    <div className="p-8 space-y-8">
      <div className="max-w-xl">
        <p className="text-slate-400 text-xs tracking-wider mb-6 uppercase">Onboard a new bank tenant</p>
        <OnboardBankForm adminFetch={adminFetch} />
      </div>

      <div className="rounded-2xl border border-slate-800 bg-slate-950/60 shadow-[0_18px_60px_rgba(15,23,42,0.10)]">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-800/80">
          <div>
            <p className="text-2xs text-slate-400 tracking-wider uppercase mb-1">Banks</p>
            <p className="text-xs text-slate-500">Click a bank to manage keys &amp; policy.</p>
          </div>
          <button
            type="button"
            onClick={loadBanks}
            disabled={banksLoading}
            className="px-3 py-1.5 rounded-md border border-slate-600 text-xs text-slate-300 hover:bg-black/[0.04] disabled:opacity-50"
          >
            <BusyLabel busy={banksLoading} busyText="Loading…">Refresh</BusyLabel>
          </button>
        </div>
        {banksError && <p className="px-5 py-3 text-xs text-red-600 border-b border-slate-800">{banksError}</p>}
        <div className="max-h-64 overflow-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-800 text-slate-500 uppercase tracking-wider">
                <th className="p-3">Name</th>
                <th className="p-3">Country</th>
                <th className="p-3">ID</th>
              </tr>
            </thead>
            <tbody>
              {banks.length === 0 && !banksLoading && (
                <tr>
                  <td colSpan={3} className="p-4 text-slate-500">
                    No banks yet. Onboard one to get started.
                  </td>
                </tr>
              )}
              {banks.map((b) => (
                <tr
                  key={b.id}
                  className="border-b border-slate-800 hover:bg-black/[0.04] cursor-pointer"
                  onClick={() => {
                    setSelectedBank(b);
                    setRotateResult(null);
                    setRotateError(null);
                  }}
                >
                  <td className="p-3">{b.name}</td>
                  <td className="p-3">{b.country_code}</td>
                  <td className="p-3 font-mono text-slate-500">{String(b.id).slice(0, 8)}…</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {selectedBank && (
        <div className="fixed inset-0 z-40 flex items-center justify-center bg-black/60 backdrop-blur-sm">
          <div className="w-full max-w-lg rounded-2xl border border-slate-700 bg-slate-950/95 shadow-2xl p-6 space-y-4">
            <div className="flex items-center justify-between mb-1">
              <h3 className="text-sm font-semibold text-slate-100">Manage bank</h3>
              <button
                type="button"
                onClick={() => {
                  setSelectedBank(null);
                  setRotateResult(null);
                  setRotateError(null);
                }}
                className="text-slate-400 hover:text-slate-100 text-sm"
              >
                ✕
              </button>
            </div>
            <p className="text-xs text-slate-500">
              {selectedBank.name} ({selectedBank.country_code})
            </p>
            <div>
              <div className="text-2xs text-slate-500 uppercase mb-1">Bank ID</div>
              <code className="text-xs text-slate-300 break-all bg-slate-900/80 rounded px-2 py-1.5 block">
                {selectedBank.id}
              </code>
            </div>
            <div className="space-y-2 pt-2 border-t border-slate-800 mt-2">
              <p className="text-2xs text-slate-500 uppercase">Actions</p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={rotateLoading}
                  onClick={() => rotateKey(selectedBank.id)}
                  className="px-3 py-1.5 rounded-md border border-amber-400/70 bg-amber-500/10 text-xs text-amber-700 tracking-wider uppercase disabled:opacity-50"
                >
                  <BusyLabel busy={rotateLoading} busyText="Rotating key…">Generate new API key</BusyLabel>
                </button>
                <span className="text-xs text-slate-500">
                  Old keys stop working immediately after rotation.
                </span>
              </div>
              {rotateError && <p className="text-xs text-red-600">{rotateError}</p>}
              {rotateResult && (
                <div className="mt-2 rounded-lg border border-emerald-400/60 bg-emerald-500/10 p-3 space-y-2">
                  <div className="text-2xs text-emerald-600 uppercase tracking-wider">New API key</div>
                  <code className="text-xs text-slate-100 break-all bg-slate-950/80 rounded px-2 py-1.5 block">
                    {rotateResult.api_key}
                  </code>
                  <p className="text-xs text-slate-400">
                    Copy this key now – it will not be shown again.
                  </p>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}


export default OnboardTab;
