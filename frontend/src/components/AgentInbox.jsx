import React, { useCallback, useEffect, useMemo, useState } from "react";

// The customer-facing half of this — "Talk to agent" — used to set a flag and say "someone will
// be with you shortly" with nothing behind it. This screen is the somebody. It is deliberately a
// worklist rather than a dashboard: an agent opens it to find who has been waiting longest and to
// pick that person up, and every element here serves that one act.

// Same variable and same fallback as App.jsx. This read VITE_API_BASE with a "" fallback, which
// is a different env var from the one the rest of the console uses — with no .env file it made
// every inbox request relative, so they hit the vite dev server, got index.html back, and failed
// as a JSON parse error rather than anything that pointed at the cause.
const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

const STATUS_STYLES = {
  OPEN: "bg-amber-500/15 text-amber-200 border-amber-500/30",
  ASSIGNED: "bg-sky-500/15 text-sky-200 border-sky-500/30",
  RESOLVED: "bg-emerald-500/15 text-emerald-200 border-emerald-500/30",
  CANCELLED: "bg-slate-500/15 text-slate-300 border-slate-500/30",
};

function waitLabel(minutes) {
  if (minutes == null) return "—";
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

// A wait is not just a number: past a point it is the story. Colour tracks how bad it has got, so
// a queue that has been ignored overnight cannot look the same as one opened five minutes ago.
function waitTone(minutes, status) {
  if (status === "RESOLVED" || status === "CANCELLED") return "text-slate-400";
  if (minutes == null) return "text-slate-400";
  if (minutes >= 240) return "text-rose-300 font-semibold";
  if (minutes >= 60) return "text-amber-300";
  return "text-slate-300";
}

export default function AgentInbox({ adminFetch, platformTenantId, activeBankName, currentUser }) {
  const [rows, setRows] = useState([]);
  const [counts, setCounts] = useState(null);
  const [statusFilter, setStatusFilter] = useState("OPEN");
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  // The message to the customer. Kept apart from `note` on purpose: one is spoken to the
  // customer in their chat, the other is written about them in the case record, and a single
  // box for both is how an internal remark ends up sent to the person it is about.
  const [message, setMessage] = useState("");
  const [sentFlash, setSentFlash] = useState(false);

  const base = useMemo(
    () => (platformTenantId ? `${API_BASE}/api/v1/admin/tenants/${platformTenantId}/escalations` : null),
    [platformTenantId]
  );

  const load = useCallback(async () => {
    if (!base) return;
    setLoading(true);
    setError("");
    try {
      const qs = statusFilter === "ALL" ? "" : `?status=${encodeURIComponent(statusFilter)}`;
      const [listRes, countRes] = await Promise.all([
        adminFetch(`${base}${qs}`),
        adminFetch(`${base}/counts`),
      ]);
      if (!listRes.ok) throw new Error(`Queue failed (${listRes.status})`);
      setRows(await listRes.json());
      if (countRes.ok) setCounts(await countRes.json());
    } catch (e) {
      setError(e.message || "Could not load the queue");
    } finally {
      setLoading(false);
    }
  }, [adminFetch, base, statusFilter]);

  useEffect(() => {
    load();
  }, [load]);

  // A worklist that only updates on reload silently goes stale while an agent reads one case, and
  // the number they are triaging on is a wait time that grows on its own.
  useEffect(() => {
    if (!base) return undefined;
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [base, load]);

  // Defined BEFORE the effect that depends on it. A dependency array is evaluated during render,
  // so an effect listing `refreshDetail` above this line threw
  // "Cannot access 'refreshDetail' before initialization" — and a throw during render takes the
  // whole console down to a blank page, not just this panel. The build passes either way, because
  // it is a runtime ordering fault rather than a syntax one.
  const refreshDetail = useCallback(
    async (id) => {
      if (!base || !id) return;
      try {
        const r = await adminFetch(`${base}/${id}`);
        if (r.ok) setDetail(await r.json());
      } catch {
        // A failed refresh is not worth an error banner over an open conversation; the next tick
        // will pick it up.
      }
    },
    [adminFetch, base]
  );

  // The open case refreshes far more often than the list, because it is a live conversation: the
  // customer is typing back while the agent reads it. Only while the case is still open — a
  // resolved one cannot change.
  useEffect(() => {
    if (!selected?.id) return undefined;
    if (selected.status === "RESOLVED" || selected.status === "CANCELLED") return undefined;
    const t = setInterval(() => refreshDetail(selected.id), 4000);
    return () => clearInterval(t);
  }, [selected?.id, selected?.status, refreshDetail]);

  async function openDetail(row) {
    setSelected(row);
    setDetail(null);
    setNote("");
    setMessage("");
    try {
      const r = await adminFetch(`${base}/${row.id}`);
      if (!r.ok) throw new Error(`Could not open ${row.reference_code}`);
      setDetail(await r.json());
    } catch (e) {
      setError(e.message);
    }
  }

  async function sendMessage() {
    const text = message.trim();
    if (!selected || !text) return;
    setBusy(true);
    setError("");
    try {
      const r = await adminFetch(`${base}/${selected.id}/reply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text }),
      });
      if (!r.ok) throw new Error((await r.text()) || `Could not send (${r.status})`);
      const updated = await r.json();
      setSelected(updated);
      setMessage("");
      // Re-read the case rather than appending locally. The detail endpoint returns the live
      // conversation now, so this shows the message exactly as it was stored — an optimistic append
      // looked right and then vanished on the next open, which is worse than a half-second wait.
      await refreshDetail(updated.id || selected.id);
      setSentFlash(true);
      setTimeout(() => setSentFlash(false), 2500);
      await load();
    } catch (e) {
      setError(e.message || "Could not send the message");
    } finally {
      setBusy(false);
    }
  }

  async function act(path, body) {
    if (!selected) return;
    setBusy(true);
    setError("");
    try {
      const r = await adminFetch(`${base}/${selected.id}/${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        const detailText = await r.text();
        throw new Error(detailText || `Action failed (${r.status})`);
      }
      const updated = await r.json();
      setSelected(updated);
      setDetail((d) => (d ? { ...d, ...updated } : d));
      await load();
    } catch (e) {
      setError(e.message || "Action failed");
    } finally {
      setBusy(false);
    }
  }

  if (!platformTenantId) {
    return <div className="text-slate-400 text-sm">Pick a bank to see its agent inbox.</div>;
  }

  const unresolved = counts?.unresolved ?? 0;
  const longest = counts?.longest_wait_minutes;

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Agent inbox</h2>
          <p className="text-sm text-slate-400">
            Customers of {activeBankName || "this bank"} who asked the assistant for a person.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {/* The two numbers an agent actually needs: how many are waiting, and how long the worst
              one has waited. A queue of three where someone has waited two days is in worse shape
              than thirty opened this morning. */}
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-center">
            <div className="text-lg font-semibold text-slate-100">{unresolved}</div>
            <div className="text-[11px] uppercase tracking-wide text-slate-400">waiting</div>
          </div>
          <div className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-center">
            <div className={`text-lg font-semibold ${waitTone(longest, "OPEN")}`}>
              {waitLabel(longest)}
            </div>
            <div className="text-[11px] uppercase tracking-wide text-slate-400">longest wait</div>
          </div>
          <button
            onClick={load}
            className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 hover:bg-slate-800"
          >
            {loading ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </div>

      <div className="flex gap-2 flex-wrap">
        {["OPEN", "ASSIGNED", "RESOLVED", "ALL"].map((s) => (
          <button
            key={s}
            onClick={() => setStatusFilter(s)}
            className={`rounded-full px-3 py-1 text-xs border ${
              statusFilter === s
                ? "bg-slate-100 text-slate-900 border-slate-100"
                : "border-slate-700 text-slate-300 hover:bg-slate-800"
            }`}
          >
            {s === "ALL" ? "All" : s.charAt(0) + s.slice(1).toLowerCase()}
            {counts?.counts?.[s] != null ? ` (${counts.counts[s]})` : ""}
          </button>
        ))}
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
        <div className="rounded-xl border border-slate-800 bg-slate-900/40 overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-slate-900/80 text-slate-400 text-xs uppercase tracking-wide">
              <tr>
                <th className="p-3 text-left">Reference</th>
                <th className="p-3 text-left">Customer</th>
                <th className="p-3 text-left">Waiting</th>
                <th className="p-3 text-left">Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 && (
                <tr>
                  <td colSpan={4} className="p-6 text-center text-slate-500">
                    {loading ? "Loading…" : "Nobody is waiting."}
                  </td>
                </tr>
              )}
              {rows.map((r) => (
                <tr
                  key={r.id}
                  onClick={() => openDetail(r)}
                  className={`cursor-pointer border-t border-slate-800 hover:bg-slate-800/50 ${
                    selected?.id === r.id ? "bg-slate-800/70" : ""
                  }`}
                >
                  <td className="p-3">
                    <div className="flex items-center gap-2">
                      {/* Urgent is a dot, not a word: it has to be findable while scanning. */}
                      {r.priority === "HIGH" && (
                        <span
                          title="Urgent — fraud or a card at risk"
                          className="inline-block h-2 w-2 rounded-full bg-rose-400"
                        />
                      )}
                      <span className="font-mono text-slate-200">{r.reference_code}</span>
                    </div>
                    <div className="text-xs text-slate-500 mt-0.5">{r.reason_intent || "—"}</div>
                  </td>
                  <td className="p-3 text-slate-300">{r.customer_external_id || "—"}</td>
                  <td className={`p-3 ${waitTone(r.waiting_minutes, r.status)}`}>
                    {waitLabel(r.waiting_minutes)}
                  </td>
                  <td className="p-3">
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[11px] ${
                        STATUS_STYLES[r.status] || STATUS_STYLES.CANCELLED
                      }`}
                    >
                      {r.status}
                    </span>
                    {r.assigned_to && (
                      <div className="text-[11px] text-slate-500 mt-1">{r.assigned_to}</div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-4">
          {!selected && (
            <div className="text-slate-500 text-sm">
              Pick a row to see the conversation and the customer's account context.
            </div>
          )}

          {selected && (
            <div className="space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <div className="font-mono text-slate-100">{selected.reference_code}</div>
                  <div className="text-xs text-slate-400">
                    {selected.customer_external_id} · {selected.channel || "—"} ·{" "}
                    {selected.mode === "queue" ? "in this queue" : selected.mode}
                  </div>
                </div>
                <span
                  className={`rounded-full border px-2 py-0.5 text-[11px] ${
                    STATUS_STYLES[selected.status] || STATUS_STYLES.CANCELLED
                  }`}
                >
                  {selected.status}
                </span>
              </div>

              {detail?.context?.identity && (
                <div className="rounded-lg border border-slate-700 bg-slate-900/80 p-3 text-sm">
                  <div className="text-lg font-semibold text-slate-100">
                    {detail.context.identity.name || selected.customer_external_id}
                  </div>
                  <div className="text-xs text-slate-400 mt-1 space-y-0.5">
                    {detail.context.identity.account_name && (
                      <div>{detail.context.identity.account_name}</div>
                    )}
                    <div>
                      {selected.customer_external_id}
                      {detail.context.identity.country ? ` · ${detail.context.identity.country}` : ""}
                    </div>
                    {/* Masked, so an agent can verify identity without this screen holding a full
                        contact record. The bank's own system is where a full number is looked up. */}
                    {(detail.context.identity.phone || detail.context.identity.email) && (
                      <div className="text-slate-500">
                        {[detail.context.identity.phone, detail.context.identity.email]
                          .filter(Boolean)
                          .join("  ·  ")}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {detail?.context && (
                <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3 text-sm">
                  <div className="text-xs uppercase tracking-wide text-slate-500 mb-2">
                    Their account
                  </div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-slate-300">
                    <div>Customer since</div>
                    <div className="text-slate-100">{detail.context.tenure || "—"}</div>
                    <div>Open fraud cases</div>
                    <div className="text-slate-100">{detail.context.fraud?.open_alerts ?? 0}</div>
                    <div>Held for checks</div>
                    <div className="text-slate-100">{detail.context.fraud?.otp_challenged ?? 0}</div>
                    <div>Blocked payments</div>
                    <div className="text-slate-100">{detail.context.fraud?.blocked ?? 0}</div>
                  </div>
                  {Array.isArray(detail.context.cards) && detail.context.cards.length > 0 && (
                    <div className="mt-2 text-xs text-slate-400">
                      {detail.context.cards.map((c, i) => (
                        <div key={i}>
                          {c.masked} — {c.status}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              <div>
                <div className="text-xs uppercase tracking-wide text-slate-500 mb-2">
                  What was said — so you don't ask them to repeat it
                </div>
                <div className="max-h-72 overflow-y-auto space-y-2 pr-1">
                  {(detail?.transcript || []).map((t, i) => (
                    <div
                      key={i}
                      className={`rounded-lg px-3 py-2 text-sm ${
                        t.role === "user"
                          ? "bg-rose-500/10 text-slate-100 border border-rose-500/20"
                          : t.role === "agent"
                          ? "bg-teal-500/10 text-slate-100 border border-teal-400/30"
                          : "bg-slate-800/70 text-slate-300"
                      }`}
                    >
                      <div className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">
                        {/* Three roles, not two. An agent's own message showing as "Assistant" made
                            it look like the bot had answered — the exact confusion this whole
                            handoff exists to remove. */}
                        {t.role === "user" ? "Customer" : t.role === "agent" ? "Agent" : "Assistant"}
                      </div>
                      <div className="whitespace-pre-wrap">{t.content}</div>
                    </div>
                  ))}
                  {detail && (detail.transcript || []).length === 0 && (
                    <div className="text-slate-500 text-sm">No transcript was captured.</div>
                  )}
                </div>
              </div>

              {selected.status !== "RESOLVED" && selected.status !== "CANCELLED" && (
                <div className="space-y-4 border-t border-slate-800 pt-3">
                  {/* Talking to the customer. This is the whole point of the handoff: the message
                      lands in the chat they are already sitting in, under everything the assistant
                      said, and the bot stays quiet until the case is closed. */}
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <label className="text-xs uppercase tracking-wide text-slate-500">
                        Reply to the customer
                      </label>
                      {sentFlash && <span className="text-xs text-emerald-300">Sent</span>}
                    </div>
                    <textarea
                      value={message}
                      onChange={(e) => setMessage(e.target.value)}
                      onKeyDown={(e) => {
                        // Enter sends, Shift+Enter makes a new line — what every chat does, and an
                        // agent typing to a waiting customer should not have to reach for a mouse.
                        if (e.key === "Enter" && !e.shiftKey) {
                          e.preventDefault();
                          sendMessage();
                        }
                      }}
                      placeholder="Type your message… they see this in their app. Enter to send."
                      className="w-full rounded-lg bg-slate-900 border border-slate-600 p-2 text-sm text-slate-100"
                      rows={3}
                    />
                    <button
                      disabled={busy || !message.trim()}
                      onClick={sendMessage}
                      className="rounded-lg bg-rose-500/25 border border-rose-400/50 px-4 py-2 text-sm font-medium text-rose-50 hover:bg-rose-500/40 disabled:opacity-40"
                    >
                      {busy ? "Sending…" : "Send message"}
                    </button>
                  </div>

                  <div className="space-y-2 border-t border-slate-800 pt-3">
                    <label className="text-xs uppercase tracking-wide text-slate-500">
                      Close the case
                    </label>
                    <textarea
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                      placeholder="What did you do for them? Recorded against the case — the customer does not see this."
                      className="w-full rounded-lg bg-slate-900 border border-slate-700 p-2 text-sm text-slate-200"
                      rows={2}
                    />
                  <div className="flex gap-2 flex-wrap">
                    <button
                      disabled={busy}
                      onClick={() => act("assign", { assigned_to: currentUser || "me" })}
                      className="rounded-lg bg-sky-500/20 border border-sky-500/40 px-3 py-2 text-sm text-sky-100 hover:bg-sky-500/30 disabled:opacity-50"
                    >
                      Take this
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => act("resolve", { resolution_note: note || null })}
                      className="rounded-lg bg-emerald-500/20 border border-emerald-500/40 px-3 py-2 text-sm text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-50"
                    >
                      Resolve
                    </button>
                    {/* Closing without helping is a different outcome, and recording it as
                        resolved would inflate the only number that says this queue is served. */}
                    <button
                      disabled={busy}
                      onClick={() => act("resolve", { resolution_note: note || null, cancelled: true })}
                      className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                    >
                      Cancel case
                    </button>
                  </div>
                  </div>
                </div>
              )}

              {selected.resolution_note && (
                <div className="text-sm text-slate-400 border-t border-slate-800 pt-3">
                  <span className="text-slate-500">Outcome: </span>
                  {selected.resolution_note}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
