import { useState, useEffect } from "react";
import { API_BASE } from "../config";
import PlatformSidebar from "../components/PlatformSidebar";

function PlatformUsersPanel({ adminFetch, activeTenantId, activeBankName }) {
  const [users, setUsers] = useState([]);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(true);
  const [email, setEmail] = useState("");
  const [tempPw, setTempPw] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [role, setRole] = useState("viewer");
  // Default to the bank already selected in the header. Whoever is on this screen has
  // navigated INTO a bank — "Active bank: First National Bank Ghana" is on every page — so
  // asking them which bank the new user belongs to is asking a question they have answered.
  // Still a list rather than a fixed value, because an owner may legitimately give one person
  // more than one bank.
  const [roleCatalogue, setRoleCatalogue] = useState([]);
  // Whether a fraud incident raised right now would actually reach a person at each bank.
  const [readiness, setReadiness] = useState([]);

  // Fetched once. A failure leaves the picker on the three legacy roles rather than empty —
  // being unable to reach the catalogue should not make it impossible to add a user at all.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const r = await adminFetch(`${API_BASE}/api/v1/auth/roles`);
        if (!r.ok) {
          // Say so. Falling back silently is what made a 401 look like "the roles feature was
          // never built" for a whole session.
          console.warn(`role catalogue unavailable (${r.status}) — showing legacy roles only`);
          return;
        }
        const d = await r.json();
        if (!cancelled) setRoleCatalogue(d.roles || []);
      } catch (e) {
        console.warn("role catalogue fetch failed — showing legacy roles only", e);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [adminFetch]);

  async function load() {
    setLoading(true);
    setErr(null);
    try {
      const r = await adminFetch(`${API_BASE}/api/v1/platform/users`);
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Failed to load users");
      setUsers(Array.isArray(d) ? d : []);
    } catch (e) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
    // Fetched with the list and refreshed by every change to it, so adding a fraud manager
    // updates the banner in the same breath. Failing quietly is right here: readiness is
    // advice about staffing, and being unable to compute it must not make the screen that
    // fixes the staffing unusable.
    try {
      const rr = await adminFetch(`${API_BASE}/api/v1/platform/users/routing-readiness`);
      if (rr.ok) {
        const rd = await rr.json();
        setReadiness(Array.isArray(rd) ? rd : []);
      }
    } catch {
      /* advisory only */
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function createUser(e) {
    e.preventDefault();
    setErr(null);
    const r = await adminFetch(`${API_BASE}/api/v1/platform/users`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: email.trim(),
        temporary_password: tempPw,
        role,
        display_name: displayName.trim() || null,
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      setErr(typeof d.detail === "string" ? d.detail : "Create failed");
      return;
    }
    setEmail("");
    setTempPw("");
    setDisplayName("");
    setTenantIds("");
    load();
  }

  return (
    <div className="max-w-3xl space-y-6">
      <p className="text-slate-400 text-2xs tracking-wider uppercase">Platform users</p>
      {err && <p className="text-rose-600 text-sm">{err}</p>}

      {/* Who gets told when a customer reports fraud.
          This sits at the top of the Users screen because this screen is where the answer is
          changed. The failure it describes is otherwise silent: the assistant raises the case
          on the fraud queue whether or not anyone is staffed to receive it, so a bank with no
          fraud manager looks exactly like a bank with one until a real theft is reported and
          nobody is told. */}
      {readiness.length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
          <p className="text-2xs uppercase tracking-wider text-slate-500">
            Fraud incident routing
          </p>
          {readiness.map((r) => (
            <div key={r.tenant_id} className="space-y-1">
              <div className="flex items-center gap-2">
                <span
                  className={`inline-block h-2 w-2 rounded-full ${
                    r.ready && r.problems.length === 0
                      ? "bg-emerald-500"
                      : r.recipients.length
                        ? "bg-amber-500"
                        : "bg-rose-500"
                  }`}
                />
                <span className="text-sm text-slate-200">{r.bank_name}</span>
                <span className="text-2xs text-slate-500">
                  {r.recipients.length
                    ? `→ ${r.recipients.map((p) => `${p.email} (${p.role})`).join(", ")}`
                    : "→ nobody"}
                </span>
              </div>
              {r.problems.map((p, i) => (
                <p key={i} className="text-2xs text-amber-600 pl-4">
                  {p}
                </p>
              ))}
            </div>
          ))}
          <p className="text-2xs text-slate-500 pt-1">
            Incidents go to the fraud manager, then the fraud analyst, then the bank
            administrator. Add a fraud manager below to change who answers.
          </p>
        </div>
      )}
      <form onSubmit={createUser} className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
        <p className="text-xs text-slate-400">New user gets a temporary password; they must change it on first login.</p>
        <input
          type="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="Email"
          className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
        />
        {/* The name customers see when this person answers a chat. Not derivable from the
            email — "franciskontoh4@gmail.com" has nothing to split on, and a login run
            together is not a name — so it has to be typed. Left blank, customers are shown
            "Customer care", which is honest rather than a bad guess. */}
        <input
          type="text"
          value={displayName}
          onChange={(e) => setDisplayName(e.target.value)}
          placeholder="Display name shown to customers (e.g. Ama Mensah)"
          className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
        />
        <input
          type="text"
          required
          value={tempPw}
          onChange={(e) => setTempPw(e.target.value)}
          placeholder="Temporary password (min 10 chars)"
          className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
        />
        {/* Roles come from GET /platform/roles — the same table the API enforces against.
            Hardcoding them here is how a role becomes assignable in the console and unknown
            to the server, or added on the server and unreachable in the UI. */}
        <select
          value={role}
          onChange={(e) => setRole(e.target.value)}
          className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
        >
          {(roleCatalogue.length
            ? roleCatalogue
            : [
                { id: "viewer", label: "Viewer" },
                { id: "editor", label: "Editor" },
                { id: "owner", label: "Owner" },
              ]
          ).map((r) => (
            <option key={r.id} value={r.id}>
              {r.label} ({r.id})
            </option>
          ))}
        </select>
        {/* What the chosen role actually grants, spelled out at the moment of choosing.
            "fraud_manager" means nothing to whoever is adding the person; the list of screens
            it opens does, and getting this wrong is how someone ends up seeing every customer
            conversation in the bank. */}
        {(() => {
          const meta = roleCatalogue.find((r) => r.id === role);
          if (!meta) return null;
          return (
            <div className="rounded border border-slate-800 bg-slate-950/50 p-3 text-2xs">
              <p className="text-slate-400 mb-1">{meta.description}</p>
              <p className="text-slate-500">
                Grants: <span className="text-cyan-700">{meta.capabilities.join(", ")}</span>
              </p>
            </div>
          );
        })()}
        <button
          type="submit"
          className="px-4 py-2 rounded bg-cyan-500/90 text-ink text-xs font-semibold uppercase tracking-wider"
        >
          Create user
        </button>
      </form>
      {loading ? (
        <p className="text-slate-500 text-sm">Loading…</p>
      ) : (
        <ul className="space-y-2 text-sm">
          {users.map((u) => (
            <li key={u.id} className="rounded border border-slate-800 bg-slate-900/40 px-3 py-2">
              <span className="text-slate-200">
                {u.display_name ? `${u.display_name} · ` : ""}
                {u.email}
              </span>{" "}
              <span className="text-slate-500">
                ({u.role_label || u.role}) {u.must_change_password ? "· must reset pwd" : ""}
              </span>
              {/* Say it plainly: an agent with no name here is anonymous to every customer
                  they help, and nothing else on this screen would reveal that. */}
              {!u.display_name && (
                <div className="text-2xs text-amber-600 mt-0.5">
                  No display name — customers see &ldquo;Customer care&rdquo;
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// Which capability each screen needs. Mirrors NAV_ITEMS in PlatformSidebar so the menu and the
// screen agree; both are presentation, and the API enforces the same names independently.


export default PlatformUsersPanel;
