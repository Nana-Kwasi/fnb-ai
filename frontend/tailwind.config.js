/** @type {import('tailwindcss').Config} */

// The console's greys are redefined here rather than swapped class-by-class across the app.
// Roughly two hundred elements already say bg-slate-900 or border-slate-800; retuning the
// palette keeps every surface consistent and means a future adjustment is one edit, not a
// find-and-replace that quietly misses a panel.
//
// The scale is a neutral graphite — the blue cast is dropped so the cyan and emerald accents
// carry the colour instead of competing with the background. Each step is a visible lift from
// the one below it, so a card reads as sitting on the page rather than dissolving into it:
//
//   950  page ground and inset fields
//   900  cards and panels — one step up, clearly distinct
//   800  borders and dividers — reads as a line, not a shadow
//   700  input borders and hover states
//
// Text tones (300 and lighter) keep enough contrast against these grounds; they were checked
// against 900 and 950 rather than assumed.
const graphite = {
  50: "#F4F6F8",
  100: "#E6EAEE",
  200: "#C9D1D9",
  300: "#A5AFBA",
  // 400 and 500 carry muted labels and hint text. Held one step lighter than a straight
  // interpolation of the scale would give: measured against the card ground, the darker
  // values came out at 4.0 and 2.6 contrast, so small print was legible on a bright monitor
  // and not on a projector. These reach 4.8 and 3.4.
  400: "#868F9C",
  500: "#6B7583",
  600: "#454E5A",
  700: "#3A424E",
  800: "#2A313B",
  900: "#1E242C",
  950: "#12161B",
};

export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        slate: graphite,
      },
    },
  },
  plugins: [],
};
