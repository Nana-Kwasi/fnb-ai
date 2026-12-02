import React, { useCallback, useEffect, useMemo, useState } from "react";
import { BusyLabel, Spinner } from "./Spinner";

// Where a bank's own APIs get wired in, without a deploy.
//
// Every outbound call the platform makes on a bank's behalf — blocking a card, reading a
// balance, emailing a product specialist — goes through one of these rows. Nothing about any
// provider is in our code: a bank on Resend, a bank on Microsoft Graph and a bank on its own
// core-banking gateway are three different rows, not three code paths. This screen is the only
// place that should ever need to change to onboard a fourth.
//
// The screen is organised around the two questions an operator actually has:
//
//   1. Is this capability live, and if not, why not? Mode and credential presence come first
//      and are readable without opening anything. A connector configured perfectly against an
//      environment variable nobody set on the host is the commonest live-integration failure,
//      and it is invisible until a customer's card block fails — so `secret_present` is shown
//      as its own state rather than buried in the edit form.
//   2. Does it actually work? The Test button sends one real request and reports what came
//      back, because a connector that returns 200 while its status mapping silently yields
//      nothing is the failure that otherwise reaches production.
//
// Credentials can be set here but never read back. They are encrypted before storage and no
// endpoint returns one, so the screen can finish an integration without ever being able to
// show a key — including to whoever typed it. Where the host sets an environment variable of
// the named type it still wins, so a deployment using a secrets manager is never overridden by
// something a console user typed months ago.

const MODES = ["live", "mirror", "disabled"];
const AUTH_TYPES = ["none", "bearer", "api_key", "basic"];
const METHODS = ["POST", "GET", "PUT", "PATCH", "DELETE"];

const CAPABILITIES = [
  { key: "notifications.email", label: "Email", blurb: "Booking requests and customer notices" },
  { key: "cards.block", label: "Block card", blurb: "Freeze a card at the bank" },
  { key: "cards.unblock", label: "Unblock card", blurb: "Release a frozen card" },
  { key: "cards.list", label: "List cards", blurb: "Cards the customer holds" },
  { key: "accounts.balance", label: "Balance", blurb: "Live balance lookup" },
  { key: "accounts.profile", label: "Profile", blurb: "Customer name, email, phone" },
  { key: "accounts.list", label: "Accounts", blurb: "Accounts the customer holds" },
];

// Starting points, not magic. Picking one fills the form with a shape that is known to work
// for that provider so an operator edits something real instead of an empty box — the Graph
// and Resend bodies are exactly what those APIs expect.
const PRESETS = {
  "smtp-gmail": {
    label: "Gmail / Google Workspace (SMTP)",
    capability: "notifications.email",
    method: "POST",
    url_template: "smtp://smtp.gmail.com:587",
    auth_type: "basic",
    auth_header: "",
    secret_env: "SMTP_CREDENTIALS",
    request_template: {
      to: ["{to_email}"],
      from: "noreply@yourbank.com",
      subject: "{subject}",
      text: "{body}",
      html: "{html}",
      attachments: [
        {
          _require: "logo_base64",
          content: "{logo_base64}",
          filename: "{logo_filename}",
          content_id: "{logo_cid}",
          content_type: "{logo_mime}",
        },
      ],
    },
  },
  resend: {
    label: "Resend (HTTP API)",
    capability: "notifications.email",
    method: "POST",
    url_template: "https://api.resend.com/emails",
    auth_type: "bearer",
    auth_header: "Authorization",
    secret_env: "RESEND_API_KEY",
    request_template: {
      to: ["{to_email}"],
      from: "noreply@yourbank.com",
      subject: "{subject}",
      text: "{body}",
      html: "{html}",
    },
  },
  graph: {
    label: "Microsoft 365 / Outlook (Graph)",
    capability: "notifications.email",
    method: "POST",
    url_template: "https://graph.microsoft.com/v1.0/users/SENDER@yourbank.com/sendMail",
    auth_type: "bearer",
    auth_header: "Authorization",
    secret_env: "GRAPH_ACCESS_TOKEN",
    request_template: {
      message: {
        subject: "{subject}",
        body: { contentType: "HTML", content: "{html}" },
        toRecipients: [{ emailAddress: { address: "{to_email}" } }],
      },
      saveToSentItems: true,
    },
  },
};

const BLANK = {
  mode: "mirror",
  method: "POST",
  url_template: "",
  request_template: {},
  static_headers: {},
  auth_type: "none",
  auth_header: "",
  secret_env: "",
  response_status_path: "",
  status_value_map: {},
  timeout_ms: 6000,
  max_retries: 1,
  verify_tls: true,
  is_active: true,
  notes: "",
};

const inputCls =
  "w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100";
const monoCls = `${inputCls} font-mono text-xs leading-relaxed`;

function Field({ label, hint, children }) {
  return (
    <label className="block">
      <span className="block text-2xs uppercase tracking-wider text-slate-500 mb-1">{label}</span>
      {children}
      {hint ? <span className="block text-2xs text-slate-500 mt-1">{hint}</span> : null}
    </label>
  );
}

function Pill({ tone, children }) {
  const tones = {
    live: "text-emerald-700 bg-emerald-500/10 border-emerald-500/30",
    mirror: "text-amber-700 bg-amber-500/10 border-amber-500/30",
    disabled: "text-slate-500 bg-slate-500/10 border-slate-500/30",
    bad: "text-rose-600 bg-rose-500/10 border-rose-500/40",
    ok: "text-emerald-700 bg-emerald-500/10 border-emerald-500/30",
  };
  return (
    <span className={`inline-block rounded border px-2 py-0.5 text-2xs font-medium ${tones[tone] || tones.disabled}`}>
      {children}
    </span>
  );
}

export default function Connectors({ adminFetch, platformTenantId, activeBankName, canManage }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [editing, setEditing] = useState(null); // capability key
  const [form, setForm] = useState(BLANK);
  const [bodyText, setBodyText] = useState("{}");
  const [bodyErr, setBodyErr] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [testEmail, setTestEmail] = useState("");
  const [secretValue, setSecretValue] = useState("");

  const byCapability = useMemo(() => {
    const m = {};
    rows.forEach((r) => {
      m[r.capability] = r;
    });
    return m;
  }, [rows]);

  const load = useCallback(async () => {
    if (!platformTenantId) return;
    setLoading(true);
    setErr("");
    try {
      const data = await adminFetch(`/api/v1/admin/tenants/${platformTenantId}/action-connectors`);
      setRows(Array.isArray(data) ? data : []);
    } catch (e) {
      setErr(e?.message || "Could not load connectors");
    } finally {
      setLoading(false);
    }
  }, [adminFetch, platformTenantId]);

  useEffect(() => {
    load();
  }, [load]);

  function openEditor(capability) {
    const existing = byCapability[capability];
    const next = existing ? { ...BLANK, ...existing } : { ...BLANK };
    setForm(next);
    setBodyText(JSON.stringify(next.request_template || {}, null, 2));
    setBodyErr("");
    setTestResult(null);
    setSecretValue("");
    setEditing(capability);
  }

  function applyPreset(key) {
    const p = PRESETS[key];
    if (!p) return;
    setForm((f) => ({
      ...f,
      method: p.method,
      url_template: p.url_template,
      auth_type: p.auth_type,
      auth_header: p.auth_header,
      secret_env: p.secret_env,
    }));
    setBodyText(JSON.stringify(p.request_template, null, 2));
    setBodyErr("");
  }

  async function save() {
    let parsed;
    try {
      parsed = JSON.parse(bodyText || "{}");
    } catch (e) {
      setBodyErr("Request template is not valid JSON");
      return;
    }
    setSaving(true);
    setErr("");
    setNote("");
    try {
      const payload = {
        mode: form.mode,
        method: form.method,
        url_template: form.url_template,
        request_template: parsed,
        static_headers: form.static_headers || {},
        auth_type: form.auth_type,
        auth_header: form.auth_header || null,
        secret_env: form.secret_env || null,
        response_status_path: form.response_status_path || null,
        status_value_map: form.status_value_map || {},
        timeout_ms: Number(form.timeout_ms) || 6000,
        max_retries: Number(form.max_retries) || 0,
        verify_tls: !!form.verify_tls,
        is_active: !!form.is_active,
        notes: form.notes || null,
      };
      // Only sent when something was typed. Omitting it means "leave the stored credential
      // alone", so saving an unrelated field from a screen that cannot show the secret does
      // not silently wipe it.
      if (secretValue.trim()) payload.secret_value = secretValue.trim();
      await adminFetch(
        `/api/v1/admin/tenants/${platformTenantId}/action-connectors/${editing}`,
        { method: "PUT", body: JSON.stringify(payload) }
      );
      setNote(secretValue.trim() ? `Saved ${editing} and stored its credential` : `Saved ${editing}`);
      setSecretValue("");
      setEditing(null);
      await load();
    } catch (e) {
      setErr(e?.message || "Could not save");
    } finally {
      setSaving(false);
    }
  }

  async function remove(capability) {
    if (!window.confirm(`Delete the ${capability} connector? The assistant will stop using it.`)) return;
    setErr("");
    try {
      await adminFetch(
        `/api/v1/admin/tenants/${platformTenantId}/action-connectors/${capability}`,
        { method: "DELETE" }
      );
      setNote(`Deleted ${capability}`);
      await load();
    } catch (e) {
      setErr(e?.message || "Could not delete");
    }
  }

  async function runTest(capability) {
    setTesting(true);
    setTestResult(null);
    setErr("");
    try {
      const body = { card_external_id: "", customer_external_id: "" };
      if (capability === "notifications.email") body.to_email = testEmail.trim();
      const out = await adminFetch(
        `/api/v1/admin/tenants/${platformTenantId}/action-connectors/${capability}/test`,
        { method: "POST", body: JSON.stringify(body) }
      );
      setTestResult(out);
    } catch (e) {
      setTestResult({ ok: false, detail: e?.message || "Test failed" });
    } finally {
      setTesting(false);
    }
  }

  if (!platformTenantId) {
    return <div className="text-sm text-slate-400">Select a bank first.</div>;
  }

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-slate-100">Connectors</h2>
        <p className="text-sm text-slate-400 mt-1 max-w-3xl">
          How {activeBankName || "this bank"}&rsquo;s own systems are reached. Each capability is
          one configured request — the assistant calls it, we never hard-code a provider. Change
          a provider here and it takes effect on the next call; no deploy.
        </p>
      </div>

      {err ? (
        <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-sm text-rose-600">
          {err}
        </div>
      ) : null}
      {note ? (
        <div className="rounded border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-700">
          {note}
        </div>
      ) : null}

      {loading ? (
        <Spinner />
      ) : (
        <div className="grid gap-3">
          {CAPABILITIES.map(({ key, label, blurb }) => {
            const row = byCapability[key];
            const configured = !!row;
            const needsSecret = row && row.auth_type !== "none";
            const secretMissing = needsSecret && !row.secret_present;
            return (
              <div
                key={key}
                className="rounded-lg border border-slate-700 bg-slate-950 px-4 py-3"
              >
                <div className="flex items-start justify-between gap-4 flex-wrap">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-semibold text-slate-100">{label}</span>
                      <span className="font-mono text-2xs text-slate-500">{key}</span>
                      {configured ? <Pill tone={row.mode}>{row.mode}</Pill> : <Pill tone="disabled">not configured</Pill>}
                      {secretMissing ? <Pill tone="bad">credential missing</Pill> : null}
                      {configured && !row.is_active ? <Pill tone="disabled">inactive</Pill> : null}
                    </div>
                    <div className="text-2xs text-slate-500 mt-1">{blurb}</div>
                    {configured ? (
                      <div className="font-mono text-2xs text-slate-400 mt-1.5 truncate">
                        {row.method} {row.url_template || "(no url)"}
                      </div>
                    ) : null}
                    {secretMissing ? (
                      <div className="text-2xs text-rose-600 mt-1">
                        {row.secret_env
                          ? `${row.secret_env} is not set on this host — calls will fail until it is.`
                          : "auth is set but no environment variable is named."}
                      </div>
                    ) : null}
                  </div>
                  {canManage ? (
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        onClick={() => openEditor(key)}
                        className="rounded border border-slate-700 px-3 py-1.5 text-2xs text-slate-200 hover:border-slate-500"
                      >
                        {configured ? "Edit" : "Configure"}
                      </button>
                      {configured ? (
                        <button
                          onClick={() => remove(key)}
                          className="rounded border border-rose-500/40 px-3 py-1.5 text-2xs text-rose-600 hover:border-rose-500"
                        >
                          Delete
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {editing ? (
        <div className="rounded-lg border border-slate-700 bg-slate-950 p-4 space-y-4">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div>
              <div className="text-sm font-semibold text-slate-100">{editing}</div>
              <div className="text-2xs text-slate-500">
                Placeholders in <code>{"{braces}"}</code> are filled per call. URL values are
                percent-encoded; body values are not.
              </div>
            </div>
            <button
              onClick={() => setEditing(null)}
              className="text-2xs text-slate-400 hover:text-slate-200"
            >
              Close
            </button>
          </div>

          {editing === "notifications.email" ? (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-2xs uppercase tracking-wider text-slate-500">Start from</span>
              {Object.entries(PRESETS).map(([k, p]) => (
                <button
                  key={k}
                  onClick={() => applyPreset(k)}
                  className="rounded border border-slate-700 px-2.5 py-1 text-2xs text-slate-200 hover:border-slate-500"
                >
                  {p.label}
                </button>
              ))}
            </div>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Mode" hint="mirror records the call without making it">
              <select
                className={inputCls}
                value={form.mode}
                onChange={(e) => setForm({ ...form, mode: e.target.value })}
              >
                {MODES.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </Field>
            <Field label="Method">
              <select
                className={inputCls}
                value={form.method}
                onChange={(e) => setForm({ ...form, method: e.target.value })}
              >
                {METHODS.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </Field>
            <Field label="Timeout (ms)">
              <input
                className={inputCls}
                type="number"
                value={form.timeout_ms}
                onChange={(e) => setForm({ ...form, timeout_ms: e.target.value })}
              />
            </Field>
          </div>

          <Field
            label="URL"
            hint="https:// for an API, or smtp://host:port to send mail directly"
          >
            <input
              className={monoCls}
              value={form.url_template}
              onChange={(e) => setForm({ ...form, url_template: e.target.value })}
              placeholder="https://api.provider.com/send"
            />
          </Field>

          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Auth type">
              <select
                className={inputCls}
                value={form.auth_type}
                onChange={(e) => setForm({ ...form, auth_type: e.target.value })}
              >
                {AUTH_TYPES.map((a) => (
                  <option key={a} value={a}>{a}</option>
                ))}
              </select>
            </Field>
            <Field label="Auth header" hint="blank uses the default for the type">
              <input
                className={inputCls}
                value={form.auth_header || ""}
                onChange={(e) => setForm({ ...form, auth_header: e.target.value })}
                placeholder="Authorization"
              />
            </Field>
            <Field
              label="Credential variable"
              hint="The NAME of an env var on the host — never the value"
            >
              <input
                className={monoCls}
                value={form.secret_env || ""}
                onChange={(e) => setForm({ ...form, secret_env: e.target.value })}
                placeholder="PROVIDER_API_KEY"
              />
            </Field>
          </div>

          <div className="rounded border border-slate-700 bg-slate-950 p-3 space-y-2">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-2xs uppercase tracking-wider text-slate-500">Credential</span>
              {form.secret_source === "env" ? (
                <Pill tone="ok">from environment</Pill>
              ) : form.secret_source === "stored" ? (
                <Pill tone="ok">stored, encrypted</Pill>
              ) : (
                <Pill tone="bad">not set</Pill>
              )}
              {form.secret_updated_at ? (
                <span className="text-2xs text-slate-500">
                  set {new Date(form.secret_updated_at).toLocaleDateString()}
                </span>
              ) : null}
            </div>
            <input
              className={inputCls}
              type="password"
              autoComplete="new-password"
              value={secretValue}
              onChange={(e) => setSecretValue(e.target.value)}
              placeholder={
                form.secret_source === "none"
                  ? "Paste the credential to store it"
                  : "Leave blank to keep the current credential"
              }
            />
            <div className="text-2xs text-slate-500">
              Encrypted before it is saved and never returned by any endpoint — not here, not
              anywhere. Leave blank to keep what is set.
              {form.secret_source === "env" ? (
                <> The environment variable <code>{form.secret_env}</code> is set and takes
                precedence over anything stored here.</>
              ) : null}
            </div>
          </div>

          <Field
            label="Request template (JSON)"
            hint="The body sent to the provider. Placeholders are substituted into string values."
          >
            <textarea
              className={monoCls}
              rows={12}
              value={bodyText}
              onChange={(e) => {
                setBodyText(e.target.value);
                setBodyErr("");
              }}
            />
          </Field>
          {bodyErr ? <div className="text-2xs text-rose-600">{bodyErr}</div> : null}

          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Retries" hint="timeouts and 5xx only">
              <input
                className={inputCls}
                type="number"
                min={0}
                max={3}
                value={form.max_retries}
                onChange={(e) => setForm({ ...form, max_retries: e.target.value })}
              />
            </Field>
            <Field label="Verify TLS">
              <select
                className={inputCls}
                value={form.verify_tls ? "yes" : "no"}
                onChange={(e) => setForm({ ...form, verify_tls: e.target.value === "yes" })}
              >
                <option value="yes">yes</option>
                <option value="no">no</option>
              </select>
            </Field>
            <Field label="Active">
              <select
                className={inputCls}
                value={form.is_active ? "yes" : "no"}
                onChange={(e) => setForm({ ...form, is_active: e.target.value === "yes" })}
              >
                <option value="yes">yes</option>
                <option value="no">no</option>
              </select>
            </Field>
          </div>

          <Field label="Notes" hint="For whoever picks this up next">
            <input
              className={inputCls}
              value={form.notes || ""}
              onChange={(e) => setForm({ ...form, notes: e.target.value })}
            />
          </Field>

          <div className="flex items-center gap-2 flex-wrap pt-1">
            <button
              onClick={save}
              disabled={saving}
              className="rounded bg-emerald-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-60"
            >
              {saving ? <BusyLabel label="Saving" /> : "Save"}
            </button>
            <button
              onClick={() => setEditing(null)}
              className="rounded border border-slate-700 px-4 py-2 text-sm text-slate-200"
            >
              Cancel
            </button>
          </div>

          <div className="border-t border-slate-700 pt-4 space-y-2">
            <div className="text-2xs uppercase tracking-wider text-slate-500">
              Test — sends one real request
            </div>
            {editing === "notifications.email" ? (
              <input
                className={inputCls}
                value={testEmail}
                onChange={(e) => setTestEmail(e.target.value)}
                placeholder="where to send the test email"
              />
            ) : (
              <div className="text-2xs text-slate-500">
                Card capabilities are tested from the fraud desk against a real test card.
              </div>
            )}
            <button
              onClick={() => runTest(editing)}
              disabled={
                testing || (editing === "notifications.email" && !testEmail.trim())
              }
              className="rounded border border-slate-700 px-3 py-1.5 text-2xs text-slate-200 disabled:opacity-50"
            >
              {testing ? <BusyLabel label="Sending" /> : "Send test"}
            </button>
            {testResult ? (
              <div
                className={`rounded border px-3 py-2 text-2xs ${
                  testResult.ok
                    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700"
                    : "border-rose-500/40 bg-rose-500/10 text-rose-600"
                }`}
              >
                <div className="font-medium">
                  {testResult.ok ? "Delivered" : "Failed"}
                  {testResult.http_status ? ` · HTTP ${testResult.http_status}` : ""}
                  {typeof testResult.latency_ms === "number" ? ` · ${testResult.latency_ms}ms` : ""}
                </div>
                {testResult.detail ? <div className="mt-1">{testResult.detail}</div> : null}
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      <p className="text-2xs text-slate-500 max-w-3xl">
        Credentials are encrypted before storage and never returned by any endpoint, so this
        screen can set one but can never show one. Where an environment variable of the same
        name is set on the host it wins, so a deployment using a secrets manager is never
        overridden by something typed here.
      </p>
    </div>
  );
}
