import React, { useCallback, useEffect, useState } from "react";
import { BusyLabel, Spinner } from "./Spinner";

// Who at the bank handles which product, and what the assistant has booked with them.
//
// The screen is built around one question the bank needs answered at a glance: which products
// can the assistant *act* on, and which can it only talk about? So coverage comes first and
// the directory second — an unstaffed product is a customer the assistant qualified and then
// had to send away, and that is the thing worth fixing today.
//
// The product list is not defined here. It comes from /products, which names each product the
// way the bank's own published material names it — the same list a customer is read when they
// ask what the bank offers. That matters: this screen used to show raw assistant intent ids
// ("Mortgage", "Investments") which appeared nowhere on the customer-facing list, so nobody
// could tell whether they were the same products under different names or extra ones.
//
// Two gaps are distinguished, because they need different people to fix them:
//   staffing  — the assistant can answer about this product but nobody is assigned to it
//   training  — the bank publishes this product but the assistant cannot recognise a question
//               about it, so assigning someone changes nothing until it is trained
const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

const BLANK = {
  product_key: "",
  full_name: "",
  email: "",
  job_title: "",
  phone: "",
  office_location: "",
  priority: 100,
  is_active: true,
};

const BOOKING_TONE = {
  notified: "text-emerald-700 bg-emerald-500/10 border-emerald-500/30",
  requested: "text-amber-700 bg-amber-500/10 border-amber-500/30",
  failed: "text-rose-600 bg-rose-500/10 border-rose-500/40",
  cancelled: "text-slate-500 bg-slate-500/10 border-slate-500/30",
  completed: "text-emerald-700 bg-emerald-500/10 border-emerald-500/30",
};

function Field({ label, children }) {
  return (
    <label className="block">
      <span className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">{label}</span>
      {children}
    </label>
  );
}

const inputCls =
  "w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100";

export default function ProductAdvisers({ adminFetch, platformTenantId, activeBankName, canManage }) {
  const [products, setProducts] = useState([]);
  const [people, setPeople] = useState([]);
  const [bookings, setBookings] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const [form, setForm] = useState(BLANK);
  const [editingId, setEditingId] = useState(null);
  const [tab, setTab] = useState("directory");
  const [modalOpen, setModalOpen] = useState(false);

  const base = platformTenantId
    ? `${API_BASE}/api/v1/admin/tenants/${platformTenantId}`
    : null;

  const load = useCallback(async () => {
    if (!base) return;
    setLoading(true);
    setErr("");
    try {
      const [p, s, b] = await Promise.all([
        adminFetch(`${base}/products`),
        adminFetch(`${base}/specialists`),
        adminFetch(`${base}/bookings?limit=50`),
      ]);
      if (!p.ok || !s.ok) throw new Error(`Failed to load (${p.status}/${s.status})`);
      setProducts((await p.json()).products || []);
      setPeople(await s.json());
      setBookings(b.ok ? await b.json() : []);
    } catch (e) {
      setErr(e.message || "Could not load the directory");
    } finally {
      setLoading(false);
    }
  }, [adminFetch, base]);

  useEffect(() => {
    load();
  }, [load]);

  async function save(e) {
    e.preventDefault();
    if (!base) return;
    setSaving(true);
    setErr("");
    try {
      const url = editingId ? `${base}/specialists/${editingId}` : `${base}/specialists`;
      const r = await adminFetch(url, {
        method: editingId ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...form, priority: Number(form.priority) || 100 }),
      });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error(d.detail || `Save failed (${r.status})`);
      }
      setForm(BLANK);
      setEditingId(null);
      setModalOpen(false);
      await load();
    } catch (e) {
      setErr(e.message);
    } finally {
      setSaving(false);
    }
  }

  async function remove(id, name) {
    if (!base) return;
    setErr("");
    const r = await adminFetch(`${base}/specialists/${id}`, { method: "DELETE" });
    if (!r.ok) {
      setErr(`Could not remove ${name}`);
      return;
    }
    await load();
  }

  if (!platformTenantId) {
    return <div className="p-8 text-sm text-slate-500">Select a bank to manage its advisers.</div>;
  }

  // Only a product the assistant can actually route is a staffing gap. One it cannot recognise
  // is a training gap, and lumping them together made "9 products with nobody assigned" read as
  // nine hires when most of them could not have been reached whoever was assigned.
  const routable = products.filter((p) => p.routable);
  const unstaffed = routable.filter((p) => !p.staffed);
  const untrained = products.filter((p) => !p.routable);

  return (
    <div className="space-y-4">
      <div>
        <p className="text-2xs uppercase tracking-wider text-slate-500">Product advisers</p>
        <h2 className="text-xl font-semibold text-slate-100">{activeBankName || "Selected bank"}</h2>
        <p className="text-sm text-slate-500 mt-1 max-w-2xl">
          When a customer asks about one of these products, the assistant offers to book them in
          with the person named here — and emails that person their details.
        </p>
      </div>

      {err && (
        <div className="rounded border border-rose-500/40 bg-rose-500/5 px-3 py-2 text-sm text-rose-600">
          {err}
        </div>
      )}

      {/* Coverage first. This is the number the bank should act on: products the assistant can
          answer questions about but cannot connect anyone to. */}
      <div className="grid gap-3 md:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <div className="text-2xl font-semibold text-slate-100 tabular-nums">
            {routable.length - unstaffed.length}
            <span className="text-slate-500 text-base"> / {routable.length}</span>
          </div>
          <div className="text-2xs uppercase tracking-wider text-slate-500 mt-1">Products covered</div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <div className="text-2xl font-semibold text-slate-100 tabular-nums">{people.filter((p) => p.is_active).length}</div>
          <div className="text-2xs uppercase tracking-wider text-slate-500 mt-1">Active advisers</div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
          <div className="text-2xl font-semibold text-slate-100 tabular-nums">{bookings.length}</div>
          <div className="text-2xs uppercase tracking-wider text-slate-500 mt-1">Bookings made</div>
        </div>
      </div>

      {unstaffed.length > 0 && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-4">
          <p className="text-sm font-semibold text-amber-700 mb-1">
            {unstaffed.length} product{unstaffed.length === 1 ? "" : "s"} with nobody assigned
          </p>
          <p className="text-2xs text-slate-500 mb-2">
            The assistant will answer questions about these and then have to send the customer
            away, because it has no one to book them with.
          </p>
          <div className="flex flex-wrap gap-1.5">
            {unstaffed.map((p) => (
              <button
                key={p.key}
                type="button"
                disabled={!canManage}
                onClick={() => {
                  setForm({ ...BLANK, product_key: p.key });
                  setEditingId(null);
                  setTab("directory");
                  setModalOpen(true);
                }}
                className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-2xs text-amber-700 disabled:opacity-50"
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>
      )}

      {untrained.length > 0 && (
        <div className="rounded-xl border border-slate-700 bg-slate-950/40 p-4">
          <p className="text-sm font-semibold text-slate-200 mb-1">
            {untrained.length} published product{untrained.length === 1 ? "" : "s"} the assistant
            cannot answer about yet
          </p>
          <p className="text-2xs text-slate-500 mb-2">
            These are on the bank&rsquo;s own product list, so the assistant will read them back
            when a customer asks what you offer &mdash; but it cannot recognise a question about
            them, so it will never offer to book anyone. Assigning an adviser here changes
            nothing until the assistant is trained on the product.
          </p>
          <div className="flex flex-wrap gap-1.5">
            {untrained.map((p) => (
              <span
                key={p.key}
                className="rounded-full border border-slate-700 px-2.5 py-1 text-2xs text-slate-400"
              >
                {p.label}
              </span>
            ))}
          </div>
        </div>
      )}

      <div className="flex gap-2">
        {[
          ["directory", `Directory · ${people.length}`],
          ["bookings", `Bookings · ${bookings.length}`],
        ].map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className={`rounded-full px-3.5 py-1.5 text-xs uppercase tracking-wider transition ${
              tab === id
                ? "bg-slate-100 text-slate-900 border border-slate-100"
                : "border border-slate-600 text-slate-400 hover:bg-black/[0.04]"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="flex items-center gap-3 py-10 text-slate-500">
          <Spinner size="lg" />
          <span className="text-sm">Loading the directory…</span>
        </div>
      ) : tab === "directory" ? (
        <div className="grid gap-4 items-start">
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-slate-900/80 text-slate-400 text-2xs uppercase tracking-wide">
                <tr>
                  <th className="px-4 py-2 font-normal">Product</th>
                  <th className="px-4 py-2 font-normal">Adviser</th>
                  <th className="px-4 py-2 font-normal">Email</th>
                  <th className="px-4 py-2 font-normal">Rank</th>
                  <th className="px-4 py-2" />
                </tr>
              </thead>
              <tbody>
                {people.length === 0 && (
                  <tr>
                    <td colSpan={5} className="px-4 py-8 text-center text-slate-500">
                      Nobody assigned yet. Add the first adviser on the right.
                    </td>
                  </tr>
                )}
                {people.map((p) => (
                  <tr key={p.id} className="border-t border-slate-800">
                    <td className="px-4 py-2.5 text-slate-200">{p.product_label}</td>
                    <td className="px-4 py-2.5">
                      <div className="text-slate-200">{p.full_name}</div>
                      {p.job_title && <div className="text-2xs text-slate-500">{p.job_title}</div>}
                      {!p.is_active && (
                        <span className="text-2xs text-slate-500">· inactive, never offered</span>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-slate-400">{p.email}</td>
                    <td className="px-4 py-2.5 text-slate-400 tabular-nums">{p.priority}</td>
                    <td className="px-4 py-2.5 text-right whitespace-nowrap">
                      <button
                        type="button"
                        disabled={!canManage}
                        onClick={() => {
                          setForm({ ...p });
                          setEditingId(p.id);
                          setModalOpen(true);
                        }}
                        className="text-cyan-700 hover:underline disabled:opacity-40"
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        disabled={!canManage}
                        onClick={() => remove(p.id, p.full_name)}
                        className="ml-3 text-rose-600 hover:underline disabled:opacity-40"
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

        </div>
      ) : (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-900/80 text-slate-400 text-2xs uppercase tracking-wide">
              <tr>
                <th className="px-4 py-2 font-normal">Reference</th>
                <th className="px-4 py-2 font-normal">Product</th>
                <th className="px-4 py-2 font-normal">Customer</th>
                <th className="px-4 py-2 font-normal">Adviser</th>
                <th className="px-4 py-2 font-normal">Wants</th>
                <th className="px-4 py-2 font-normal">State</th>
              </tr>
            </thead>
            <tbody>
              {bookings.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                    No bookings yet.
                  </td>
                </tr>
              )}
              {bookings.map((b) => (
                <tr key={b.reference} className="border-t border-slate-800">
                  <td className="px-4 py-2.5 font-mono text-2xs text-slate-300">{b.reference}</td>
                  <td className="px-4 py-2.5 text-slate-200">{b.product_label}</td>
                  <td className="px-4 py-2.5 text-slate-400">
                    {b.customer_name || b.customer_external_id}
                  </td>
                  <td className="px-4 py-2.5 text-slate-400">{b.specialist_name || "—"}</td>
                  <td className="px-4 py-2.5 text-slate-400">
                    {b.preferred_at_text || "no preference"}
                    <span className="text-slate-500">
                      {" · "}
                      {b.meeting_mode === "in_person" ? "in person" : "online"}
                    </span>
                  </td>
                  <td className="px-4 py-2.5">
                    <span
                      className={`inline-block rounded-full border px-2 py-0.5 text-2xs ${
                        BOOKING_TONE[b.status] || BOOKING_TONE.cancelled
                      }`}
                    >
                      {b.status}
                    </span>
                    {/* A failed booking is a customer who was told someone would call and
                        nobody was told. It needs to be visible, not buried in a status word. */}
                    {b.status === "failed" && b.delivery_detail && (
                      <div className="text-2xs text-rose-600 mt-1 max-w-xs">{b.delivery_detail}</div>
                    )}
                    {b.status === "notified" && b.delivery_detail && (
                      <div className="text-2xs text-slate-500 mt-1 max-w-xs">{b.delivery_detail}</div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Floating action. Sits above the content rather than in it, so the directory reads as
          one table instead of a table squeezed beside a form. */}
      {canManage && (
        <button
          type="button"
          onClick={() => {
            setForm(BLANK);
            setEditingId(null);
            setModalOpen(true);
          }}
          aria-label="Add an adviser"
          className="fixed bottom-8 right-8 z-40 flex h-14 w-14 items-center justify-center rounded-full
                     bg-gradient-to-br from-cyan-400 to-cyan-600 text-white shadow-[0_10px_30px_rgba(8,145,178,0.35)]
                     ring-1 ring-white/60 transition hover:scale-105 active:scale-95
                     focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-cyan-500"
        >
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" />
          </svg>
        </button>
      )}

      {modalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label={editingId ? "Edit adviser" : "Add an adviser"}
        >
          {/* Scrim: blurred rather than merely dark, so the screen behind reads as frosted
              glass and the modal looks like it is floating above the same surface. */}
          <div
            className="absolute inset-0 bg-slate-950/30 backdrop-blur-md"
            onClick={() => setModalOpen(false)}
          />
          <div
            className="relative w-full max-w-lg max-h-[88vh] overflow-y-auto rounded-2xl
                       border border-white/70 bg-white/80 backdrop-blur-xl
                       shadow-[0_24px_70px_rgba(8,47,73,0.18)] p-6"
          >
            {/* The bright top edge is what sells glass — a pane catches light on its leading
                edge, and without it this is just a translucent rectangle. */}
            <div className="pointer-events-none absolute inset-x-8 top-0 h-px bg-white/90" />

            <div className="flex items-start justify-between gap-4 mb-5">
              <div>
                <h3 className="text-lg font-semibold text-slate-100">
                  {editingId ? "Edit adviser" : "Add an adviser"}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                aria-label="Close"
                className="rounded-full p-1.5 text-slate-500 hover:bg-black/[0.05]"
              >
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
              </button>
            </div>

            <form onSubmit={save} className="space-y-3">
                        <Field label="Product">
              <select
                required
                value={form.product_key}
                onChange={(e) => setForm({ ...form, product_key: e.target.value })}
                className={inputCls}
              >
                <option value="">Choose a product…</option>
                <optgroup label="Published products">
                  {products
                    .filter((p) => p.source === "published")
                    .map((p) => (
                      <option key={p.key} value={p.key} disabled={!p.routable}>
                        {p.label}
                        {!p.routable ? " · not trained" : p.staffed ? " · covered" : ""}
                      </option>
                    ))}
                </optgroup>
                {products.some((p) => p.source === "assistant") && (
                  <optgroup label="Other topics the assistant handles">
                    {products
                      .filter((p) => p.source === "assistant")
                      .map((p) => (
                        <option key={p.key} value={p.key}>
                          {p.label}
                          {p.staffed ? " · covered" : ""}
                        </option>
                      ))}
                  </optgroup>
                )}
              </select>
            </Field>

            <Field label="Full name">
              <input
                required
                value={form.full_name}
                onChange={(e) => setForm({ ...form, full_name: e.target.value })}
                placeholder="Ama Boateng"
                className={inputCls}
              />
            </Field>

            <Field label="Email">
              <input
                required
                type="email"
                value={form.email}
                onChange={(e) => setForm({ ...form, email: e.target.value })}
                placeholder="ama.boateng@bank.com"
                className={inputCls}
              />
            </Field>

            <Field label="Job title">
              <input
                value={form.job_title || ""}
                onChange={(e) => setForm({ ...form, job_title: e.target.value })}
                placeholder="Senior Mortgage Adviser"
                className={inputCls}
              />
            </Field>

            <Field label="Office">
              <input
                value={form.office_location || ""}
                onChange={(e) => setForm({ ...form, office_location: e.target.value })}
                placeholder="Accra Main Branch, 2nd floor"
                className={inputCls}
              />
            </Field>

            <div className="grid grid-cols-2 gap-3">
              <Field label="Rank · lowest goes first">
                <input
                  type="number"
                  min={1}
                  max={999}
                  value={form.priority}
                  onChange={(e) => setForm({ ...form, priority: e.target.value })}
                  className={inputCls}
                />
              </Field>
              <Field label="Offered to customers">
                <select
                  value={form.is_active ? "yes" : "no"}
                  onChange={(e) => setForm({ ...form, is_active: e.target.value === "yes" })}
                  className={inputCls}
                >
                  <option value="yes">Yes</option>
                  <option value="no">No — on leave</option>
                </select>
              </Field>
            </div>

            <div className="flex gap-2 pt-1">
              <button
                type="submit"
                disabled={!canManage || saving}
                className="flex-1 rounded bg-cyan-500/90 px-4 py-2 text-xs font-semibold uppercase tracking-wider text-white disabled:opacity-50"
              >
                <BusyLabel busy={saving} busyText="Saving…">
                  {editingId ? "Save changes" : "Add adviser"}
                </BusyLabel>
              </button>
              {editingId && (
                <button
                  type="button"
                  onClick={() => {
                    setForm(BLANK);
                    setEditingId(null);
                  }}
                  className="rounded border border-slate-600 px-4 py-2 text-xs uppercase tracking-wider text-slate-300"
                >
                  Cancel
                </button>
              )}
            </div>
            {!canManage && (
              <p className="text-2xs text-slate-500">
                Your role can view this directory but not change it.
              </p>
            )}
          </form>
          </div>
        </div>
      )}
    </div>
  );
}
