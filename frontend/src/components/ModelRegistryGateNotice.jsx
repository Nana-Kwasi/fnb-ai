function ModelRegistryGateNotice({ title, body, onOpenRegistry }) {
  return (
    <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-6 max-w-xl">
      <p className="text-sm font-semibold text-amber-700 mb-2">{title}</p>
      <p className="text-xs text-slate-400 mb-4">{body}</p>
      {typeof onOpenRegistry === "function" && (
        <button
          type="button"
          onClick={onOpenRegistry}
          className="px-4 py-2 rounded-lg border border-cyan-600/70 text-cyan-700 text-xs uppercase tracking-wider hover:bg-cyan-500/5"
        >
          Open model registry
        </button>
      )}
    </div>
  );
}


export default ModelRegistryGateNotice;
