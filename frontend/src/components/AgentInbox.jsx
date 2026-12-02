import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BusyLabel, Spinner } from "./Spinner";

// The agent's workspace: the queue of customers waiting for a person, the conversation with each
// one, and what customers said afterwards.
//
// Laid out as three fixed regions rather than one long column, because an agent does three separate
// things here and switching between them should not involve scrolling:
//
//   toolbar  — which list, and how to find one thing in it
//   list     — who is waiting, newest first, paged
//   case     — one conversation: who they are, what was said, what you send, how it closes
//
// Everything below serves that. Same variable and fallback as App.jsx — a different env var here
// silently pointed every request at the dev server.
const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

const PAGE_SIZE = 8;

const STATUS_STYLES = {
  OPEN: "bg-amber-500/15 text-amber-700 border-amber-500/30",
  ASSIGNED: "bg-sky-500/15 text-sky-700 border-sky-500/30",
  RESOLVED: "bg-emerald-500/15 text-emerald-700 border-emerald-500/30",
  CANCELLED: "bg-slate-500/15 text-slate-300 border-slate-500/30",
};

function waitLabel(minutes) {
  if (minutes == null) return "—";
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

// A wait past a point is the story, not a number. Colour tracks how bad it has become so a queue
// ignored overnight cannot look like one opened five minutes ago.
function waitTone(minutes, status) {
  if (status === "RESOLVED" || status === "CANCELLED") return "text-slate-400";
  if (minutes == null) return "text-slate-400";
  if (minutes >= 240) return "text-rose-600 font-semibold";
  if (minutes >= 60) return "text-amber-600";
  return "text-slate-300";
}

function when(value) {
  if (!value) return "—";
  const d = new Date(value);
  return d.toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function Stat({ label, value, tone = "text-slate-100" }) {
  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-center min-w-[5.5rem]">
      <div className={`text-lg font-semibold tabular-nums ${tone}`}>{value}</div>
      <div className="text-2xs uppercase tracking-wide text-slate-400">{label}</div>
    </div>
  );
}

// `total` may be null — the case-count endpoint counts the whole queue and knows nothing about a
// search term, so while a search is running the only honest thing to say is how many are on screen.
// Claiming "1–25 of 340" over a two-row search result is worse than admitting the total is unknown.
function Pager({ offset, limit, total, shown, hasMore, onPage, busy }) {
  const known = typeof total === "number";
  const from = shown === 0 ? 0 : offset + 1;
  const to = known ? Math.min(offset + limit, total) : offset + shown;
  const more = known ? to < total : hasMore;
  return (
    <div className="flex items-center justify-between border-t border-slate-800 px-3 py-2 text-xs text-slate-400">
      <span className="tabular-nums">
        {shown === 0 ? "Nothing to show" : known ? `${from}–${to} of ${total}` : `Showing ${from}–${to}`}
      </span>
      <div className="flex gap-2">
        <button
          disabled={busy || offset === 0}
          onClick={() => onPage(Math.max(0, offset - limit))}
          className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800 disabled:opacity-30"
        >
          Previous
        </button>
        <button
          disabled={busy || !more}
          onClick={() => onPage(offset + limit)}
          className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800 disabled:opacity-30"
        >
          Next
        </button>
      </div>
    </div>
  );
}

// One component, two desks.
//
// Care and fraud are different teams with different authority, but the work is identical — read
// the case, take it, answer the customer, close it — so they are the same screen filtered by
// `queue` rather than two copies that drift apart. Everything that genuinely differs between them
// (what the desk is called, whether the feedback tab applies) is a prop.
export default function AgentInbox({
  adminFetch,
  platformTenantId,
  activeBankName,
  currentUser,
  queue = "care",
}) {
  const isFraudDesk = queue === "fraud";
  const [tab, setTab] = useState("OPEN"); // OPEN | ASSIGNED | RESOLVED | ALL | FEEDBACK
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");

  const [rows, setRows] = useState([]);
  const [counts, setCounts] = useState(null);
  const [offset, setOffset] = useState(0);
  const [feedback, setFeedback] = useState(null);

  const [selected, setSelected] = useState(null);
  // Which half of an open case is showing. Only rendered once a case is selected — there is
  // nothing to put in tabs until then, and an empty tab strip over an empty pane is furniture.
  // Always reopens on Overview: an agent picking up a case reads who it is before replying.
  const [caseTab, setCaseTab] = useState("overview"); // overview | chat
  const transcriptRef = useRef(null);
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  // The message to the customer, kept apart from the closing note: one is spoken to them in their
  // chat, the other is written about them in the case record. One box for both is how an internal
  // remark ends up sent to the person it is about.
  const [message, setMessage] = useState("");
  const [sentFlash, setSentFlash] = useState(false);

  const base = useMemo(
    () => (platformTenantId ? `${API_BASE}/api/v1/admin/tenants/${platformTenantId}` : null),
    [platformTenantId]
  );
  const isFeedback = tab === "FEEDBACK";

  // Typing in the search box should not fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => {
      setQuery(search.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [search]);

  const load = useCallback(async () => {
    if (!base) return;
    setLoading(true);
    setError("");
    try {
      if (isFeedback) {
        const qs = new URLSearchParams({ offset: String(offset), limit: String(PAGE_SIZE) });
        if (query) qs.set("q", query);
        const r = await adminFetch(`${base}/feedback?${qs}`);
        if (!r.ok) throw new Error(`Feedback failed (${r.status})`);
        setFeedback(await r.json());
      } else {
        const qs = new URLSearchParams({
          offset: String(offset),
          limit: String(PAGE_SIZE),
          queue,
        });
        if (tab !== "ALL") qs.set("status", tab);
        if (query) qs.set("q", query);
        const [listRes, countRes] = await Promise.all([
          adminFetch(`${base}/escalations?${qs}`),
          adminFetch(`${base}/escalations/counts?queue=${encodeURIComponent(queue)}`),
        ]);
        if (!listRes.ok) throw new Error(`Queue failed (${listRes.status})`);
        setRows(await listRes.json());
        if (countRes.ok) setCounts(await countRes.json());
      }
    } catch (e) {
      setError(e.message || "Could not load");
    } finally {
      setLoading(false);
    }
  }, [adminFetch, base, tab, query, offset, isFeedback, queue]);

  useEffect(() => {
    load();
  }, [load]);

  // The list goes stale while an agent reads one case, and the wait times on it grow on their own.
  useEffect(() => {
    if (!base) return undefined;
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [base, load]);

  // Defined before the effect that lists it as a dependency — a dependency array is evaluated
  // during render, and referencing a `const` declared later throws before anything paints.
  const refreshDetail = useCallback(
    async (id) => {
      if (!base || !id) return;
      try {
        const r = await adminFetch(`${base}/escalations/${id}`);
        if (r.ok) setDetail(await r.json());
      } catch {
        // The next tick will pick it up; not worth an error banner over a live conversation.
      }
    },
    [adminFetch, base]
  );

  // An open case is a live conversation — the customer types back while the agent reads it, so a
  // screen that only updates on click makes the two talk past each other.
  useEffect(() => {
    if (!selected?.id) return undefined;
    if (selected.status === "RESOLVED" || selected.status === "CANCELLED") return undefined;
    const t = setInterval(() => refreshDetail(selected.id), 4000);
    return () => clearInterval(t);
  }, [selected?.id, selected?.status, refreshDetail]);

  // Runs after the pane is laid out, so scrollHeight is the final height rather than the height
  // it had before the messages rendered.
  useEffect(() => {
    if (caseTab !== "chat") return;
    const el = transcriptRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [caseTab, detail?.transcript?.length, selected?.id]);

  async function openCase(row) {
    setSelected(row);
    setDetail(null);
    setNote("");
    setMessage("");
    setError("");
    // Back to Overview for each case. Carrying the last case's tab over means opening a case
    // and landing in a conversation belonging to somebody you have not read about yet.
    setCaseTab("overview");
    await refreshDetail(row.id);
  }

  async function sendMessage() {
    const text = message.trim();
    if (!selected || !text) return;
    setBusy(true);
    setError("");
    try {
      const r = await adminFetch(`${base}/escalations/${selected.id}/reply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text }),
      });
      if (!r.ok) throw new Error((await r.text()) || `Could not send (${r.status})`);
      const updated = await r.json();
      setSelected(updated);
      setMessage("");
      // Re-read rather than appending locally: the detail endpoint returns the live conversation,
      // so this shows the message as it was actually stored.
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
      const r = await adminFetch(`${base}/escalations/${selected.id}/${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) throw new Error((await r.text()) || `Action failed (${r.status})`);
      const updated = await r.json();
      setSelected(updated);
      await refreshDetail(updated.id || selected.id);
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

  // Known only when nothing is being searched: the counts endpoint counts the whole queue by
  // status and cannot see the search term.
  const queueTotal = query
    ? null
    : tab === "ALL"
    ? Object.values(counts?.counts || {}).reduce((a, b) => a + b, 0)
    : counts?.counts?.[tab] ?? null;

  const isClosed = selected && (selected.status === "RESOLVED" || selected.status === "CANCELLED");
  // Taken by whoever is holding it. "Take this" disappears once someone has, because offering to
  // take a case that is already being worked invites two agents into one conversation.
  const isTaken = selected && selected.status === "ASSIGNED";
  const identity = detail?.context?.identity;

  return (
    <div className="space-y-4">
      {/* ── Header ─────────────────────────────────────────────────────────── */}
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">
            {isFraudDesk ? "Fraud desk" : "Agent inbox"}
          </h2>
          <p className="text-sm text-slate-400">
            {isFraudDesk
              ? `Payments ${activeBankName || "this bank"} stopped, and customers who asked for the fraud team.`
              : `Customers of ${activeBankName || "this bank"} who asked the assistant for a person.`}
          </p>
        </div>
        <div className="flex items-center gap-3 flex-wrap">
          {isFeedback ? (
            <>
              <Stat label="responses" value={feedback?.total ?? "—"} />
              <Stat
                label="avg score"
                value={feedback?.average_rating ?? "—"}
                tone={
                  feedback?.average_rating == null
                    ? "text-slate-100"
                    : feedback.average_rating >= 4
                    ? "text-emerald-600"
                    : feedback.average_rating >= 3
                    ? "text-amber-600"
                    : "text-rose-600"
                }
              />
            </>
          ) : (
            <>
              <Stat label="waiting" value={counts?.unresolved ?? "—"} />
              <Stat
                label="longest wait"
                value={waitLabel(counts?.longest_wait_minutes)}
                tone={waitTone(counts?.longest_wait_minutes, "OPEN")}
              />
            </>
          )}
          <button
            onClick={load}
            className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 hover:bg-slate-800"
          >
            <BusyLabel busy={loading} busyText="Refreshing…">Refresh</BusyLabel>
          </button>
        </div>
      </div>

      {/* ── Toolbar: which list, and finding one thing in it ───────────────── */}
      <div className="flex items-center gap-3 flex-wrap justify-between">
        <div className="flex gap-2 flex-wrap">
          {/* Feedback is about how the care conversation went; the fraud desk does not run that
              survey, so the tab is not offered there rather than shown empty. */}
          {["OPEN", "ASSIGNED", "RESOLVED", "ALL", ...(isFraudDesk ? [] : ["FEEDBACK"])].map((t) => (
            <button
              key={t}
              onClick={() => {
                setTab(t);
                setOffset(0);
                setSelected(null);
                setDetail(null);
              }}
              className={`rounded-full px-3 py-1 text-xs border ${
                tab === t
                  ? "bg-slate-100 text-slate-900 border-slate-100"
                  : "border-slate-700 text-slate-300 hover:bg-slate-800"
              }`}
            >
              {t === "ALL" ? "All" : t === "FEEDBACK" ? "Feedback" : t.charAt(0) + t.slice(1).toLowerCase()}
              {!isFeedback && counts?.counts?.[t] != null ? ` (${counts.counts[t]})` : ""}
            </button>
          ))}
        </div>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={
            isFeedback ? "Search comments, customer or agent…" : "Search reference, customer or message…"
          }
          className="rounded-lg bg-slate-900 border border-slate-700 px-3 py-2 text-sm text-slate-200 w-72 max-w-full"
        />
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      )}

      {/* ── Feedback ───────────────────────────────────────────────────────── */}
      {isFeedback ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/40 overflow-hidden">
          <div className="table-scroll overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-slate-900/80 text-slate-400 text-xs uppercase tracking-wide">
                <tr>
                  <th className="p-3 text-left">Customer</th>
                  <th className="p-3 text-left">Score</th>
                  <th className="p-3 text-left">What they said</th>
                  <th className="p-3 text-left">About</th>
                  <th className="p-3 text-left">When</th>
                </tr>
              </thead>
              <tbody>
                {(feedback?.items || []).length === 0 && (
                  <tr>
                    <td colSpan={5} className="p-6 text-center text-slate-500">
                      <BusyLabel busy={loading} busyText="Loading…">No feedback yet.</BusyLabel>
                    </td>
                  </tr>
                )}
                {(feedback?.items || []).map((f) => (
                  <tr key={f.id} className="border-t border-slate-800 align-top">
                    <td className="p-3 text-slate-200">
                      {f.customer_name || f.customer_external_id || "—"}
                      {f.customer_name && (
                        <div className="text-xs text-slate-500">{f.customer_external_id}</div>
                      )}
                    </td>
                    <td className="p-3">
                      {f.rating == null ? (
                        <span className="text-slate-500">—</span>
                      ) : (
                        <span
                          className={`rounded-full border px-2 py-0.5 text-xs tabular-nums ${
                            f.rating >= 4
                              ? "bg-emerald-500/15 text-emerald-700 border-emerald-500/30"
                              : f.rating >= 3
                              ? "bg-amber-500/15 text-amber-700 border-amber-500/30"
                              : "bg-rose-500/15 text-rose-700 border-rose-500/30"
                          }`}
                        >
                          {f.rating}/5
                        </span>
                      )}
                    </td>
                    <td className="p-3 text-slate-300 max-w-md">{f.comment}</td>
                    <td className="p-3 text-slate-400 text-xs">
                      {/* Which conversation, and who handled it — a score with neither attached
                          cannot be acted on. */}
                      {f.reference_code ? (
                        <>
                          <div className="font-mono text-slate-300">{f.reference_code}</div>
                          <div>{f.agent ? f.agent.split("@")[0] : "—"}</div>
                        </>
                      ) : (
                        <span>assistant only</span>
                      )}
                    </td>
                    <td className="p-3 text-slate-400 text-xs whitespace-nowrap">{when(f.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager
            offset={feedback?.offset ?? 0}
            limit={feedback?.limit ?? PAGE_SIZE}
            total={feedback?.total ?? 0}
            shown={(feedback?.items || []).length}
            hasMore={!!feedback?.has_more}
            onPage={setOffset}
            busy={loading}
          />
        </div>
      ) : (
        /* ── Cases: the queue across the full width, the case underneath ────
           Side by side, the list had four columns in half a screen, so a reference and a
           customer id were all an agent could see — two cases from the same customer were
           indistinguishable without opening both. The width buys the columns that tell them
           apart: what was asked, on which channel, at what priority, and who holds it. */
        <div className="space-y-4">
          <div className="rounded-xl border border-slate-800 bg-slate-900/40 overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-slate-900/80 text-slate-400 text-xs uppercase tracking-wide">
                <tr>
                  <th className="p-3 text-left">Reference</th>
                  <th className="p-3 text-left">Customer</th>
                  {/* What they asked. The column that actually distinguishes two rows, and the
                      one there was no room for beside the case pane. */}
                  <th className="p-3 text-left">Subject</th>
                  <th className="p-3 text-left">Channel</th>
                  <th className="p-3 text-left">Priority</th>
                  <th className="p-3 text-left">Waiting</th>
                  <th className="p-3 text-left">With</th>
                  <th className="p-3 text-left">Status</th>
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 && (
                  <tr>
                    <td colSpan={8} className="p-6 text-center text-slate-500">
                      {loading ? "Loading…" : query ? "Nothing matches that search." : "Nobody is waiting."}
                    </td>
                  </tr>
                )}
                {rows.map((r) => (
                  <tr
                    key={r.id}
                    onClick={() => openCase(r)}
                    className={`cursor-pointer border-t border-slate-800 hover:bg-slate-800/50 ${
                      selected?.id === r.id ? "bg-slate-800/70" : ""
                    }`}
                  >
                    <td className="p-3">
                      <div className="flex items-center gap-2">
                        {r.priority === "HIGH" && (
                          <span
                            title="Urgent — fraud or a card at risk"
                            className="inline-block h-2 w-2 rounded-full bg-rose-400 shrink-0"
                          />
                        )}
                        <span className="font-mono text-slate-200">{r.reference_code}</span>
                      </div>
                      <div className="text-xs text-slate-500 mt-0.5">{when(r.created_at)}</div>
                    </td>
                    <td className="p-3 text-slate-300 whitespace-nowrap">{r.customer_external_id || "—"}</td>
                    <td className="p-3 text-slate-400 max-w-[22rem]">
                      {/* One line, clipped. A case whose subject wraps to three rows turns the
                          queue back into a wall, which is what the width was for. */}
                      <div className="truncate" title={r.trigger_message || ""}>
                        {r.trigger_message || "—"}
                      </div>
                    </td>
                    <td className="p-3 text-slate-500 whitespace-nowrap">
                      {(r.channel || "—").toString().replace(/_/g, " ").toLowerCase()}
                    </td>
                    <td className="p-3 whitespace-nowrap">
                      <span
                        // Same construction as STATUS_STYLES above: a tinted wash, a mid-weight
                        // border and dark text. The first attempt used rose-950 fills, which are
                        // dark-theme values — on this console's light ground they rendered as a
                        // muddy grey-pink with the label barely legible inside it.
                        className={`rounded-full border px-2 py-0.5 text-2xs ${
                          r.priority === "HIGH"
                            ? "bg-rose-500/15 text-rose-700 border-rose-500/30"
                            : "bg-slate-500/10 text-slate-500 border-slate-500/25"
                        }`}
                      >
                        {r.priority || "NORMAL"}
                      </span>
                    </td>
                    <td className={`p-3 tabular-nums whitespace-nowrap ${waitTone(r.waiting_minutes, r.status)}`}>
                      {waitLabel(r.waiting_minutes)}
                    </td>
                    <td className="p-3 text-slate-400 whitespace-nowrap">
                      {/* Who holds it. Unassigned is the state an agent is looking for, so it
                          says so rather than leaving the cell blank. */}
                      {r.assigned_to ? (
                        r.assigned_to.includes("@") ? r.assigned_to.split("@")[0] : "an agent"
                      ) : (
                        <span className="text-slate-600">unassigned</span>
                      )}
                    </td>
                    <td className="p-3">
                      <span
                        className={`rounded-full border px-2 py-0.5 text-xs ${
                          STATUS_STYLES[r.status] || STATUS_STYLES.CANCELLED
                        }`}
                      >
                        {r.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Pager
              offset={offset}
              limit={PAGE_SIZE}
              total={queueTotal}
              shown={rows.length}
              hasMore={rows.length === PAGE_SIZE}
              onPage={setOffset}
              busy={loading}
            />
          </div>

          {/* ── Which half of the open case: the line after the list ────────────
              Between the queue and the case, because that is the order the agent moves in:
              pick a case, then choose what to look at. Rendered only once a case is clicked. */}
          {selected && (
            <div className="flex items-center gap-1 border-b border-slate-800">
              {[
                ["overview", "Overview"],
                ["chat", `Chat${(detail?.transcript || []).length ? ` (${detail.transcript.length})` : ""}`],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setCaseTab(key)}
                  aria-current={caseTab === key ? "page" : undefined}
                  className={`relative px-4 py-2 text-sm transition-colors rounded-t-md focus:outline-none focus-visible:ring-2 focus-visible:ring-cyan-600 ${
                    caseTab === key ? "text-slate-100" : "text-slate-500 hover:text-slate-300"
                  }`}
                >
                  {label}
                  {caseTab === key && (
                    <span className="absolute left-3 right-3 -bottom-px h-0.5 bg-cyan-600 rounded-full" />
                  )}
                </button>
              ))}
              <span className="ml-auto pr-1 text-2xs text-slate-600 font-mono truncate">
                {selected.reference_code}
              </span>
            </div>
          )}

          {/* ── One case ──────────────────────────────────────────────────── */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/40">
            {!selected && (
              <div className="p-6 text-slate-500 text-sm">
                Pick a case to see the conversation and who you are talking to.
              </div>
            )}

            {selected && (
              <div className="divide-y divide-slate-800">
                {/* Who */}
                <div className="p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="text-lg font-semibold text-slate-100">
                        {identity?.name || selected.customer_external_id}
                      </div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        <span className="font-mono">{selected.reference_code}</span>
                        {" · "}
                        {selected.customer_external_id}
                        {identity?.country ? ` · ${identity.country}` : ""}
                      </div>
                      {(identity?.phone || identity?.email) && (
                        <div className="text-xs text-slate-500 mt-1">
                          {[identity.phone, identity.email].filter(Boolean).join("  ·  ")}
                        </div>
                      )}
                    </div>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-xs shrink-0 ${
                        STATUS_STYLES[selected.status] || STATUS_STYLES.CANCELLED
                      }`}
                    >
                      {selected.status}
                    </span>
                  </div>

                </div>

                <div className={caseTab === "overview" ? "" : "hidden"}>

                {/* Who the bank is talking to.
                    Four figures were shown before — tenure and three fraud counters — while the
                    account count, risk band and card statuses sat in the payload unused. An agent
                    deciding whether to unblock a card should not have to open another screen to
                    learn the customer holds three of them. */}
                {detail?.context && (
                  <div className="p-4 space-y-3">
                    <div className="text-xs uppercase tracking-wide text-slate-500">Customer</div>
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
                      {[
                        ["Customer since", detail.context.tenure || "—"],
                        ["Accounts", detail.context.account_count ?? "—"],
                        ["Risk band", (detail.context.risk_band || "—").toString().toUpperCase()],
                        ["Open fraud cases", detail.context.fraud?.open_alerts ?? 0],
                        ["Held for checks", detail.context.fraud?.otp_challenged ?? 0],
                        ["Blocked payments", detail.context.fraud?.blocked ?? 0],
                        ["Confirmed fraud", detail.context.fraud?.confirmed_fraud ?? 0],
                        ["On watchlist", detail.context.is_flagged ? "Yes" : "No"],
                      ].map(([label, value]) => (
                        <div key={label} className="rounded border border-slate-800 bg-slate-900/60 p-2">
                          <div className="text-slate-500">{label}</div>
                          <div className="text-slate-200 mt-0.5 tabular-nums">{value}</div>
                        </div>
                      ))}
                    </div>

                    {Array.isArray(detail?.context?.cards) && detail.context.cards.length > 0 && (
                      <div className="rounded-lg border border-slate-800 bg-slate-900/40 divide-y divide-slate-800">
                        {detail.context.cards.map((c, i) => {
                          const blocked = String(c.status || "").toUpperCase() !== "ACTIVE";
                          return (
                            <div key={i} className="flex items-center justify-between gap-3 px-3 py-2 text-xs">
                              <span className="text-slate-300">
                                {c.masked}
                                {c.label ? <span className="text-slate-600"> · {c.label}</span> : null}
                              </span>
                              {/* Status as a chip, not a word in a sentence: a blocked card is
                                  the thing an agent is most often looking for here. */}
                              <span
                                className={`rounded-full px-2 py-0.5 border text-2xs shrink-0 ${
                                  blocked
                                    ? "bg-amber-500/15 text-amber-700 border-amber-500/30"
                                    : "bg-emerald-500/15 text-emerald-700 border-emerald-500/30"
                                }`}
                              >
                                {c.status}
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                {/* The payment this case is about.
                    Two shapes reach here and both have to render. A case the fraud engine
                    raised itself puts the decision and score on `transaction`; one a customer
                    reported puts them under `fraud_check`, alongside the device, channel and
                    thresholds an analyst needs to judge it. Reading only the first shape is why
                    a customer-reported case arrived with a conversation and no payment at all —
                    the analyst's first move was to go and ask, which is the work this removes. */}
                {/* A case with no payment attached. Rendering nothing here is what made the
                    screen look broken: the analyst sees a case, no payment, and no clue whether
                    the data is missing or the case simply has none. Cases raised before the
                    snapshot existed are the common instance, and they will age out — but a
                    customer who asked for the fraud team without naming a payment is a
                    permanent, legitimate version of the same thing. */}
                {!detail?.context?.transaction && detail?.queue === "fraud" && (
                  <div className="p-4">
                    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-3 text-xs text-slate-500">
                      No payment is attached to this case. Either the customer raised it without
                      naming one, or it predates the transaction snapshot &mdash; the
                      conversation below is what there is.
                    </div>
                  </div>
                )}
                {detail?.context?.transaction && (() => {
                  const tx = detail.context.transaction;
                  const fc = detail.context.fraud_check || {};
                  const decision = fc.decision || tx.decision || "REPORTED";
                  const score = fc.score ?? tx.risk_score;
                  const reasons = fc.reasons || tx.reasons || [];
                  const byCustomer = detail.context.trigger === "customer_reported_fraud";
                  const when = tx.at || tx.timestamp;
                  const alert = detail.context.alert || {};
                  const cells = [
                    ["Amount", [tx.amount, tx.currency].filter(Boolean).join(" ") || "—"],
                    ["Merchant", tx.merchant || tx.merchant_category || "—"],
                    // Score and confidence sit together on purpose: 0.428 at LOW confidence and
                    // 0.428 at HIGH are different findings, and reading the number without the
                    // second is how a shaky signal gets treated as settled.
                    ["Risk score", score == null ? "—" : Number(score).toFixed(3)],
                    ["Confidence", fc.confidence || tx.confidence || "—"],
                    ["Decision", decision],
                    // What tripped it — the rule or model that raised the alert, as distinct
                    // from the reasons listed below, which explain the score.
                    ["Alert type", (alert.type || "—").toString().replace(/_/g, " ")],
                    ["When", when ? new Date(when).toLocaleString() : "—"],
                    ["Channel", tx.channel || "—"],
                    ["Where", [tx.city, tx.country].filter(Boolean).join(", ") || "—"],
                    ["Device", tx.device_id || "—"],
                    ["Transaction", tx.id || "—"],
                  ];
                  return (
                    <div className="p-4">
                      <div className="flex flex-wrap items-center gap-2 mb-2">
                        <span className="text-xs uppercase tracking-wide text-slate-500">
                          {byCustomer ? "Payment the customer disputes" : "Stopped payment"}
                        </span>
                        <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-xs text-rose-700">
                          {decision}
                        </span>
                        {(detail.context.alert || {}).severity && (
                          <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-xs text-amber-700">
                            {detail.context.alert.severity}
                          </span>
                        )}
                        {/* Who raised it changes how the analyst weighs it: the account holder
                            saying "not me" is stronger evidence than any score. */}
                        <span className="text-xs text-slate-500">
                          {byCustomer
                            ? "reported by the account holder"
                            : detail.context.trigger === "automatic_fraud_block"
                              ? "raised automatically — the customer did not report this"
                              : ""}
                        </span>
                      </div>
                      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
                        {cells.map(([label, value]) => (
                          <div key={label} className="rounded border border-slate-800 bg-slate-900/60 p-2">
                            <div className="text-slate-500">{label}</div>
                            <div className="text-slate-200 mt-0.5 break-all">{value}</div>
                          </div>
                        ))}
                      </div>
                      {reasons.length > 0 && (
                        <div className="mt-2">
                          <div className="text-xs text-slate-500 mb-1">Why it was flagged</div>
                          <ul className="text-xs text-slate-400 list-disc list-inside">
                            {reasons.slice(0, 6).map((r, i) => (
                              <li key={i}>{typeof r === "string" ? r : JSON.stringify(r)}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                      {/* The thresholds in force when it was scored. Without them a score of
                          0.278 means nothing — the analyst cannot tell a near miss from a
                          landslide, and the numbers move as the policy is tuned. */}
                      {(fc.block_threshold != null || fc.otp_threshold != null) && (
                        <div className="mt-2 text-2xs text-slate-500">
                          thresholds at the time — OTP {fc.otp_threshold ?? "—"}, block{" "}
                          {fc.block_threshold ?? "—"}
                          {fc.model_version ? ` · model ${fc.model_version}` : ""}
                        </div>
                      )}
                    </div>
                  );
                })()}

                </div>{/* end Overview */}

                <div className={caseTab === "chat" ? "" : "hidden"}>

                {/* What was said */}
                <div className="p-4">
                  <div className="text-xs uppercase tracking-wide text-slate-500 mb-2">
                    Conversation
                  </div>
                  {/* Opens on the newest message, not the oldest.
                      A long-running customer had 185 turns, so the pane opened on "hello" from
                      weeks earlier and the agent scrolled to find out what was actually being
                      asked. Every chat client in the world opens at the bottom; this one now
                      does too, and follows new replies as they arrive. */}
                  <div ref={transcriptRef} className="max-h-80 overflow-y-auto space-y-2 pr-1">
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
                        <div className="text-2xs uppercase tracking-wide text-slate-500 mb-1">
                          {/* Three roles. An agent's own message showing as "Assistant" made it look
                              like the bot had answered. */}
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

                {/* Reply */}
                {!isClosed && (
                  <div className="p-4 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs uppercase tracking-wide text-slate-500">
                        Reply to the customer
                      </span>
                      {sentFlash && <span className="text-xs text-emerald-600">Sent</span>}
                    </div>
                    <textarea
                      value={message}
                      onChange={(e) => setMessage(e.target.value)}
                      onKeyDown={(e) => {
                        // Enter sends, Shift+Enter newlines — what every chat does, and an agent
                        // typing to a waiting customer should not reach for the mouse.
                        if (e.key === "Enter" && !e.shiftKey) {
                          e.preventDefault();
                          sendMessage();
                        }
                      }}
                      placeholder="They see this in their app. Enter to send."
                      className="w-full rounded-lg bg-slate-900 border border-slate-600 p-2 text-sm text-slate-100"
                      rows={3}
                    />
                    <div className="flex gap-2 flex-wrap">
                      <button
                        disabled={busy || !message.trim()}
                        onClick={sendMessage}
                        className="rounded-lg bg-rose-500/25 border border-rose-400/50 px-4 py-2 text-sm font-medium text-rose-700 hover:bg-rose-500/40 disabled:opacity-40"
                      >
                        <BusyLabel busy={busy} busyText="Sending…">Send message</BusyLabel>
                      </button>
                      {/* Only offered while nobody holds it. */}
                      {!isTaken && (
                        <button
                          disabled={busy}
                          onClick={() => act("assign", { assigned_to: currentUser || "me" })}
                          className="rounded-lg bg-sky-500/20 border border-sky-500/40 px-3 py-2 text-sm text-sky-700 hover:bg-sky-500/30 disabled:opacity-50"
                        >
                          Take this
                        </button>
                      )}
                      {isTaken && (
                        <span className="self-center text-xs text-slate-400">
                          Held by {selected.assigned_to?.split("@")[0] || "an agent"}
                        </span>
                      )}
                    </div>
                  </div>
                )}

                </div>{/* end Chat */}

                {/* Resolving is not part of either tab: it applies to the case, and an agent who
                    has just read the evidence on Overview should not have to cross to Chat to
                    act on it. It sits under both, separated by a rule. */}
                {/* Close */}
                {!isClosed && (
                  <div className="p-4 space-y-2 border-t border-slate-800 bg-slate-950/40">
                    <span className="text-xs uppercase tracking-wide text-slate-500">Close the case</span>
                    <textarea
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                      placeholder="What did you do for them? Kept on the case for your team and audit — the customer never sees it."
                      className="w-full rounded-lg bg-slate-900 border border-slate-700 p-2 text-sm text-slate-200"
                      rows={2}
                    />
                    <p className="text-xs text-slate-500">
                      Closing hands the conversation back to the assistant, which tells the customer
                      and asks them how it went.
                    </p>
                    <div className="flex gap-2 flex-wrap">
                      <button
                        disabled={busy}
                        onClick={() => act("resolve", { resolution_note: note || null })}
                        className="rounded-lg bg-emerald-500/20 border border-emerald-500/40 px-3 py-2 text-sm text-emerald-700 hover:bg-emerald-500/30 disabled:opacity-50"
                      >
                        Resolve
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => act("resolve", { resolution_note: note || null, cancelled: true })}
                        className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                      >
                        Cancel case
                      </button>
                    </div>
                  </div>
                )}

                {isClosed && (
                  <div className="p-4 text-sm">
                    <div className="text-xs uppercase tracking-wide text-slate-500 mb-1">Outcome</div>
                    <div className="text-slate-300">
                      {selected.resolution_note || detail?.resolution_note || "No note was recorded."}
                    </div>
                    <div className="text-xs text-slate-500 mt-2">
                      {selected.status} · handled by {selected.assigned_to?.split("@")[0] || "—"} ·
                      open for {waitLabel(selected.waiting_minutes)}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
