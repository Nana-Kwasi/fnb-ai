/**
 * One place for the app's visual language.
 *
 * LIGHT glassmorphism on First National Bank's palette: a white ground, frosted white panes,
 * and the brand teal and orange doing all the colour work.
 *
 * ── The brand hexes are an assumption, and this is the one place to correct them ──
 * Nothing in the platform stores the bank's brand colours — `tenant_banks` carries a logo path
 * and nothing else — so these are FNB's publicly used teal and orange. If the bank supplies an
 * exact brand sheet, change the four constants below and the whole app follows; no screen
 * hardcodes a colour.
 *
 * Light glass is harder than dark glass and fails differently. Dark glass hides a multitude of
 * sins because everything tends toward black; white-on-white has almost no contrast to work
 * with, so three things carry the effect:
 *
 *   1. The ground is not pure white — it is a whisper of teal, so a white pane above it reads
 *      as lighter than its surroundings rather than identical to them.
 *   2. Panes are white at ~70% with a *white* border at higher opacity. The border is what
 *      separates one pane from the next; without it they merge into a single sheet.
 *   3. Shadows are tinted with the brand teal rather than black. A neutral grey shadow on a
 *      light UI looks like dirt; a tinted one reads as depth.
 */

// ── First National Bank brand ────────────────────────────────────────────────────────
const FNB_TEAL = "#00A9AC";        // primary
const FNB_TEAL_DEEP = "#007D77";   // pressed states, text on light teal
const FNB_ORANGE = "#FA9D1E";      // secondary / calls to action
const FNB_ORANGE_DEEP = "#E2860A";

export const brand = { teal: FNB_TEAL, tealDeep: FNB_TEAL_DEEP, orange: FNB_ORANGE, orangeDeep: FNB_ORANGE_DEEP };

export const palette = {
  // Ground, lightest to slightly tinted. Runs top-left to bottom-right.
  bg0: "#FFFFFF",
  bg1: "#F5FBFA",
  bg2: "#EDF6F6",

  // Ambient orbs — brand colours, very low opacity. They give the blur something to refract;
  // on a flat white ground frosted glass is invisible.
  orbTeal: FNB_TEAL,
  orbOrange: FNB_ORANGE,
  orbMint: "#7FD8D2",

  // Glass panes.
  glass: "rgba(255,255,255,0.68)",
  glassStrong: "rgba(255,255,255,0.85)",
  glassBorder: "rgba(255,255,255,0.90)",
  glassBorderStrong: "rgba(255,255,255,1)",
  // A hairline of brand colour under the white border, so panes have an edge against the
  // tinted ground rather than dissolving into it.
  hairline: "rgba(0,169,160,0.14)",

  // Text. Charcoal with a green cast so it sits with the brand rather than against it.
  text: "#0F2B2A",
  textDim: "#4A6B69",
  textFaint: "#8AA5A3",

  // Accents.
  accent: FNB_TEAL,
  accentDeep: FNB_TEAL_DEEP,
  secondary: FNB_ORANGE,
  secondaryDeep: FNB_ORANGE_DEEP,
  success: "#0E9F6E",
  warning: FNB_ORANGE,
  danger: "#E02424",
  // Label colour for text sitting on a filled teal or orange button.
  onBrand: "#FFFFFF",
  ink: "#FFFFFF",
};

export const radius = { sm: 12, md: 18, lg: 24, xl: 32, pill: 999 };
export const spacing = { xs: 6, sm: 10, md: 16, lg: 22, xl: 30 };

export const type = {
  // Generous sizes: a banking app read one-handed, often outdoors.
  display: { fontSize: 34, fontWeight: "700", letterSpacing: -0.5 },
  title: { fontSize: 22, fontWeight: "700", letterSpacing: -0.3 },
  heading: { fontSize: 17, fontWeight: "600" },
  body: { fontSize: 15, fontWeight: "500" },
  label: { fontSize: 13, fontWeight: "600", letterSpacing: 0.3 },
  caption: { fontSize: 12, fontWeight: "500" },
  micro: { fontSize: 11, fontWeight: "600", letterSpacing: 0.6 },
};

/** Teal-tinted shadows. Black shadows on a light UI read as grime, not elevation. */
export const shadow = {
  card: {
    shadowColor: FNB_TEAL_DEEP,
    shadowOpacity: 0.10,
    shadowRadius: 18,
    shadowOffset: { width: 0, height: 8 },
    elevation: 4,
  },
  float: {
    shadowColor: FNB_TEAL_DEEP,
    shadowOpacity: 0.18,
    shadowRadius: 28,
    shadowOffset: { width: 0, height: 14 },
    elevation: 12,
  },
};

// How far the floating tab bar sits above the bottom edge, and therefore how much bottom
// padding every scroll view needs so its last row is not hidden behind the bar.
export const TAB_BAR_LIFT = 22;
export const TAB_BAR_HEIGHT = 66;
export const SCROLL_BOTTOM_INSET = TAB_BAR_LIFT + TAB_BAR_HEIGHT + 24;

export default { brand, palette, radius, spacing, type, shadow };
