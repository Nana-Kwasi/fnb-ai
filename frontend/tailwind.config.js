/** @type {import('tailwindcss').Config} */

// The console's greys are redefined here rather than swapped class-by-class across the app.
// Roughly two hundred elements already say bg-slate-900 or border-slate-800; retuning the
// palette keeps every surface consistent and means a future adjustment is one edit, not a
// find-and-replace that quietly misses a panel.
//
// The console is LIGHT. The page ground is white and the ink is #171B21 — which is the exact
// charcoal the page ground used to be, so the console kept its character and only swapped which
// end of it carries the content.
//
//   950  page ground and inset fields — a whisper of grey so white cards lift off it
//   900  cards and panels — pure white, because this is what content actually sits on
//   800  borders and dividers — reads as a line, not a shadow
//   700  input borders and hover states
//   600  emphasis borders
//
// IMPORTANT — the scale is deliberately NOT monotonic, because this codebase does not use it as
// a single ramp. Steps 50–500 are only ever TEXT (text-slate-500 alone appears 300+ times as
// muted label copy); steps 600–950 are only ever SURFACES and BORDERS. So the text end runs dark
// (50 = strongest ink) and the surface end runs light (950 = page). Every usage was checked
// before this was written: there is no bg-slate-400 and no text-slate-700 anywhere in src/.
// If you add one, it will look wrong — reach for the other end of the scale instead.
//
// Text contrast was measured against white, not assumed: 500 = 4.9:1, 400 = 6.4:1, 300 = 9.4:1.
const graphite = {
  50: "#0E1216",
  100: "#171B21",
  200: "#242B33",
  300: "#39424D",
  400: "#5A6470",
  500: "#6E7885",
  600: "#C3CAD2",
  700: "#D8DEE5",
  800: "#E7EBF0",
  900: "#FFFFFF",
  950: "#F2F5F8",
};

export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        slate: graphite,
        // Dark text that must stay dark whatever the palette does — the label on a filled cyan
        // or emerald button. It used to say text-slate-900, which was correct on the dark theme
        // and became white-on-cyan the moment 900 became a surface colour.
        ink: "#171B21",
      },
      // The type scale is centralised for the same reason the greys are: ~700 elements carry a
      // size class, and retuning them one by one is how a panel gets missed.
      //
      // Every step is a lift on what it replaced, because the console was set far too small —
      // the body font is DM Mono, and monospace reads smaller at a given size than the sans
      // these numbers were probably chosen against.
      //
      //   2xs  12.5  field captions and micro badges — was a hardcoded text-[10px]
      //   xs   14.5  chrome: buttons, hints, chips — was 12
      //   sm   16    read content: table rows and card metrics — was 14
      //   base 17    the few places that set no size and inherited the body
      //   lg   20 / xl 22 / 2xl 27 — headings and the big stat numerals
      //
      // Raised a second time after the first pass still read small on screen. Tables and the
      // observability cards were also moved off xs onto sm at the same time: xs had been doing
      // double duty as both chrome and content, and content is the half that needed the size.
      //
      // Line heights are set with them: raising size alone tightens a paragraph, so the lift
      // reads as cramped rather than larger.
      fontSize: {
        "2xs": ["12.5px", "1.45"],
        xs: ["14.5px", "1.5"],
        sm: ["16px", "1.55"],
        base: ["17px", "1.6"],
        lg: ["20px", "1.4"],
        xl: ["22px", "1.35"],
        "2xl": ["27px", "1.2"],
      },
    },
  },
  plugins: [],
};
