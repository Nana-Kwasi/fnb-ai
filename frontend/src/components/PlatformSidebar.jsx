import { useEffect, useRef, useState } from "react";

// Every screen names the capability it needs. The server sends the signed-in user's
// capabilities in /me, so a fraud manager is shown the fraud desk and not the customer
// conversations, and adding a role never means editing this file.
//
// `ownerOnly` is gone deliberately: it conflated "runs the platform" with "may do this thing",
// which is why Team/users vanished entirely for anyone who was not an owner rather than being
// available to a bank administrator managing their own staff.
//
// This is presentation only. The API enforces the same capabilities independently — see
// app/auth/permissions.py and the per-queue guard in routers/escalations.py. A hidden menu
// item is a courtesy, not a control.
const NAV_ITEMS = [
  { id: "home", label: "Home" },
  { id: "observability", label: "Tenant observability", cap: "models.view" },
  { id: "onboard", label: "Onboard bank", cap: "admin.banks" },
  { id: "care", label: "Customer care health", cap: "care.view" },
  { id: "escalations", label: "Agent inbox", cap: "care.work" },
  // A separate desk, not a filter on the one above: fraud analysts can freeze accounts and reverse
  // payments, and a fraud case sitting in the general queue gets picked up by someone who cannot
  // do either.
  { id: "fraud-desk", label: "Fraud desk", cap: "fraud.view" },
  // Sits under care because that is the engine it feeds: these documents are what the
  // assistant is allowed to quote back to a customer.
  { id: "knowledge", label: "Knowledge base", cap: "knowledge.view" },
  // Sits with care because it is what the assistant does at the end of a product conversation.
  { id: "advisers", label: "Product advisers", cap: "care.view" },
  // Next to the knowledge base for the same reason it is gated on the same capability: what
  // the bank lends and where the bank is are published facts the assistant reads out, and the
  // person who corrects a document is the person who corrects a branch address.
  { id: "catalogue", label: "Products & places", cap: "knowledge.view" },
  { id: "connectors", label: "Connectors", cap: "care.manage" },
  { id: "policy", label: "Fraud policy", cap: "fraud.manage" },
  // Emergency level, locked accounts and two-person approvals. Visible to the whole fraud desk
  // (anyone on it may lock an account); acting on the bank-wide level needs fraud.manage.
  { id: "security", label: "Security & crisis", cap: "fraud.view" },

  { id: "fraud-train", label: " Models training", cap: "models.manage" },
  { id: "model-registry", label: "Model registry", cap: "models.view" },
  { id: "ops-cutover", label: "Ops / cutover", cap: "admin.ops" },
  { id: "fraud-ops", label: "Fraud ops", cap: "fraud.manage" },
  { id: "team", label: "Team / users", cap: "admin.users" },
  { id: "reports", label: "Reports", cap: "reports.view" },
];

export default function PlatformSidebar({
  activeView,
  onChange,
  isOwner,
  capabilities,
  bankLogoUrl,
  canManageBranding = false,
  hasActiveBank = false,
  onUploadLogo,
}) {
  // No capability list yet (still loading, or a legacy X-Admin-Token session that predates
  // roles) falls back to showing everything, which is what those sessions could always do.
  // Restricting on missing data would lock people out on a slow /me rather than fail safe.
  const caps = Array.isArray(capabilities) ? capabilities : null;
  const items = NAV_ITEMS.filter((x) => !x.cap || !caps || caps.includes(x.cap));
  const [logoFile, setLogoFile] = useState(null);
  const [logoUploading, setLogoUploading] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [showReplaceForm, setShowReplaceForm] = useState(false);
  const brandingRef = useRef(null);

  async function uploadLogo() {
    if (!logoFile || typeof onUploadLogo !== "function") return;
    setLogoUploading(true);
    try {
      await onUploadLogo(logoFile);
      setLogoFile(null);
      setShowReplaceForm(false);
      setMenuOpen(false);
    } finally {
      setLogoUploading(false);
    }
  }

  useEffect(() => {
    if (!menuOpen) return;
    const onDocClick = (e) => {
      const el = brandingRef.current;
      if (!el) return;
      if (!el.contains(e.target)) {
        setMenuOpen(false);
      }
    };
    const onEsc = (e) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onEsc);
    };
  }, [menuOpen]);

  return (
    <aside className="w-60 shrink-0 border-r border-slate-800 bg-slate-950/80 flex flex-col">
      <div className="px-4 py-4 border-b border-slate-800">
        <p className="text-2xs tracking-[0.18em] uppercase text-slate-500">Bank branding</p>
        <div ref={brandingRef} className="mt-2 rounded-lg border border-slate-800 bg-slate-900/60 p-2">
          {bankLogoUrl ? (
            <div className="mb-2">
              <button
                type="button"
                onClick={() => setMenuOpen((v) => !v)}
                className="w-full flex items-center justify-center py-2"
              >
                <span className="h-20 w-20 rounded-full border-2 border-slate-700 bg-slate-950/40 flex items-center justify-center overflow-hidden shadow-[0_0_0_1px_rgba(15,23,42,0.06)]">
                  <img src={bankLogoUrl} alt="Bank logo" className="h-16 w-16 object-contain" />
                </span>
              </button>
              {canManageBranding && hasActiveBank && menuOpen && (
                <div className="mt-2 grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => setShowReplaceForm((v) => !v)}
                    className="px-2 py-1.5 rounded border border-cyan-500/50 text-cyan-600 text-2xs uppercase"
                  >
                    Replace
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      if (typeof onUploadLogo === "function") {
                        await onUploadLogo(null, { remove: true });
                      }
                      setMenuOpen(false);
                    }}
                    className="px-2 py-1.5 rounded border border-red-500/50 text-red-600 text-2xs uppercase"
                  >
                    Remove
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div className="mb-2 flex items-center justify-center">
              <span className="h-20 w-20 rounded-full border-2 border-slate-800 bg-slate-950/40 flex items-center justify-center text-xs text-slate-500 text-center px-2">
                No logo
              </span>
            </div>
          )}
          {canManageBranding && hasActiveBank && (!bankLogoUrl || showReplaceForm) && (
            <div className="space-y-2">
              <input
                type="file"
                accept=".png,.jpg,.jpeg,.webp"
                onChange={(e) => setLogoFile(e.target.files?.[0] || null)}
                className="w-full text-xs text-slate-300"
              />
              <button
                type="button"
                onClick={uploadLogo}
                disabled={!logoFile || logoUploading}
                className="w-full px-2 py-1.5 rounded border border-cyan-500/50 text-cyan-600 text-2xs uppercase disabled:opacity-50"
              >
                {logoUploading ? "Uploading..." : bankLogoUrl ? "Replace logo" : "Upload logo"}
              </button>
            </div>
          )}
          {!hasActiveBank && <p className="text-xs text-slate-500">Pick a bank to manage branding.</p>}
        </div>
      </div>

      {/* min-h-0 + overflow-y-auto, together — flex-1 alone was silently clipping.
          A flex child defaults to min-height:auto, so this nav could grow past the aside and
          the items beyond the fold were simply unreachable: no scrollbar, no indication. It
          fit by luck until the type scale went up ~20% on 2026-08-23, at which point the last
          two entries (Team / users, Reports) disappeared for everyone and looked like a
          permissions bug. Nothing should depend on the item count staying below the fold. */}
      <nav className="p-2 flex-1 min-h-0 overflow-y-auto space-y-1.5">
        {items.map(({ id, label }) => {
          const active = activeView === id;
          return (
            <button
              key={id}
              type="button"
              onClick={() => onChange(id)}
              className={`group relative w-full text-left px-3 py-2.5 rounded-lg text-sm font-medium transition-colors ${
                active
                  ? "bg-cyan-400/90 text-ink"
                  : "text-slate-300 hover:bg-slate-800/80 hover:text-slate-100"
              }`}
            >
              <span
                className={`absolute left-0 top-1/2 -translate-y-1/2 h-5 w-1 rounded-r ${
                  active ? "bg-ink/70" : "bg-transparent group-hover:bg-cyan-400/60"
                }`}
              />
              <span className="pl-1">{label}</span>
            </button>
          );
        })}
      </nav>
    </aside>
  );
}
