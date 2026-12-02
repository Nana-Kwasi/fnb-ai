/**
 * Security & crisis: the bank's emergency level, locked accounts, two-person approvals,
 * the API key's network allowlist, and the signed-in person's own two-factor sign-in.
 *
 * The level moves by itself (the attack detector runs every five minutes). This screen shows
 * why, and lets people raise it at once or ask — with a second person — to lower it.
 */
import { useEffect, useState } from "react";
import { API_BASE } from "../config";

const LEVEL_STYLE = {
  NORMAL: "bg-emerald-500/15 text-emerald-700 border-emerald-500/40",
  HEIGHTENED: "bg-amber-500/15 text-amber-700 border-amber-500/40",
  LOCKDOWN: "bg-rose-500/15 text-rose-700 border-rose-500/40",
};
const LEVEL_TEXT = {
  NORMAL: "Normal operation. Payments are scored as usual.",
  HEIGHTENED: "Heightened protection. Payments from new devices, to new payees, from new places or above the cap need an OTP.",
  LOCKDOWN: "Protective lockdown. All payments are paused and customer app sessions are refused until the level drops.",
};
const SIGNAL_LABEL = {
  risk_rate: "Share of payments flagged",
  takeover_breadth: "Accounts hit from new devices",
  mule_concentration: "Many senders paying one payee",
  auto_locks: "Accounts auto-locked",
  customer_reports: "Customers reporting fraud",
};

function detailText(d, fallback) {
  if (!d) return fallback;
  if (typeof d.detail === "string") return d.detail;
  if (d.detail?.message) return d.detail.message;
  return fallback;
}

function Card({ title, children, right }) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5 mb-5">
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
        {right}
      </div>
      {children}
    </section>
  );
}

const input = "rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm";
const btn = "rounded px-3 py-2 text-sm font-semibold disabled:opacity-50";

export default function SecurityCrisisPanel({
  adminFetch,
  platformTenantId,
  platformTenantName,
  canManage,
  mfaEnabled,
  sessionHasMfa,
  onNewToken,
}) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [note, setNote] = useState(null);
  const [busy, setBusy] = useState(false);
  const [levelReason, setLevelReason] = useState("");
  const [lockAccount, setLockAccount] = useState("");
  const [lockReason, setLockReason] = useState("");
  const [releaseMethod, setReleaseMethod] = useState({});
  const [allowText, setAllowText] = useState("");
  const [allowReason, setAllowReason] = useState("");
  const [mfaSetup, setMfaSetup] = useState(null);
  const [mfaCode, setMfaCode] = useState("");

  const base = platformTenantId
    ? `${API_BASE}/api/v1/admin/security/tenants/${encodeURIComponent(platformTenantId)}`
    : null;

  async function call(url, opts = {}, okNote) {
    setBusy(true);
    setErr(null);
    setNote(null);
    try {
      const res = await adminFetch(url, {
        ...opts,
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(detailText(d, res.statusText));
      if (d?.status === "pending_second_approval") {
        setNote("Sent for second approval. A colleague must approve it below before it takes effect.");
      } else if (okNote) {
        setNote(okNote);
      }
      return d;
    } catch (e) {
      setErr(e.message || "Request failed");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function load() {
    if (!base) return;
    const res = await adminFetch(`${base}/crisis`);
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      setErr(detailText(d, "Could not load security status"));
      return;
    }
    setData(d);
    setAllowText((d.api_ip_allowlist || []).join("\n"));
  }

  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platformTenantId]);

  if (!platformTenantId) {
    return <p className="text-sm text-slate-400">Choose a bank first.</p>;
  }

  const state = data?.state || {};
  const level = state.level || "NORMAL";
  const ev = data?.evidence || {};
  const fired = new Set(ev.fired || []);
  const vals = ev.values || {};

  async function changeLevel(target, raise) {
    if (levelReason.trim().length < 10) {
      setErr("Give a reason of at least 10 characters.");
      return;
    }
    const d = await call(`${base}/crisis/${raise ? "raise" : "lower"}`, {
      method: "POST",
      body: JSON.stringify({ level: target, reason: levelReason.trim() }),
    }, raise ? `Raised to ${target}.` : null);
    if (d) {
      setLevelReason("");
      load();
    }
  }

  return (
    <div className="max-w-5xl">
      <p className="text-slate-400 text-2xs tracking-wider mb-1 uppercase">Security &amp; crisis</p>
      <h2 className="text-lg font-semibold text-slate-100 mb-4">{platformTenantName || "Bank"}</h2>
      {err && <p className="mb-4 rounded border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-700">{err}</p>}
      {note && <p className="mb-4 rounded border border-cyan-500/40 bg-cyan-500/10 p-3 text-sm text-cyan-700">{note}</p>}

      <Card
        title="Emergency level"
        right={
          <button type="button" disabled={busy} className={`${btn} border border-slate-700 text-slate-300`}
            onClick={async () => { await call(`${base}/crisis/evaluate`, { method: "POST" }, "Detector ran. Levels only move when a reading persists."); load(); }}>
            Run check now
          </button>
        }
      >
        <div className="flex items-center gap-3 mb-2">
          <span className={`rounded-full border px-3 py-1 text-sm font-bold ${LEVEL_STYLE[level]}`}>{level}</span>
          <span className="text-xs text-slate-400">
            {state.auto ? "Set automatically by the attack detector" : "Set by a person"}
            {" · "}automatic controls: <b>{state.auto_mode === "observe" ? "observe only (not enforcing)" : "enforcing"}</b>
          </span>
        </div>
        <p className="text-sm text-slate-300 mb-1">{LEVEL_TEXT[level]}</p>
        {state.reason && <p className="text-xs text-slate-500 mb-3">Why: {state.reason}</p>}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 mb-4">
          {Object.keys(SIGNAL_LABEL).map((k) => (
            <div key={k} className={`rounded border px-3 py-2 text-xs ${fired.has(k) ? "border-rose-500/50 bg-rose-500/10" : "border-slate-800"}`}>
              <span className="text-slate-300">{SIGNAL_LABEL[k]}</span>
              <span className={`ml-2 font-semibold ${fired.has(k) ? "text-rose-700" : "text-slate-500"}`}>
                {fired.has(k) ? "firing" : "normal"}
              </span>
            </div>
          ))}
        </div>
        {ev.values && (
          <p className="text-2xs text-slate-500 mb-4">
            Last 15 min: {vals.scored_in_window ?? 0} scored, {vals.flagged_in_window ?? 0} flagged
            ({Math.round((vals.flag_rate || 0) * 1000) / 10}% vs baseline {Math.round((vals.baseline_flag_rate || 0) * 1000) / 10}%),
            {" "}{vals.takeover_accounts ?? 0} accounts hit from new devices (baseline {vals.baseline_takeover_accounts ?? 0}).
            {data?.last_evaluated_at ? ` Checked ${new Date(data.last_evaluated_at).toLocaleTimeString()}.` : ""}
          </p>
        )}

        {canManage && (
          <div className="border-t border-slate-800 pt-3">
            <input className={`${input} w-full mb-2`} placeholder="Reason (required, at least 10 characters)"
              value={levelReason} onChange={(e) => setLevelReason(e.target.value)} />
            <div className="flex flex-wrap gap-2">
              {level === "NORMAL" && (
                <button type="button" disabled={busy} className={`${btn} bg-amber-500 text-ink`} onClick={() => changeLevel("HEIGHTENED", true)}>Raise to HEIGHTENED</button>
              )}
              {level !== "LOCKDOWN" && (
                <button type="button" disabled={busy} className={`${btn} bg-rose-600 text-white`} onClick={() => changeLevel("LOCKDOWN", true)}>Lockdown now</button>
              )}
              {level !== "NORMAL" && (
                <button type="button" disabled={busy} className={`${btn} border border-slate-600 text-slate-200`}
                  onClick={() => changeLevel(level === "LOCKDOWN" ? "HEIGHTENED" : "NORMAL", false)}>
                  Request step down (needs second person)
                </button>
              )}
              {state.auto_mode === "observe" ? (
                <button type="button" disabled={busy} className={`${btn} border border-emerald-600 text-emerald-700`}
                  onClick={async () => { await call(`${base}/crisis/auto-mode`, { method: "POST", body: JSON.stringify({ mode: "enforce", reason: levelReason.trim() || "Turning automatic enforcement on" }) }, "Automatic controls are enforcing."); load(); }}>
                  Turn automatic enforcement on
                </button>
              ) : (
                <button type="button" disabled={busy} className={`${btn} border border-slate-600 text-slate-300`}
                  onClick={async () => { if (levelReason.trim().length < 10) { setErr("Give a reason of at least 10 characters."); return; } await call(`${base}/crisis/auto-mode`, { method: "POST", body: JSON.stringify({ mode: "observe", reason: levelReason.trim() }) }); load(); }}>
                  Request observe-only mode (needs second person)
                </button>
              )}
            </div>
          </div>
        )}
      </Card>

      <Card title={`Locked accounts (${data?.locked_accounts?.length || 0})`}>
        <div className="flex flex-wrap gap-2 mb-3">
          <input className={input} placeholder="Account ID" value={lockAccount} onChange={(e) => setLockAccount(e.target.value)} />
          <input className={`${input} flex-1`} placeholder="Why lock it?" value={lockReason} onChange={(e) => setLockReason(e.target.value)} />
          <button type="button" disabled={busy || !lockAccount.trim() || lockReason.trim().length < 5} className={`${btn} bg-rose-600 text-white`}
            onClick={async () => { const d = await call(`${base}/accounts/lock`, { method: "POST", body: JSON.stringify({ account_id: lockAccount.trim(), reason: lockReason.trim() }) }, "Account locked. Every payment from it is now blocked."); if (d) { setLockAccount(""); setLockReason(""); load(); } }}>
            Lock account
          </button>
        </div>
        {(data?.locked_accounts || []).length === 0 && <p className="text-xs text-slate-500">No accounts locked.</p>}
        <ul className="space-y-2">
          {(data?.locked_accounts || []).map((l) => (
            <li key={l.id} className="rounded border border-slate-800 px-3 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-slate-200">{l.account_id}</span>
                <span className={`rounded px-2 py-0.5 ${l.mode === "observe" ? "bg-slate-700 text-slate-300" : "bg-rose-500/15 text-rose-700"}`}>
                  {l.mode === "observe" ? "would lock (observe)" : "locked"}
                </span>
                <span className="text-slate-500">{l.source} · {new Date(l.locked_at).toLocaleString()}</span>
              </div>
              <p className="text-slate-400 mt-1">{l.reason}</p>
              {canManage && (
                <div className="flex gap-2 mt-2">
                  <input className={`${input} text-xs`} placeholder="How was the customer verified?"
                    value={releaseMethod[l.account_id] || ""}
                    onChange={(e) => setReleaseMethod((m) => ({ ...m, [l.account_id]: e.target.value }))} />
                  <button type="button" disabled={busy || (releaseMethod[l.account_id] || "").trim().length < 3}
                    className={`${btn} border border-emerald-600 text-emerald-700 text-xs`}
                    onClick={async () => { const d = await call(`${base}/accounts/release`, { method: "POST", body: JSON.stringify({ account_id: l.account_id, verification_method: releaseMethod[l.account_id].trim() }) }, "Released. New devices and new payees still need an OTP during the cooldown."); if (d) load(); }}>
                    Release after verification
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </Card>

      <Card title={`Waiting for a second person (${data?.pending_requests?.length || 0})`}>
        {!sessionHasMfa && (
          <p className="mb-3 text-xs text-amber-700">
            Approving needs a session signed in with two-factor. {mfaEnabled ? "Sign out and back in with your code." : "Turn on two-factor below, then sign in again."}
          </p>
        )}
        {(data?.pending_requests || []).length === 0 && <p className="text-xs text-slate-500">Nothing waiting.</p>}
        <ul className="space-y-2">
          {(data?.pending_requests || []).map((r) => (
            <li key={r.id} className="rounded border border-slate-800 px-3 py-2 text-xs">
              <div className="text-slate-200 font-semibold">{r.kind.replaceAll("_", " ").toLowerCase()}</div>
              <pre className="text-slate-400 whitespace-pre-wrap break-all my-1">{JSON.stringify(r.payload)}</pre>
              <p className="text-slate-400">Reason: {r.reason}</p>
              <p className="text-slate-500">Requested by {r.requested_by} · expires {new Date(r.expires_at).toLocaleString()}</p>
              {canManage && (
                <div className="flex gap-2 mt-2">
                  <button type="button" disabled={busy} className={`${btn} bg-emerald-600 text-white text-xs`}
                    onClick={async () => { const d = await call(`${API_BASE}/api/v1/admin/security/change-requests/${r.id}/approve`, { method: "POST" }, "Approved and applied."); if (d) load(); }}>
                    Approve
                  </button>
                  <button type="button" disabled={busy} className={`${btn} border border-slate-600 text-slate-300 text-xs`}
                    onClick={async () => { const d = await call(`${API_BASE}/api/v1/admin/security/change-requests/${r.id}/reject`, { method: "POST" }, "Rejected."); if (d) load(); }}>
                    Reject
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </Card>

      {canManage && (
        <Card title="API key network allowlist">
          <p className="text-xs text-slate-400 mb-2">
            Networks (one per line, IP or CIDR) allowed to use this bank's API key. Empty means any network.
            Narrowing takes effect now; widening or clearing needs a second person.
          </p>
          <textarea className={`${input} w-full font-mono text-xs h-24 mb-2`} value={allowText} onChange={(e) => setAllowText(e.target.value)} placeholder="203.0.113.0/24" />
          <div className="flex gap-2">
            <input className={`${input} flex-1`} placeholder="Reason (at least 10 characters)" value={allowReason} onChange={(e) => setAllowReason(e.target.value)} />
            <button type="button" disabled={busy || allowReason.trim().length < 10} className={`${btn} bg-cyan-500 text-ink`}
              onClick={async () => {
                const allowlist = allowText.split(/\s+/).map((x) => x.trim()).filter(Boolean);
                const d = await call(`${base}/api-ip-allowlist`, { method: "PUT", body: JSON.stringify({ allowlist, reason: allowReason.trim() }) }, "Allowlist applied.");
                if (d) { setAllowReason(""); load(); }
              }}>
              Save
            </button>
          </div>
        </Card>
      )}

      <Card title="Your two-factor sign-in">
        {mfaEnabled ? (
          <p className="text-sm text-emerald-700">On. You'll be asked for a code each time you sign in.</p>
        ) : !mfaSetup ? (
          <div>
            <p className="text-xs text-slate-400 mb-2">Protects your account if your password is phished. Needed to approve security changes.</p>
            <button type="button" disabled={busy} className={`${btn} bg-cyan-500 text-ink`}
              onClick={async () => { const d = await call(`${API_BASE}/api/v1/auth/mfa/setup`, { method: "POST" }); if (d?.secret) setMfaSetup(d); }}>
              Set up two-factor
            </button>
          </div>
        ) : (
          <div className="space-y-2">
            <p className="text-xs text-slate-400">
              In Google Authenticator, Microsoft Authenticator or 1Password, add an account with this key, then enter the 6-digit code it shows.
            </p>
            <p className="font-mono text-sm text-slate-100 break-all select-all">{mfaSetup.secret}</p>
            <a className="text-xs text-cyan-700 underline break-all" href={mfaSetup.otpauth_uri}>Open in authenticator app</a>
            <div className="flex gap-2">
              <input className={input} inputMode="numeric" placeholder="123456" value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} />
              <button type="button" disabled={busy || mfaCode.trim().length < 6} className={`${btn} bg-emerald-600 text-white`}
                onClick={async () => {
                  const d = await call(`${API_BASE}/api/v1/auth/mfa/enable`, { method: "POST", body: JSON.stringify({ code: mfaCode.trim() }) }, "Two-factor is on.");
                  if (d?.access_token) { setMfaSetup(null); setMfaCode(""); onNewToken?.(d.access_token); }
                }}>
                Turn on
              </button>
            </div>
          </div>
        )}
        <button type="button" disabled={busy} className="mt-3 text-xs text-slate-500 underline"
          onClick={() => call(`${API_BASE}/api/v1/auth/sign-out-everywhere`, { method: "POST" }, "All your sessions have been ended. Sign in again on this device.")}>
          Sign out of every device
        </button>
      </Card>
    </div>
  );
}
