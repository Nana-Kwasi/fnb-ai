/**
 * The application shell: authentication, which bank is active, and which screen is showing.
 *
 * Every screen used to live in this file, which reached 8,925 lines — long enough that
 * finding the fraud policy form meant scrolling past the model registry, and any two
 * changes touched the same file. Each screen is now its own module under ./screens, and
 * what remains here is only the part that is genuinely about the whole application:
 * signing in, choosing a bank, and routing between screens by capability.
 */
import { useState, useEffect } from "react";
import PlatformSidebar from "./components/PlatformSidebar";
import AgentInbox from "./components/AgentInbox";
import ProductAdvisers from "./components/ProductAdvisers";
import Connectors from "./components/Connectors";
import BankCatalogue from "./components/BankCatalogue";
import OnboardBankForm from "./components/OnboardBankForm";
import TriggerFraudTrain from "./components/TriggerFraudTrain";
import Header from "./components/Header";

// One screen, one file. The import list is the site map.
import OnboardTab from "./screens/OnboardTab";
import CareMetricsPanel from "./screens/CareMetricsPanel";
import OpsCutoverPanel from "./screens/OpsCutoverPanel";
import TenantObservabilityPanel from "./screens/TenantObservabilityPanel";
import TenantHomePanel from "./screens/TenantHomePanel";
import FraudPolicyPanel from "./screens/FraudPolicyPanel";
import TenantReportsPanel from "./screens/TenantReportsPanel";
import ManualModelTrainingPanel from "./screens/ManualModelTrainingPanel";
import FraudTab from "./screens/FraudTab";
import ModelRegistryPanel from "./screens/ModelRegistryPanel";
import KnowledgeBasePanel from "./screens/KnowledgeBasePanel";
import PlatformUsersPanel from "./screens/PlatformUsersPanel";
import SecurityCrisisPanel from "./screens/SecurityCrisisPanel";
import { API_BASE } from "./config";

const VIEW_CAPABILITIES = {
  onboard: "admin.banks",
  care: "care.view",
  escalations: "care.work",
  "fraud-desk": "fraud.view",
  knowledge: "knowledge.view",
  advisers: "care.view",
  "ops-cutover": "admin.ops",
  observability: "models.view",
  policy: "fraud.manage",
  reports: "reports.view",
  "fraud-train": "models.manage",
  "fraud-ops": "fraud.manage",
  "model-registry": "models.view",
  team: "admin.users",
  security: "fraud.view",
};

export default function App() {
  const [activeView, setActiveView] = useState("home");
  const [accessToken, setAccessToken] = useState(() => localStorage.getItem("bankai_access_token") || "");
  const [legacyAdminToken, setLegacyAdminToken] = useState(() => localStorage.getItem("bankai_admin_token") || "");
  const [userMe, setUserMe] = useState(null);
  const [activeTenantId, setActiveTenantId] = useState(() => localStorage.getItem("bankai_active_tenant") || null);
  const [bankPicked, setBankPicked] = useState(false);
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginErr, setLoginErr] = useState(null);
  // Two-factor: shown once the server says this account needs a code.
  const [loginOtp, setLoginOtp] = useState("");
  const [otpNeeded, setOtpNeeded] = useState(false);
  const [showLegacy, setShowLegacy] = useState(false);
  const [pwdCurrent, setPwdCurrent] = useState("");
  const [pwdNew, setPwdNew] = useState("");
  const [pwdConfirm, setPwdConfirm] = useState("");
  const [pwdErr, setPwdErr] = useState(null);
  const [loginLoading, setLoginLoading] = useState(false);
  const [meLoading, setMeLoading] = useState(false);
  const [activeBankLogoSrc, setActiveBankLogoSrc] = useState(null);
  const [showBankOnboard, setShowBankOnboard] = useState(false);

  useEffect(() => {
    localStorage.setItem("bankai_access_token", accessToken || "");
  }, [accessToken]);
  useEffect(() => {
    localStorage.setItem("bankai_admin_token", legacyAdminToken || "");
  }, [legacyAdminToken]);
  useEffect(() => {
    if (activeTenantId) localStorage.setItem("bankai_active_tenant", activeTenantId);
    else localStorage.removeItem("bankai_active_tenant");
  }, [activeTenantId]);
  useEffect(() => {
    if (!accessToken) setBankPicked(false);
  }, [accessToken]);

  useEffect(() => {
    setShowBankOnboard(false);
  }, [accessToken, userMe?.email]);

  async function adminFetch(input, init = {}) {
    const headers = new Headers(init?.headers || {});
    const url = typeof input === "string" ? input : String(input?.url || "");
    // Whole prefixes, not individual paths. This was "/api/v1/auth/me" and the moment
    // /api/v1/auth/roles was added it silently went out with no Authorization header, got a
    // 401, and surfaced as an empty role list rather than an error — the picker quietly fell
    // back to the three legacy roles and looked like the RBAC had not shipped.
    //
    // An allowlist that has to be edited every time an endpoint is added will be forgotten
    // again, and the failure is invisible because unauthenticated requests return data-shaped
    // 401s that callers treat as "nothing here".
    const needsCreds =
      url.includes("/api/v1/admin/") ||
      url.includes("/api/v1/platform/") ||
      url.includes("/api/v1/auth/") ||
      url.includes("/api/v1/fraud/");
    if (needsCreds) {
      if (accessToken.trim()) headers.set("Authorization", `Bearer ${accessToken.trim()}`);
      else if (legacyAdminToken.trim()) headers.set("X-Admin-Token", legacyAdminToken.trim());
    }
    if (url.includes("/api/v1/fraud/") && activeTenantId) {
      headers.set("X-Tenant-ID", activeTenantId);
    }
    return fetch(input, { ...init, headers });
  }

  const [tenantModelReg, setTenantModelReg] = useState({
    loading: false,
    fraudRegistered: false,
    careRegistered: false,
  });

  useEffect(() => {
    if (!activeTenantId) {
      setTenantModelReg({ loading: false, fraudRegistered: false, careRegistered: false });
      return;
    }
    let cancelled = false;
    (async () => {
      setTenantModelReg((s) => ({ ...s, loading: true }));
      try {
        const res = await adminFetch(
          `${API_BASE}/api/v1/admin/tenants/${encodeURIComponent(activeTenantId)}/model-registration-status`
        );
        const d = await res.json();
        if (cancelled) return;
        if (res.ok) {
          setTenantModelReg({
            loading: false,
            fraudRegistered: !!d.fraud_registered,
            careRegistered: !!d.care_registered,
          });
        } else {
          setTenantModelReg({ loading: false, fraudRegistered: false, careRegistered: false });
        }
      } catch {
        if (!cancelled) setTenantModelReg({ loading: false, fraudRegistered: false, careRegistered: false });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeTenantId, accessToken, legacyAdminToken, activeView]);

  async function refreshMe() {
    if (!accessToken) {
      setUserMe(null);
      setMeLoading(false);
      return;
    }
    setMeLoading(true);
    try {
      const r = await fetch(`${API_BASE}/api/v1/auth/me`, {
        headers: { Authorization: `Bearer ${accessToken}` },
      });
      const d = await r.json();
      if (!r.ok) {
        setUserMe(null);
        return;
      }
      setUserMe(d);
      if (!d.must_change_password && !d.needs_bank_selection && d.default_tenant_id) {
        setActiveTenantId(d.default_tenant_id);
      }
    } catch {
      setUserMe(null);
    } finally {
      setMeLoading(false);
    }
  }

  useEffect(() => {
    refreshMe();
  }, [accessToken]);

  const canUseApp = Boolean(accessToken || legacyAdminToken);
  const isOwnerJwt = userMe?.role === "owner" || userMe?.is_owner;

  // Does the signed-in user hold this capability?
  //
  // A legacy X-Admin-Token session has no capability list and keeps the unrestricted access it
  // always had, and a JWT session whose /me has not landed yet is also permitted — failing open
  // while loading avoids a flash of "no access" on every refresh. Neither is a security
  // decision: the API checks the same capability on every request regardless of what this says.
  const allowed = (cap) => {
    if (legacyAdminToken) return true;
    const caps = userMe?.capabilities;
    if (!Array.isArray(caps)) return true;
    return caps.includes(cap);
  };
  const bankLabel =
    userMe?.banks?.find((b) => b.id === activeTenantId)?.name ||
    (activeTenantId ? activeTenantId.slice(0, 8) + "…" : null);
  const activeBankName = userMe?.banks?.find((b) => b.id === activeTenantId)?.name || null;
  const activeBankLogoUrl = userMe?.banks?.find((b) => b.id === activeTenantId)?.logo_url
    ? `${API_BASE}${userMe?.banks?.find((b) => b.id === activeTenantId)?.logo_url}`
    : null;

  async function uploadActiveBankLogo(file, opts = {}) {
    if (!activeTenantId) return;
    if (opts?.remove) {
      const res = await adminFetch(`${API_BASE}/api/v1/admin/tenants/${encodeURIComponent(activeTenantId)}/logo`, {
        method: "DELETE",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(typeof data?.detail === "string" ? data.detail : "Failed to remove logo");
      }
      await refreshMe();
      return;
    }
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const res = await adminFetch(`${API_BASE}/api/v1/admin/tenants/${encodeURIComponent(activeTenantId)}/logo`, {
      method: "POST",
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(typeof data?.detail === "string" ? data.detail : "Failed to upload logo");
    }
    await refreshMe();
  }

  useEffect(() => {
    let revokedUrl = null;
    async function loadLogo() {
      if (!activeBankLogoUrl) {
        setActiveBankLogoSrc(null);
        return;
      }
      try {
        const res = await adminFetch(activeBankLogoUrl);
        if (!res.ok) {
          setActiveBankLogoSrc(null);
          return;
        }
        const blob = await res.blob();
        const objUrl = URL.createObjectURL(blob);
        revokedUrl = objUrl;
        setActiveBankLogoSrc(objUrl);
      } catch {
        setActiveBankLogoSrc(null);
      }
    }
    loadLogo();
    return () => {
      if (revokedUrl) URL.revokeObjectURL(revokedUrl);
    };
  }, [activeBankLogoUrl, accessToken, legacyAdminToken]);

  async function handleLogin(e) {
    e.preventDefault();
    setLoginErr(null);
    setLoginLoading(true);
    try {
      const r = await fetch(`${API_BASE}/api/v1/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: loginEmail.trim(),
          password: loginPassword,
          otp: otpNeeded ? loginOtp.trim() : undefined,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        const code = d?.detail?.code;
        if (code === "MFA_REQUIRED" || code === "MFA_INVALID") setOtpNeeded(true);
        setLoginErr(
          typeof d.detail === "string" ? d.detail : d?.detail?.message || "Login failed"
        );
        return;
      }
      setAccessToken(d.access_token);
      setLoginPassword("");
      setLoginOtp("");
      setOtpNeeded(false);
    } finally {
      setLoginLoading(false);
    }
  }

  function logout() {
    setAccessToken("");
    setLegacyAdminToken("");
    setUserMe(null);
    setActiveTenantId(null);
    setBankPicked(false);
    localStorage.removeItem("bankai_active_tenant");
  }

  async function submitPasswordChange(e) {
    e.preventDefault();
    setPwdErr(null);
    if (pwdNew.length < 10) {
      setPwdErr("Min 10 characters");
      return;
    }
    if (pwdNew !== pwdConfirm) {
      setPwdErr("Passwords do not match");
      return;
    }
    const r = await fetch(`${API_BASE}/api/v1/auth/change-password`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${accessToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ current_password: pwdCurrent, new_password: pwdNew }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setPwdErr(typeof d.detail === "string" ? d.detail : "Failed");
      return;
    }
    setPwdCurrent("");
    setPwdNew("");
    setPwdConfirm("");
    await refreshMe();
  }

  const showPwdModal = Boolean(accessToken && userMe?.must_change_password);
  const showBankModal = Boolean(
    accessToken &&
      userMe &&
      !userMe.must_change_password &&
      userMe.needs_bank_selection &&
      !bankPicked &&
      !activeTenantId,
  );
  const showAuthLoading = Boolean(accessToken && meLoading);

  return (
    <div className="h-screen overflow-hidden flex flex-col text-slate-100 bg-white">
      {!canUseApp && (
        <div className="flex-1 flex items-center justify-center p-8">
          <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-xl">
            <h2 className="text-lg font-semibold text-slate-100 mb-1">Sign in</h2>
            <p className="text-xs text-slate-500 mb-6">Platform admin (JWT). Use bootstrap credentials from backend .env.</p>
            <form onSubmit={handleLogin} className="space-y-3">
              <input
                type="email"
                value={loginEmail}
                onChange={(e) => setLoginEmail(e.target.value)}
                placeholder="Email"
                required
                className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
              />
              <input
                type="password"
                value={loginPassword}
                onChange={(e) => setLoginPassword(e.target.value)}
                placeholder="Password"
                required
                className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
              />
              {otpNeeded && (
                <input
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={loginOtp}
                  onChange={(e) => setLoginOtp(e.target.value)}
                  placeholder="6-digit code from your authenticator app"
                  maxLength={8}
                  required
                  autoFocus
                  className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm tracking-widest"
                />
              )}
              {loginErr && <p className="text-rose-600 text-xs">{loginErr}</p>}
              <button
                type="submit"
                disabled={loginLoading}
                className="w-full py-2.5 rounded bg-cyan-500 text-ink text-sm font-semibold disabled:opacity-70 disabled:cursor-not-allowed flex items-center justify-center gap-2"
              >
                {loginLoading ? (
                  <>
                    <span className="inline-block h-4 w-4 rounded-full border-2 border-slate-800 border-t-transparent animate-spin" />
                    Signing in...
                  </>
                ) : (
                  "Continue"
                )}
              </button>
            </form>
            <button
              type="button"
              className="mt-4 text-xs text-slate-500 underline"
              onClick={() => setShowLegacy((v) => !v)}
            >
              Legacy X-Admin-Token (break-glass)
            </button>
            {showLegacy && (
              <div className="mt-3 space-y-2">
                <input
                  type="password"
                  value={legacyAdminToken}
                  onChange={(e) => setLegacyAdminToken(e.target.value)}
                  placeholder="X-Admin-Token"
                  className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-xs"
                />
                <p className="text-xs text-slate-500">No bank picker / password flows for legacy tokens.</p>
              </div>
            )}
          </div>
        </div>
      )}

      {showAuthLoading && (
        <div className="flex-1 flex items-center justify-center p-8">
          <div className="rounded-xl border border-slate-800 bg-slate-900/80 px-5 py-4 text-sm text-slate-300 flex items-center gap-3">
            <span className="inline-block h-4 w-4 rounded-full border-2 border-cyan-300 border-t-transparent animate-spin" />
            Loading your account...
          </div>
        </div>
      )}

      {showBankModal && (
        <div className="flex-1 flex items-center justify-center p-4">
          <div className="w-full max-w-lg rounded-xl border border-slate-700 bg-slate-900 p-6 shadow-2xl max-h-[80vh] overflow-y-auto">
            <div className="flex items-start justify-between gap-3 mb-1">
              <h3 className="text-slate-100 font-semibold">Choose bank</h3>
              {userMe?.is_owner && (
                <button
                  type="button"
                  title="Onboard a new bank"
                  aria-label="Onboard a new bank"
                  onClick={() => setShowBankOnboard((v) => !v)}
                  className="shrink-0 h-9 w-9 rounded-lg border border-cyan-500/50 bg-cyan-500/10 text-cyan-700 text-lg leading-none hover:bg-cyan-500/20"
                >
                  +
                </button>
              )}
            </div>
            <p className="text-xs text-slate-500 mb-4">
              {userMe?.is_owner ? "All banks on the platform." : "Banks assigned to your account."}
            </p>
            <ul className="space-y-2">
              {(userMe?.banks || []).map((b) => (
                <li key={b.id}>
                  <button
                    type="button"
                    onClick={() => {
                      setActiveTenantId(b.id);
                      setBankPicked(true);
                    }}
                    className="w-full text-left rounded-lg border border-slate-700 bg-slate-950/80 px-4 py-3 text-sm hover:border-cyan-500/50"
                  >
                    <span className="text-slate-100 font-medium">{b.name}</span>
                    <span className="text-slate-500 text-xs ml-2">{b.country_code}</span>
                    <div className="text-xs text-slate-500 font-mono mt-1">{b.id}</div>
                  </button>
                </li>
              ))}
            </ul>
            {!userMe?.banks?.length && (
              <p className="text-amber-600 text-sm mt-3">
                No banks yet. Owners can onboard one with the <span className="font-semibold">+</span> button above.
              </p>
            )}
            {showBankOnboard && userMe?.is_owner && (
              <div className="mt-5 rounded-lg border border-slate-800 bg-slate-950/60 p-4">
                <p className="text-2xs text-slate-500 uppercase tracking-wider mb-3">Onboard bank</p>
                <OnboardBankForm
                  adminFetch={adminFetch}
                  onCreated={async (data) => {
                    await refreshMe();
                    if (data?.bank_id) {
                      setActiveTenantId(data.bank_id);
                      setBankPicked(true);
                      setShowBankOnboard(false);
                    }
                  }}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {canUseApp && !showAuthLoading && !showBankModal && (
        <>
          <Header
            email={userMe?.email || (legacyAdminToken ? "legacy token" : "")}
            bankLabel={bankLabel}
            onLogout={logout}
          />

          {showPwdModal && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
              <div className="w-full max-w-md rounded-xl border border-slate-700 bg-slate-900 p-6 shadow-2xl">
                <h3 className="text-slate-100 font-semibold mb-1">Set a new password</h3>
                <p className="text-xs text-slate-500 mb-4">Your account used a temporary password.</p>
                <form onSubmit={submitPasswordChange} className="space-y-3">
                  <input
                    type="password"
                    value={pwdCurrent}
                    onChange={(e) => setPwdCurrent(e.target.value)}
                    placeholder="Current password"
                    required
                    className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
                  />
                  <input
                    type="password"
                    value={pwdNew}
                    onChange={(e) => setPwdNew(e.target.value)}
                    placeholder="New password (10+ chars)"
                    required
                    className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
                  />
                  <input
                    type="password"
                    value={pwdConfirm}
                    onChange={(e) => setPwdConfirm(e.target.value)}
                    placeholder="Confirm new password"
                    required
                    className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
                  />
                  {pwdErr && <p className="text-rose-600 text-xs">{pwdErr}</p>}
                  <button type="submit" className="w-full py-2 rounded bg-cyan-500 text-ink text-sm font-semibold">
                    Update password
                  </button>
                </form>
              </div>
            </div>
          )}

          {/* Capability gate for the view area.

              The sidebar already hides what a role cannot use, but hiding a menu item is not
              access control: activeView survives a role change mid-session, and it is settable
              from outside the menu. This makes the screen itself refuse, so the two layers
              agree. The API enforces the same capabilities a third time, independently — that
              is the one that actually protects the data. */}
          <div className="flex flex-1 min-h-0 bg-slate-950/60">
            <PlatformSidebar
              activeView={activeView}
              onChange={setActiveView}
              isOwner={Boolean(legacyAdminToken) || isOwnerJwt}
              capabilities={legacyAdminToken ? null : userMe?.capabilities}
              bankLogoUrl={activeBankLogoSrc}
              canManageBranding={Boolean(legacyAdminToken) || userMe?.role === "owner" || userMe?.role === "editor"}
              hasActiveBank={Boolean(activeTenantId)}
              onUploadLogo={uploadActiveBankLogo}
            />
            <main className="flex-1 min-w-0 overflow-auto py-8 px-8">
              {VIEW_CAPABILITIES[activeView] && !allowed(VIEW_CAPABILITIES[activeView]) && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 max-w-xl">
                  <p className="text-sm font-semibold text-slate-100 mb-2">Not part of your role</p>
                  <p className="text-sm text-slate-400">
                    {userMe?.role_label || userMe?.role || "Your role"} does not include{" "}
                    <code className="text-cyan-700">{VIEW_CAPABILITIES[activeView]}</code>. Ask a
                    bank administrator if you need it — this is set per person, not per screen.
                  </p>
                </div>
              )}
              {legacyAdminToken && !accessToken && (
                <div className="mb-4 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs text-amber-700/90">
                  Using legacy <code className="text-amber-700">X-Admin-Token</code>. Prefer JWT login for audit trails and bank scoping.
                </div>
              )}
              {accessToken && userMe?.is_owner && !activeTenantId && !showBankModal && (
                <div className="mb-4 rounded-lg border border-cyan-500/40 bg-cyan-500/5 p-3 text-xs text-cyan-700/90">
                  Select a bank from the login chooser to continue.
                </div>
              )}
              {activeView === "home" && (
                <TenantHomePanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId || undefined}
                  platformTenantName={activeBankName || undefined}
                  fraudModelRegistered={tenantModelReg.fraudRegistered}
                  tenantRegLoading={tenantModelReg.loading}
                  onOpenModelRegistry={() => setActiveView("model-registry")}
                />
              )}
              {activeView === "onboard" && allowed("admin.banks") && <OnboardTab adminFetch={adminFetch} />}
              {activeView === "care" && allowed("care.view") && (
                <CareMetricsPanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  careModelRegistered={tenantModelReg.careRegistered}
                  tenantRegLoading={tenantModelReg.loading}
                />
              )}
              {activeView === "escalations" && allowed("care.work") && (
                <AgentInbox
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  activeBankName={activeBankName}
                  currentUser={userMe?.email}
                  queue="care"
                />
              )}
              {activeView === "fraud-desk" && allowed("fraud.view") && (
                <AgentInbox
                  // Same screen, different desk. `key` forces a fresh mount so switching between
                  // them does not leave the other desk's selected case on screen.
                  key="fraud-desk"
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  activeBankName={activeBankName}
                  currentUser={userMe?.email}
                  queue="fraud"
                />
              )}
              {activeView === "advisers" && allowed("care.view") && (
                <ProductAdvisers
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  activeBankName={activeBankName}
                  canManage={allowed("care.manage")}
                />
              )}
              {activeView === "connectors" && allowed("care.manage") && (
                <Connectors
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  activeBankName={activeBankName}
                  canManage={allowed("care.manage")}
                />
              )}
              {activeView === "catalogue" && allowed("knowledge.view") && (
                <BankCatalogue
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  activeBankName={activeBankName}
                  canManage={allowed("knowledge.manage")}
                />
              )}
              {activeView === "knowledge" && allowed("knowledge.view") && (
                <KnowledgeBasePanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  activeBankName={activeBankName}
                />
              )}
              {activeView === "ops-cutover" && allowed("admin.ops") && <OpsCutoverPanel adminFetch={adminFetch} />}
              {activeView === "observability" && allowed("models.view") && (
                <TenantObservabilityPanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId}
                  fraudModelRegistered={tenantModelReg.fraudRegistered}
                  careModelRegistered={tenantModelReg.careRegistered}
                  tenantRegLoading={tenantModelReg.loading}
                  onOpenModelRegistry={() => setActiveView("model-registry")}
                />
              )}
              {activeView === "policy" && allowed("fraud.manage") && (
                <FraudPolicyPanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId || undefined}
                  platformTenantName={activeBankName || undefined}
                  fraudModelRegistered={tenantModelReg.fraudRegistered}
                  tenantRegLoading={tenantModelReg.loading}
                  onOpenModelRegistry={() => setActiveView("model-registry")}
                />
              )}
              {activeView === "reports" && allowed("reports.view") && (
                <TenantReportsPanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId || undefined}
                  platformTenantName={activeBankName || undefined}
                  canManagePresets={Boolean(legacyAdminToken) || userMe?.role === "owner" || userMe?.role === "editor"}
                />
              )}
              {activeView === "fraud-train" && allowed("models.manage") && (
                <div>
                  <p className="text-slate-400 text-2xs tracking-wider mb-4 uppercase">
                    Fraud model training
                  </p>
                  {activeTenantId && tenantModelReg.loading ? (
                    <p className="text-sm text-slate-400 mb-4">Checking model registration…</p>
                  ) : null}
                  <div className="rounded-xl border border-cyan-500/40 bg-slate-900/40 p-5 mb-4 ring-1 ring-cyan-500/10">
                    <ManualModelTrainingPanel
                      adminFetch={adminFetch}
                      platformTenantId={activeTenantId || undefined}
                      fraudModelRegistered={tenantModelReg.fraudRegistered}
                      careModelRegistered={tenantModelReg.careRegistered}
                      tenantRegLoading={tenantModelReg.loading}
                      onOpenModelRegistry={() => setActiveView("model-registry")}
                    />
                  </div>
                  {(!activeTenantId || tenantModelReg.fraudRegistered) && (
                    <div className="rounded-xl border border-amber-500/40 bg-slate-900/40 p-5 ring-1 ring-amber-500/10">
                      <TriggerFraudTrain adminFetch={adminFetch} />
                    </div>
                  )}
                </div>
              )}
              {activeView === "fraud-ops" && allowed("fraud.manage") && (
                <div>
                  <p className="text-slate-400 text-2xs tracking-wider mb-4 uppercase">
                    Fraud ops — alerts, review queue, network &amp; analytics
                  </p>
                  <FraudTab
                    adminFetch={adminFetch}
                    platformTenantId={activeTenantId || undefined}
                    activeBankName={activeBankName}
                    fraudModelRegistered={tenantModelReg.fraudRegistered}
                    tenantRegLoading={tenantModelReg.loading}
                    onOpenModelRegistry={() => setActiveView("model-registry")}
                  />
                </div>
              )}
              {activeView === "model-registry" && allowed("models.view") && (
                <ModelRegistryPanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId || undefined}
                />
              )}
              {activeView === "security" && allowed("fraud.view") && (
                <SecurityCrisisPanel
                  adminFetch={adminFetch}
                  platformTenantId={activeTenantId || undefined}
                  platformTenantName={activeBankName || undefined}
                  canManage={allowed("fraud.manage")}
                  mfaEnabled={Boolean(userMe?.mfa_enabled)}
                  sessionHasMfa={Boolean(userMe?.session_mfa)}
                  onNewToken={(t) => t && setAccessToken(t)}
                />
              )}
              {activeView === "team" && allowed("admin.users") && (
                <PlatformUsersPanel
                  adminFetch={adminFetch}
                  activeTenantId={activeTenantId}
                  activeBankName={activeBankName}
                />
              )}
            </main>
          </div>
        </>
      )}
    </div>
  );
}
