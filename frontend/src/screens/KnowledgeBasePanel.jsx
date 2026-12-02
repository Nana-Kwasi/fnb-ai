import { useState, useEffect, useRef } from "react";
import { BusyLabel } from "../components/Spinner";
import { API_BASE } from "../config";

const KB_ACCEPTED = ".pdf,.docx,.txt,.md,.csv";


function KnowledgeBasePanel({ adminFetch, platformTenantId, activeBankName }) {
  const [docs, setDocs] = useState([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [notice, setNotice] = useState(null);
  const [file, setFile] = useState(null);
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef(null);

  async function load() {
    if (!platformTenantId) return;
    setLoading(true);
    setErr(null);
    try {
      const r = await adminFetch(
        `${API_BASE}/api/v1/admin/knowledge?tenant_id=${encodeURIComponent(platformTenantId)}`
      );
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Could not load documents");
      setDocs(Array.isArray(d) ? d : []);
    } catch (e) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platformTenantId]);

  async function upload(e) {
    e?.preventDefault?.();
    if (!file || !platformTenantId) return;
    setBusy(true);
    setErr(null);
    setNotice(null);
    try {
      const body = new FormData();
      body.append("file", file);
      const qs = new URLSearchParams({ tenant_id: platformTenantId });
      if (category.trim()) qs.set("category", category.trim());
      const r = await adminFetch(`${API_BASE}/api/v1/admin/knowledge/upload?${qs}`, {
        method: "POST",
        body,
      });
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Upload failed");
      setNotice(
        d.chunks_replaced
          ? `Replaced “${d.document_name}” — ${d.chunks_created} passages now searchable.`
          : `Added “${d.document_name}” — ${d.chunks_created} passages now searchable.`
      );
      // The encoder is optional; without it a document stores but can never be retrieved,
      // which is worth saying out loud rather than showing a success message that isn't true.
      if (d.embedded === false) {
        setErr("Stored, but the search index is unavailable — this document cannot be found by customers yet. Re-upload once it is back.");
      }
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      setCategory("");
      load();
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(documentName) {
    if (!platformTenantId) return;
    if (!window.confirm(`Remove “${documentName}”? Customers will stop getting answers from it.`)) return;
    setErr(null);
    setNotice(null);
    try {
      const qs = new URLSearchParams({ tenant_id: platformTenantId, document_name: documentName });
      const r = await adminFetch(`${API_BASE}/api/v1/admin/knowledge?${qs}`, { method: "DELETE" });
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Could not remove");
      setNotice(`Removed “${documentName}”.`);
      load();
    } catch (e) {
      setErr(e.message);
    }
  }

  function onDrop(e) {
    e.preventDefault();
    setDragging(false);
    const f = e.dataTransfer?.files?.[0];
    if (f) setFile(f);
  }

  const totalPassages = docs.reduce((n, d) => n + (d.chunks || 0), 0);

  if (!platformTenantId) {
    return (
      <div className="max-w-3xl space-y-4">
        <p className="text-slate-400 text-2xs tracking-wider uppercase">Knowledge base</p>
        <p className="text-sm text-slate-400">
          Select a bank first — documents are stored per bank, and each bank's assistant only
          ever reads its own.
        </p>
      </div>
    );
  }

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <p className="text-slate-400 text-2xs tracking-wider uppercase">Knowledge base</p>
        <p className="mt-2 text-sm text-slate-300">
          Documents the assistant can answer {activeBankName ? `${activeBankName}'s` : "this bank's"} customers from.
          A question is matched against these by meaning — so “are you open Saturday?” finds the
          opening-hours paragraph without anyone writing that phrase down.
        </p>
        <p className="mt-1 text-xs text-slate-500">
          If nothing here is actually about the question, nothing is used. A wrong paragraph is
          worse than none.
        </p>
      </div>

      {err && <p className="text-rose-600 text-sm">{err}</p>}
      {notice && <p className="text-emerald-600 text-sm">{notice}</p>}

      <form onSubmit={upload} className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 space-y-3">
        <div
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
          onClick={() => fileRef.current?.click()}
          className={`cursor-pointer rounded-lg border-2 border-dashed px-4 py-8 text-center transition ${
            dragging ? "border-emerald-500 bg-emerald-500/5" : "border-slate-700 hover:border-slate-600"
          }`}
        >
          <p className="text-sm text-slate-200">
            {file ? file.name : "Drop a document here, or click to choose"}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            PDF, Word, text, Markdown or CSV — up to 10MB
          </p>
        </div>
        <input
          ref={fileRef}
          type="file"
          accept={KB_ACCEPTED}
          className="hidden"
          onChange={(e) => setFile(e.target.files?.[0] || null)}
        />
        <input
          value={category}
          onChange={(e) => setCategory(e.target.value)}
          placeholder="Label (optional) — e.g. fees, cards, accounts"
          className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
        />
        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={!file || busy}
            className="rounded bg-emerald-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-40"
          >
            <BusyLabel busy={busy} busyText="Reading document…">Add to knowledge base</BusyLabel>
          </button>
          <p className="text-xs text-slate-500">
            Uploading a file with the same name replaces the old version.
          </p>
        </div>
      </form>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50">
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
          <p className="text-sm text-slate-200">
            {docs.length} document{docs.length === 1 ? "" : "s"}
            {totalPassages > 0 && (
              <span className="text-slate-500"> · {totalPassages} searchable passages</span>
            )}
          </p>
          <button onClick={load} className="text-xs text-slate-400 hover:text-slate-200">
            Refresh
          </button>
        </div>

        {loading && <p className="px-4 py-6 text-sm text-slate-400">Loading…</p>}

        {!loading && docs.length === 0 && (
          <div className="px-4 py-8 text-center">
            <p className="text-sm text-slate-300">Nothing uploaded yet.</p>
            <p className="mt-1 text-xs text-slate-500">
              Until a document is added, the assistant answers only from its built-in banking
              topics. Add a tariff sheet or policy and it will start quoting this bank's own wording.
            </p>
          </div>
        )}

        {!loading && docs.length > 0 && (
          <table className="w-full text-left text-sm">
            <thead className="text-slate-500">
              <tr>
                <th className="px-4 py-2 font-normal">Document</th>
                <th className="px-4 py-2 font-normal">Label</th>
                <th className="px-4 py-2 font-normal tabular-nums">Passages</th>
                <th className="px-4 py-2" />
              </tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.document_name} className="border-t border-slate-800">
                  <td className="px-4 py-2 text-slate-200">{d.document_name}</td>
                  <td className="px-4 py-2 text-slate-400">{d.category || "—"}</td>
                  <td className="px-4 py-2 text-slate-400 tabular-nums">{d.chunks}</td>
                  <td className="px-4 py-2 text-right">
                    <button
                      onClick={() => remove(d.document_name)}
                      className="text-rose-600 hover:text-rose-600"
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <p className="text-xs text-slate-500">
        Scanned PDFs cannot be read — they are pictures of text. Convert them, or upload the
        original document instead.
      </p>
    </div>
  );
}


export default KnowledgeBasePanel;
