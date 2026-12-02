import React, { useCallback, useEffect, useState } from "react";
import { BusyLabel, Spinner } from "./Spinner";

// What the bank lends, and where the bank is.
//
// Both were seeded by running Python against the database, which is fine for one demo tenant
// and is not a product: every threshold in the loan pre-check is per-tenant configuration
// precisely so a rate can change without a deployment, and a branch list nobody can edit is a
// branch list that is wrong within a month.
//
// One screen, two tabs, because they are the same job — the facts about a bank that the
// assistant reads out — and a console with a screen per table is a console nobody can find
// anything in.
const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

const BLANK_PRODUCT = {
  product_key: "", name: "", summary: "", currency: "GHS",
  min_amount: "", max_amount: "", min_term_months: "", max_term_months: "",
  annual_rate_pct: "", arrangement_fee_pct: "", min_age: "", min_months_as_customer: "",
  is_active: true,
};

const BLANK_AREA = {
  name: "", city: "", region: "", country_code: "GH",
  latitude: "", longitude: "", aliases: [], is_active: true,
};

const BLANK_LOCATION = {
  kind: "branch", name: "", address: "", city: "", region: "", country_code: "GH",
  latitude: "", longitude: "", services: [], opening_hours: "", phone: "",
  is_24h: false, is_active: true,
};

const inputCls =
  "w-full rounded-lg border border-slate-700 bg-white px-3 py-2 text-sm text-ink " +
  "placeholder:text-slate-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/40";

/** Numbers arrive from inputs as strings; the API wants numbers or null, never "". */
const num = (v) => (v === "" || v === null || v === undefined ? null : Number(v));

export default function BankCatalogue({ platformTenantId, activeBankName, canManage, adminFetch }) {
  const [tab, setTab] = useState("loans");
  const [products, setProducts] = useState([]);
  const [locations, setLocations] = useState([]);
  const [areas, setAreas] = useState([]);
  const [serviceTags, setServiceTags] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [form, setForm] = useState(BLANK_PRODUCT);

  const base = platformTenantId ? `${API_BASE}/api/v1/admin/tenants/${platformTenantId}` : null;

  const load = useCallback(async () => {
    if (!base) return;
    setLoading(true);
    setErr(null);
    try {
      const [p, l, t, a] = await Promise.all([
        adminFetch(`${base}/loan-products`),
        adminFetch(`${base}/locations`),
        adminFetch(`${base}/location-service-tags`),
        adminFetch(`${base}/areas`),
      ]);
      if (!p.ok || !l.ok) throw new Error(`Failed to load (${p.status}/${l.status})`);
      setProducts(await p.json());
      setLocations(await l.json());
      setServiceTags(t.ok ? (await t.json()).tags || [] : []);
      setAreas(a.ok ? await a.json() : []);
    } catch (e) {
      setErr(e.message || "Could not load");
    } finally {
      setLoading(false);
    }
  }, [base, adminFetch]);

  useEffect(() => {
    load();
  }, [load]);

  const blankFor = (t) =>
    t === "loans" ? BLANK_PRODUCT : t === "areas" ? BLANK_AREA : BLANK_LOCATION;

  function openNew() {
    setForm(blankFor(tab));
    setEditingId(null);
    setModalOpen(true);
  }

  function openEdit(row) {
    // Nulls become "" so the inputs are controlled; num() puts them back on the way out.
    const blank = blankFor(tab);
    const next = { ...blank };
    for (const k of Object.keys(blank)) {
      const v = row[k];
      next[k] = v === null || v === undefined ? blank[k] : v;
    }
    setForm(next);
    setEditingId(row.id);
    setModalOpen(true);
  }

  async function save(e) {
    e.preventDefault();
    setSaving(true);
    setErr(null);
    const isLoan = tab === "loans";
    const isArea = tab === "areas";
    const body = isArea
      ? {
          ...form,
          latitude: num(form.latitude), longitude: num(form.longitude),
          region: form.region || null, aliases: form.aliases || [],
        }
      : isLoan
      ? {
          ...form,
          min_amount: num(form.min_amount), max_amount: num(form.max_amount),
          min_term_months: num(form.min_term_months), max_term_months: num(form.max_term_months),
          annual_rate_pct: num(form.annual_rate_pct),
          arrangement_fee_pct: num(form.arrangement_fee_pct),
          min_age: num(form.min_age), min_months_as_customer: num(form.min_months_as_customer),
          summary: form.summary || null,
        }
      : {
          ...form,
          latitude: num(form.latitude), longitude: num(form.longitude),
          address: form.address || null, city: form.city || null, region: form.region || null,
          opening_hours: form.opening_hours || null, phone: form.phone || null,
        };
    const path = isLoan ? "loan-products" : isArea ? "areas" : "locations";
    try {
      const r = await adminFetch(
        `${base}/${path}${editingId ? `/${editingId}` : ""}`,
        {
          method: editingId ? "PATCH" : "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      );
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        // The server explains range errors ("Minimum amount is above the maximum") — showing
        // its own sentence beats a generic failure the administrator has to guess at.
        throw new Error(
          typeof d.detail === "string" ? d.detail : `Save failed (${r.status})`
        );
      }
      setModalOpen(false);
      await load();
    } catch (e2) {
      setErr(e2.message || "Save failed");
    } finally {
      setSaving(false);
    }
  }

  async function remove(row) {
    const path = tab === "loans" ? "loan-products" : tab === "areas" ? "areas" : "locations";
    try {
      const r = await adminFetch(`${base}/${path}/${row.id}`, { method: "DELETE" });
      if (!r.ok) throw new Error(`Remove failed (${r.status})`);
      await load();
    } catch (e) {
      setErr(e.message || "Remove failed");
    }
  }

  if (!platformTenantId) {
    return <div className="p-8 text-sm text-slate-500">Select a bank to manage its catalogue.</div>;
  }

  const geocoded = locations.filter((l) => l.latitude !== null && l.longitude !== null).length;
  const locationCities = [...new Set(locations.map((l) => l.city).filter(Boolean))].sort();
  const rateless = products.filter((p) => p.annual_rate_pct === null).length;

  return (
    <div className="space-y-4">
      <div>
        <p className="text-2xs uppercase tracking-wider text-slate-500">Products &amp; places</p>
        <h2 className="text-xl font-semibold text-slate-100">{activeBankName || "Selected bank"}</h2>
        <p className="text-sm text-slate-500 mt-1 max-w-2xl">
          What the assistant quotes when a customer asks what you lend, or where to find you.
          Changes take effect on the next message &mdash; nothing here needs retraining.
        </p>
      </div>

      {err && (
        <div className="rounded border border-rose-500/40 bg-rose-500/5 px-3 py-2 text-sm text-rose-600">
          {err}
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-3">
        <Stat n={products.filter((p) => p.is_active).length} of={products.length} label="Loan products live" />
        <Stat n={locations.filter((l) => l.is_active).length} of={locations.length} label="Branches &amp; ATMs live" />
        <Stat n={geocoded} of={locations.length} label="With coordinates" />
      </div>

      {/* The one number that silently changes what the assistant will do. Without a single
          geocoded row it never offers to use a customer's location at all, because a permission
          prompt it cannot act on is worse than no prompt. */}
      {locations.length > 0 && geocoded === 0 && (
        <Notice tone="amber">
          None of your locations have coordinates, so the assistant will never offer to find the
          nearest one &mdash; it can only match on the area a customer types. Add latitude and
          longitude to switch that on.
        </Notice>
      )}
      {rateless > 0 && (
        <Notice tone="slate">
          {rateless} loan product{rateless === 1 ? " has" : "s have"} no rate, so the assistant
          says the rate is confirmed on application rather than estimating a monthly repayment.
        </Notice>
      )}

      <div className="flex gap-2">
        <Tab active={tab === "loans"} onClick={() => setTab("loans")}>
          Loan products · {products.length}
        </Tab>
        <Tab active={tab === "locations"} onClick={() => setTab("locations")}>
          Branches &amp; ATMs · {locations.length}
        </Tab>
        <Tab active={tab === "areas"} onClick={() => setTab("areas")}>
          Areas · {areas.length}
        </Tab>
      </div>

      {loading ? (
        <div className="p-6"><BusyLabel label="Loading" /></div>
      ) : tab === "areas" ? (
        <Table
          head={["Area", "City", "Coordinates", "Also called", ""]}
          rows={areas}
          empty="No areas yet. Customers who name a neighbourhood get whatever the bank has, rather than the nearest to them."
          render={(a) => [
            <div key="n">
              <div className="text-slate-100">{a.name}</div>
              {!a.city_has_locations && (
                <div className="text-2xs text-amber-600">
                  no branch in {a.city} — this area resolves to nothing
                </div>
              )}
            </div>,
            a.city,
            a.latitude !== null && a.longitude !== null ? (
              `${Number(a.latitude).toFixed(4)}, ${Number(a.longitude).toFixed(4)}`
            ) : (
              <span key="c" className="text-slate-500">city only</span>
            ),
            (a.aliases || []).length ? (a.aliases || []).join(", ") : "—",
          ]}
          onEdit={openEdit}
          onRemove={remove}
          canManage={canManage}
        />
      ) : tab === "loans" ? (
        <Table
          head={["Product", "Amount", "Term", "Rate", ""]}
          rows={products}
          empty="No loan products yet. The assistant will quote your knowledge base instead."
          render={(p) => [
            <div key="n">
              <div className="text-slate-100">{p.name}</div>
              <div className="text-2xs text-slate-500">{p.product_key}{p.is_active ? "" : " · not offered"}</div>
            </div>,
            p.min_amount !== null && p.max_amount !== null
              ? `${Number(p.min_amount).toLocaleString()}–${Number(p.max_amount).toLocaleString()} ${p.currency}`
              : "—",
            p.min_term_months && p.max_term_months ? `${p.min_term_months}–${p.max_term_months} mo` : "—",
            p.annual_rate_pct !== null ? `${p.annual_rate_pct}%` : <span key="r" className="text-slate-500">on application</span>,
          ]}
          onEdit={openEdit}
          onRemove={remove}
          canManage={canManage}
        />
      ) : (
        <Table
          head={["Place", "Where", "Services", "Hours", ""]}
          rows={locations}
          empty="No branches or ATMs yet. The assistant can only point customers at the app."
          render={(l) => [
            <div key="n">
              <div className="text-slate-100">{l.name}</div>
              <div className="text-2xs text-slate-500 uppercase">{l.kind}{l.is_active ? "" : " · hidden"}</div>
            </div>,
            <div key="w">
              <div>{l.city || "—"}</div>
              <div className="text-2xs text-slate-500">
                {l.latitude !== null && l.longitude !== null
                  ? `${Number(l.latitude).toFixed(4)}, ${Number(l.longitude).toFixed(4)}`
                  : "no coordinates"}
              </div>
            </div>,
            (l.services || []).length
              ? (l.services || []).map((s) => s.replace(/_/g, " ")).join(", ")
              : "—",
            l.is_24h ? "24 hours" : l.opening_hours || "—",
          ]}
          onEdit={openEdit}
          onRemove={remove}
          canManage={canManage}
        />
      )}

      {canManage && (
        <button
          type="button"
          onClick={openNew}
          aria-label={`Add ${tab === "loans" ? "a loan product" : tab === "areas" ? "an area" : "a branch or ATM"}`}
          className="fixed bottom-8 right-8 h-14 w-14 rounded-full bg-gradient-to-br from-cyan-400 to-cyan-600 text-white text-3xl leading-none shadow-lg shadow-cyan-500/30 hover:brightness-110"
        >
          +
        </button>
      )}

      {modalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
          <div
            className="absolute inset-0 bg-slate-950/30 backdrop-blur-sm"
            onClick={() => setModalOpen(false)}
          />
          <div className="relative w-full max-w-xl max-h-[86vh] overflow-y-auto rounded-2xl border border-white/60 bg-white/85 backdrop-blur-xl p-6 shadow-2xl">
            <div className="flex items-start justify-between gap-4 mb-5">
              <h3 className="text-lg font-semibold text-slate-100">
                {editingId ? "Edit" : "Add"}{" "}
                {tab === "loans" ? "loan product" : tab === "areas" ? "area" : "branch or ATM"}
              </h3>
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
              {tab === "loans" ? (
                <LoanFields form={form} setForm={setForm} editing={!!editingId} />
              ) : tab === "areas" ? (
                <AreaFields form={form} setForm={setForm} cities={locationCities} />
              ) : (
                <LocationFields form={form} setForm={setForm} tags={serviceTags} />
              )}
              <div className="flex gap-2 pt-2">
                <button
                  type="submit"
                  disabled={saving}
                  className="rounded-lg bg-cyan-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-60"
                >
                  {saving ? <Spinner size={14} /> : editingId ? "Save changes" : "Add"}
                </button>
                <button
                  type="button"
                  onClick={() => setModalOpen(false)}
                  className="rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-300"
                >
                  Cancel
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

function Stat({ n, of, label }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
      <div className="text-2xl font-semibold text-slate-100 tabular-nums">
        {n}
        <span className="text-slate-500 text-base"> / {of}</span>
      </div>
      <div className="text-2xs uppercase tracking-wider text-slate-500 mt-1">{label}</div>
    </div>
  );
}

function Notice({ tone, children }) {
  const cls =
    tone === "amber"
      ? "border-amber-500/40 bg-amber-500/5 text-amber-700"
      : "border-slate-700 bg-slate-950/40 text-slate-400";
  return <div className={`rounded-xl border p-4 text-2xs ${cls}`}>{children}</div>;
}

function Tab({ active, onClick, children }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`rounded-full px-4 py-1.5 text-2xs uppercase tracking-wider ${
        active ? "bg-slate-950 text-white" : "border border-slate-700 text-slate-400"
      }`}
    >
      {children}
    </button>
  );
}

function Table({ head, rows, render, onEdit, onRemove, canManage, empty }) {
  if (!rows.length) return <p className="text-sm text-slate-500 py-6">{empty}</p>;
  return (
    <div className="overflow-x-auto rounded-xl border border-slate-800">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-2xs uppercase tracking-wider text-slate-500">
            {head.map((h, i) => (
              <th key={i} className="text-left font-normal px-4 py-3">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className="border-t border-slate-800">
              {render(r).map((cell, i) => (
                <td key={i} className="px-4 py-3 align-top text-slate-300">{cell}</td>
              ))}
              <td className="px-4 py-3 text-right whitespace-nowrap">
                {canManage && (
                  <>
                    <button type="button" onClick={() => onEdit(r)} className="text-cyan-600 mr-3">Edit</button>
                    <button type="button" onClick={() => onRemove(r)} className="text-rose-600">Remove</button>
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Field({ label, children }) {
  return (
    <label className="block">
      <span className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">{label}</span>
      {children}
    </label>
  );
}

function LoanFields({ form, setForm, editing }) {
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  return (
    <>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Name">
          <input required value={form.name} onChange={set("name")} placeholder="Personal loan" className={inputCls} />
        </Field>
        <Field label="Key">
          {/* Immutable once saved: it is what an application row copied, and changing it would
              orphan every application ever made for this product. */}
          <input
            required
            disabled={editing}
            value={form.product_key}
            onChange={set("product_key")}
            placeholder="PERSONAL_LOAN"
            className={`${inputCls} ${editing ? "opacity-60" : ""}`}
          />
        </Field>
      </div>
      <Field label="Summary shown to customers">
        <input value={form.summary} onChange={set("summary")} placeholder="For customers aged 18 and over…" className={inputCls} />
      </Field>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Currency"><input value={form.currency} onChange={set("currency")} className={inputCls} /></Field>
        <Field label="Min amount"><input type="number" value={form.min_amount} onChange={set("min_amount")} className={inputCls} /></Field>
        <Field label="Max amount"><input type="number" value={form.max_amount} onChange={set("max_amount")} className={inputCls} /></Field>
      </div>
      <div className="grid grid-cols-4 gap-3">
        <Field label="Min months"><input type="number" value={form.min_term_months} onChange={set("min_term_months")} className={inputCls} /></Field>
        <Field label="Max months"><input type="number" value={form.max_term_months} onChange={set("max_term_months")} className={inputCls} /></Field>
        <Field label="Rate % · blank = on application">
          <input type="number" step="0.001" value={form.annual_rate_pct} onChange={set("annual_rate_pct")} className={inputCls} />
        </Field>
        <Field label="Fee %"><input type="number" step="0.001" value={form.arrangement_fee_pct} onChange={set("arrangement_fee_pct")} className={inputCls} /></Field>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Min age"><input type="number" value={form.min_age} onChange={set("min_age")} className={inputCls} /></Field>
        <Field label="Min months banking"><input type="number" value={form.min_months_as_customer} onChange={set("min_months_as_customer")} className={inputCls} /></Field>
        <Field label="Offered">
          <select value={form.is_active ? "yes" : "no"} onChange={(e) => setForm({ ...form, is_active: e.target.value === "yes" })} className={inputCls}>
            <option value="yes">Yes</option>
            <option value="no">No</option>
          </select>
        </Field>
      </div>
    </>
  );
}

function LocationFields({ form, setForm, tags }) {
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const toggle = (tag) =>
    setForm({
      ...form,
      services: form.services.includes(tag)
        ? form.services.filter((s) => s !== tag)
        : [...form.services, tag],
    });
  return (
    <>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Kind">
          <select value={form.kind} onChange={set("kind")} className={inputCls}>
            <option value="branch">Branch</option>
            <option value="atm">ATM</option>
          </select>
        </Field>
        <div className="col-span-2">
          <Field label="Name">
            <input required value={form.name} onChange={set("name")} placeholder="Accra Main Branch" className={inputCls} />
          </Field>
        </div>
      </div>
      <Field label="Address">
        <input value={form.address} onChange={set("address")} placeholder="1 Independence Ave, Ridge, Accra" className={inputCls} />
      </Field>
      <div className="grid grid-cols-3 gap-3">
        <Field label="City"><input value={form.city} onChange={set("city")} placeholder="Accra" className={inputCls} /></Field>
        <Field label="Region"><input value={form.region} onChange={set("region")} placeholder="Greater Accra" className={inputCls} /></Field>
        <Field label="Country"><input value={form.country_code} onChange={set("country_code")} maxLength={2} className={inputCls} /></Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Latitude"><input type="number" step="0.000001" value={form.latitude} onChange={set("latitude")} placeholder="5.560140" className={inputCls} /></Field>
        <Field label="Longitude"><input type="number" step="0.000001" value={form.longitude} onChange={set("longitude")} placeholder="-0.196500" className={inputCls} /></Field>
      </div>
      {/* Fixed tags, not free text: a branch tagged "cash deposits" instead of "cash_deposit"
          is a branch the assistant will never return for somebody asking to pay in. */}
      <Field label="Services">
        <div className="flex flex-wrap gap-1.5">
          {tags.map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => toggle(t)}
              className={`rounded-full px-2.5 py-1 text-2xs border ${
                form.services.includes(t)
                  ? "border-cyan-500 bg-cyan-500/10 text-cyan-700"
                  : "border-slate-700 text-slate-500"
              }`}
            >
              {t.replace(/_/g, " ")}
            </button>
          ))}
        </div>
      </Field>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <Field label="Opening hours">
            <input value={form.opening_hours} onChange={set("opening_hours")} placeholder="Mon–Fri 08:30–16:00" className={inputCls} />
          </Field>
        </div>
        <Field label="Open 24h">
          <select value={form.is_24h ? "yes" : "no"} onChange={(e) => setForm({ ...form, is_24h: e.target.value === "yes" })} className={inputCls}>
            <option value="no">No</option>
            <option value="yes">Yes</option>
          </select>
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Phone"><input value={form.phone} onChange={set("phone")} className={inputCls} /></Field>
        <Field label="Shown to customers">
          <select value={form.is_active ? "yes" : "no"} onChange={(e) => setForm({ ...form, is_active: e.target.value === "yes" })} className={inputCls}>
            <option value="yes">Yes</option>
            <option value="no">No</option>
          </select>
        </Field>
      </div>
    </>
  );
}


function AreaFields({ form, setForm, cities }) {
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  return (
    <>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Area name">
          <input required value={form.name} onChange={set("name")} placeholder="Pokuase" className={inputCls} />
        </Field>
        {/* Chosen from the cities that actually have branches. Free text here is a silent
            failure: a typo means the area resolves to nowhere, and the only symptom is a
            customer being told there is nothing near them. */}
        <Field label="Belongs to">
          <input
            required
            list="catalogue-cities"
            value={form.city}
            onChange={set("city")}
            placeholder="Accra"
            className={inputCls}
          />
          <datalist id="catalogue-cities">
            {(cities || []).map((c) => (
              <option key={c} value={c} />
            ))}
          </datalist>
        </Field>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Region"><input value={form.region} onChange={set("region")} placeholder="Greater Accra" className={inputCls} /></Field>
        <Field label="Latitude"><input type="number" step="0.000001" value={form.latitude} onChange={set("latitude")} placeholder="5.700000" className={inputCls} /></Field>
        <Field label="Longitude"><input type="number" step="0.000001" value={form.longitude} onChange={set("longitude")} placeholder="-0.280000" className={inputCls} /></Field>
      </div>
      <Field label="Also called — one per line">
        <textarea
          rows={2}
          value={(form.aliases || []).join("\n")}
          onChange={(e) =>
            setForm({
              ...form,
              aliases: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean),
            })
          }
          placeholder={"pokuasi\namasaman road"}
          className={inputCls}
        />
      </Field>
      <Field label="Recognised">
        <select value={form.is_active ? "yes" : "no"} onChange={(e) => setForm({ ...form, is_active: e.target.value === "yes" })} className={inputCls}>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </select>
      </Field>
    </>
  );
}
