function Header({ email, bankLabel, onLogout }) {
  return (
    <div className="border-b border-slate-800/70 bg-gradient-to-br from-[#F7F9FB] via-[#EEF3F8] to-[#E6EDF5] px-10 py-7 flex items-center justify-between gap-4">
      <div>
        <div className="flex items-center gap-3 mb-1.5">
          <div className="w-2.5 h-2.5 rounded-full bg-cyan-300 shadow-[0_0_12px] shadow-cyan-300/60 animate-pulse" />
          <span className="text-slate-400 text-2xs tracking-[0.24em] uppercase">Admin Console</span>
        </div>
        <h1 className="m-0 text-2xl font-bold tracking-tight text-slate-100">TIGER EYE</h1>
        <p className="mt-1 text-slate-400 text-sm">
          {bankLabel ? (
            <>
              <span className="text-cyan-700/90">{bankLabel}</span>
            </>
          ) : (
            <>First National Bank Ghana — fraud and customer care.</>
          )}
        </p>
      </div>
      <div className="flex flex-col items-end gap-2 text-right">
        {email && <span className="text-xs text-slate-400">{email}</span>}
        {onLogout && (
          <button
            type="button"
            onClick={onLogout}
            className="px-3 py-1.5 rounded border border-slate-600 text-2xs uppercase tracking-wider text-slate-200 hover:bg-slate-800/80"
          >
            Log out
          </button>
        )}
      </div>
    </div>
  );
}

// Documents the care assistant is allowed to answer from. Everything here feeds the same
// retrieval step: a customer question is compared against these by meaning, and the closest
// passage — if any is genuinely close — is used to ground the reply.


export default Header;
