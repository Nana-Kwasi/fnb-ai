/**
 * The one spinner.
 *
 * Before this, twenty-one buttons signalled work by swapping their own label — "Creating…",
 * "Running...", "Loading…" — with no shared component, three different ellipsis characters, and
 * nothing moving on screen. A frozen label is indistinguishable from a frozen page, which is
 * why people click twice.
 *
 * Two decisions worth keeping:
 *
 * `currentColor`, not a fixed colour. These sit on white-on-cyan buttons, on dark-on-amber
 * ones, and on plain text links; inheriting the text colour means one component works on all
 * of them and cannot go invisible when a button's palette changes.
 *
 * The track is drawn at 25% opacity with the head at full, so the rotation actually reads.
 * A uniform ring spinning is a ring; only the contrast between head and tail shows motion.
 */

const SIZES = {
  xs: "h-3 w-3",
  sm: "h-3.5 w-3.5",
  md: "h-4 w-4",
  lg: "h-5 w-5",
};

export function Spinner({ size = "sm", className = "" }) {
  return (
    <svg
      className={`${SIZES[size] || SIZES.sm} animate-spin shrink-0 ${className}`}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      focusable="false"
    >
      {/* Track */}
      <circle
        cx="12"
        cy="12"
        r="9.5"
        stroke="currentColor"
        strokeWidth="2.5"
        opacity="0.25"
      />
      {/* Head — a quarter arc, rounded so it reads as a moving comet rather than a gap */}
      <path
        d="M12 2.5a9.5 9.5 0 0 1 9.5 9.5"
        stroke="currentColor"
        strokeWidth="2.5"
        strokeLinecap="round"
      />
    </svg>
  );
}

/**
 * A button's label that becomes a spinner plus busy text while work is in flight.
 *
 *   <BusyLabel busy={saving} busyText="Saving…">Save</BusyLabel>
 *
 * `aria-live="polite"` and the `role="status"` wrapper mean a screen reader announces the
 * change; a purely visual spinner tells a sighted user the page is alive and tells everyone
 * else nothing.
 */
export function BusyLabel({ busy, busyText, children }) {
  if (!busy) return children;
  return (
    <span className="inline-flex items-center gap-2" role="status" aria-live="polite">
      <Spinner />
      <span>{busyText}</span>
    </span>
  );
}

/**
 * Block-level spinner for a panel that is still loading its first payload, where a button-sized
 * one would be lost. Takes the space the content will take, so the layout does not jump.
 */
export function LoadingBlock({ label = "Loading…", className = "" }) {
  return (
    <div
      className={`flex items-center justify-center gap-3 py-10 text-slate-500 ${className}`}
      role="status"
      aria-live="polite"
    >
      <Spinner size="lg" />
      <span className="text-sm">{label}</span>
    </div>
  );
}

export default Spinner;
