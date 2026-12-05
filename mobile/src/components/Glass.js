/**
 * The glass primitives every screen builds from.
 *
 * `Screen` paints the backdrop — gradient plus ambient orbs — and everything else is a
 * translucent pane over it. The orbs matter more than they look: blur has nothing to refract
 * over a flat colour, and without them the panes read as flat grey boxes rather than glass.
 *
 * Blur is expensive on Android and `expo-blur` degrades there, so every surface also carries a
 * solid-ish background colour underneath. If the blur does not render, the layout still looks
 * deliberate instead of transparent.
 */
import React from "react";
import { Image, Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { BlurView } from "expo-blur";
import { LinearGradient } from "expo-linear-gradient";
import { palette, radius, shadow, spacing, type } from "../theme";

/** Full-screen backdrop. Wrap every screen in this. */
const LANDSCAPE = require("../../assets/bg-landscape.jpg");

/**
 * art="full"  the teal-and-gold landscape as it is (sign-in, success screens)
 * art="soft"  the same picture washed with white, so cards and text stay crisp (Home)
 */
export function Screen({ children, style, art }) {
  if (art) {
    return (
      <View style={[styles.screen, style]}>
        <Image source={LANDSCAPE} style={StyleSheet.absoluteFill} resizeMode="cover" />
        {art === "soft" ? (
          <LinearGradient pointerEvents="none" style={StyleSheet.absoluteFill}
            colors={["rgba(255,255,255,0.42)", "rgba(255,255,255,0.55)", "rgba(255,255,255,0.62)", "rgba(244,250,250,0.9)"]}
            locations={[0, 0.35, 0.7, 1]} />
        ) : null}
        {children}
      </View>
    );
  }
  return (
    <View style={[styles.screen, style]}>
      <LinearGradient
        colors={[palette.bg0, palette.bg1, palette.bg2]}
        start={{ x: 0, y: 0 }}
        end={{ x: 1, y: 1 }}
        style={StyleSheet.absoluteFill}
      />
      {/* Ambient orbs. Positioned off-canvas so only the falloff shows — a fully visible
          circle reads as a shape, while a bleeding edge reads as light. */}
      <View pointerEvents="none" style={StyleSheet.absoluteFill}>
        {/* Low opacity on purpose: on a white ground these are meant to tint the light, not
            to be seen as shapes. Above ~0.12 they start reading as coloured blobs. */}
        <Orb color={palette.orbTeal} size={380} top={-140} left={-120} opacity={0.22} />
        <Orb color={palette.orbOrange} size={300} top={240} right={-140} opacity={0.16} />
        <Orb color={palette.orbMint} size={340} bottom={-120} left={-90} opacity={0.24} />
        <Orb color={palette.orbTeal} size={220} top={560} left={120} opacity={0.10} />
      </View>
      {children}
    </View>
  );
}

function Orb({ color, size, opacity, ...pos }) {
  return (
    <View
      style={[
        {
          position: "absolute",
          width: size,
          height: size,
          borderRadius: size / 2,
          backgroundColor: color,
          opacity,
        },
        pos,
      ]}
    />
  );
}

/** A pane of glass. The default surface for cards, rows and panels. */
export function GlassCard({ children, style, intensity = 30, strong = false, padded = true }) {
  return (
    <View style={[styles.cardWrap, shadow.card, style]}>
      <BlurView
        intensity={Platform.OS === "android" ? Math.min(intensity, 20) : intensity}
        tint="light"
        style={StyleSheet.absoluteFill}
      />
      <View
        style={[
          StyleSheet.absoluteFill,
          {
            backgroundColor: strong ? palette.glassStrong : palette.glass,
            borderRadius: radius.lg,
          },
        ]}
      />
      {/* On dark glass a bright top edge sells the effect. On white it is invisible, so the
          separation comes from a faint brand hairline inset just inside the white border —
          without it, adjacent panes merge into one sheet. */}
      <View pointerEvents="none" style={styles.hairline} />
      <View style={padded ? styles.cardInner : null}>{children}</View>
    </View>
  );
}

/**
 * The standard frosted pane: real blur, a translucent white body, a bright edge and a soft
 * teal shadow. Every card in the app is one of these.
 */
export function GlassPane({ children, style, intensity = 55, tint = "rgba(255,255,255,0.5)", padded = true }) {
  const flat = StyleSheet.flatten(style) || {};
  const r = flat.borderRadius ?? 24;
  return (
    <View style={[styles.paneShadow, { borderRadius: r }, style]}>
      <View style={[StyleSheet.absoluteFill, { borderRadius: r, overflow: "hidden" }]}>
        <BlurView intensity={Platform.OS === "android" ? 18 : intensity} tint="light" style={StyleSheet.absoluteFill} />
        <View style={[StyleSheet.absoluteFill, { backgroundColor: tint }]} />
      </View>
      <View pointerEvents="none" style={[StyleSheet.absoluteFill, styles.paneEdge, { borderRadius: r }]} />
      <View style={padded ? styles.paneInner : null}>{children}</View>
    </View>
  );
}

/** Frosted background for bottom sheets and pop-ups. Put it first inside the sheet. */
export function GlassSheetBg({ radius: r = 28 }) {
  return (
    <View pointerEvents="none" style={[StyleSheet.absoluteFill, { borderTopLeftRadius: r, borderTopRightRadius: r, overflow: "hidden" }]}>
      <BlurView intensity={Platform.OS === "android" ? 25 : 60} tint="light" style={StyleSheet.absoluteFill} />
      <View style={[StyleSheet.absoluteFill, { backgroundColor: "rgba(247,252,252,0.82)" }]} />
      <View style={[StyleSheet.absoluteFill, { borderTopLeftRadius: r, borderTopRightRadius: r, borderWidth: 1, borderColor: "rgba(255,255,255,0.95)" }]} />
    </View>
  );
}

/** Round frosted icon button (back, close, bell). */
export function GlassIconButton({ icon, onPress, size = 42, color = "#0B1F1E", label, children }) {
  const { Ionicons } = require("@expo/vector-icons");
  return (
    <Pressable onPress={onPress} hitSlop={8} accessibilityLabel={label}
      style={({ pressed }) => [styles.iconBtn, { width: size, height: size, borderRadius: size / 2 }, pressed && { opacity: 0.8 }]}>
      <Ionicons name={icon} size={Math.round(size * 0.48)} color={color} />
      {children}
    </Pressable>
  );
}

/** Section heading above a group of cards. */
export function SectionLabel({ children, style }) {
  return <Text style={[styles.sectionLabel, style]}>{String(children).toUpperCase()}</Text>;
}

/** Primary action. Gradient fill, because a glass button on glass has nothing to stand on. */
export function GlassButton({ title, onPress, disabled, tone = "accent", style, children }) {
  const tones = {
    accent: [palette.accent, palette.accentDeep],
    secondary: [palette.secondary, palette.secondaryDeep],
    danger: ["#E02424", "#B91C1C"],
    neutral: ["rgba(255,255,255,0.92)", "rgba(255,255,255,0.75)"],
  };
  const isNeutral = tone === "neutral";
  return (
    <Pressable
      onPress={onPress}
      disabled={disabled}
      style={({ pressed }) => [
        styles.btnWrap,
        shadow.card,
        { opacity: disabled ? 0.45 : pressed ? 0.85 : 1, transform: [{ scale: pressed ? 0.985 : 1 }] },
        style,
      ]}
    >
      <LinearGradient
        colors={tones[tone] || tones.accent}
        start={{ x: 0, y: 0 }}
        end={{ x: 1, y: 1 }}
        style={StyleSheet.absoluteFill}
      />
      <View style={styles.btnInner}>
        {children || (
          <Text style={[styles.btnText, { color: isNeutral ? palette.accentDeep : palette.onBrand }]}>
            {title}
          </Text>
        )}
      </View>
    </Pressable>
  );
}

/** Small status pill — balances, states, counts. */
export function Pill({ children, tone = "neutral", style }) {
  const tones = {
    neutral: { bg: "rgba(15,43,42,0.06)", fg: palette.textDim },
    accent: { bg: "rgba(0,169,160,0.12)", fg: palette.accentDeep },
    success: { bg: "rgba(14,159,110,0.12)", fg: palette.success },
    warning: { bg: "rgba(245,130,32,0.14)", fg: palette.secondaryDeep },
    danger: { bg: "rgba(224,36,36,0.10)", fg: palette.danger },
  };
  const t = tones[tone] || tones.neutral;
  return (
    <View style={[styles.pill, { backgroundColor: t.bg }, style]}>
      <Text style={[styles.pillText, { color: t.fg }]}>{children}</Text>
    </View>
  );
}

/** Text input dressed as an inset pane. */
export function GlassField({ style, ...props }) {
  const { TextInput } = require("react-native");
  return (
    <View style={[styles.fieldWrap, style]}>
      <TextInput
        placeholderTextColor={palette.textFaint}
        style={styles.field}
        {...props}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: palette.bg0 },
  paneShadow: {
    marginBottom: 14,
    shadowColor: "#00585A", shadowOpacity: 0.09, shadowRadius: 20, shadowOffset: { width: 0, height: 10 }, elevation: 3,
  },
  paneEdge: { borderWidth: 1.2, borderColor: "rgba(255,255,255,0.95)" },
  paneInner: { padding: 18 },
  iconBtn: {
    alignItems: "center", justifyContent: "center", backgroundColor: "rgba(255,255,255,0.72)",
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: "#00585A", shadowOpacity: 0.08, shadowRadius: 10, shadowOffset: { width: 0, height: 4 },
  },
  cardWrap: {
    borderRadius: radius.lg,
    overflow: "hidden",
    borderWidth: 1,
    borderColor: palette.glassBorder,
  },
  cardInner: { padding: spacing.md },
  hairline: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    borderRadius: radius.lg,
    borderWidth: 1,
    borderColor: palette.hairline,
  },
  sectionLabel: {
    ...type.micro,
    color: palette.textFaint,
    marginBottom: spacing.sm,
    marginLeft: 4,
  },
  btnWrap: {
    borderRadius: radius.pill,
    overflow: "hidden",
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.65)",
  },
  btnInner: { paddingVertical: 15, paddingHorizontal: 24, alignItems: "center" },
  btnText: { ...type.heading, letterSpacing: 0.2 },
  pill: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: radius.pill,
    alignSelf: "flex-start",
  },
  pillText: { ...type.caption },
  fieldWrap: {
    borderRadius: radius.md,
    backgroundColor: "rgba(15,43,42,0.04)",
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.18)",
    paddingHorizontal: spacing.md,
  },
  field: { ...type.body, color: palette.text, paddingVertical: 14 },
});

export default { Screen, GlassCard, GlassPane, GlassSheetBg, GlassIconButton, GlassButton, GlassField, Pill, SectionLabel };
