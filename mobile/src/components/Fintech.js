/**
 * The app's design language, after the references the bank chose: a saturated hero card with
 * soft light falling across it, a solid white call to action beside a frosted one, small
 * glass badges over big tight headlines, soft icon tiles, and a glowing primary button.
 *
 * The references are indigo. Everything here is First National Bank teal, with the orange
 * kept for the moments that need to stand out (a notification dot, "Schedule").
 */
import React from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { brand, palette } from "../theme";

export const fx = {
  heroFrom: "#0FBFB5",
  heroTo: "#006F6A",
  ink: "#0B1F1E",
  inkSoft: "#5C7472",
  line: "rgba(0,125,119,0.12)",
  tile: "rgba(255,255,255,0.92)",
};

/** Big teal card with light streaks, as in "Change the way you money". */
export function HeroCard({ children, style }) {
  return (
    <View style={[s.heroWrap, style]}>
      <LinearGradient
        colors={[fx.heroFrom, brand.teal, fx.heroTo]}
        start={{ x: 0, y: 0 }}
        end={{ x: 1, y: 1 }}
        style={StyleSheet.absoluteFill}
      />
      {/* Soft diagonal light. Two translucent bands read as the frosted streaks in the
          reference without an image asset. */}
      <View pointerEvents="none" style={[s.streak, { left: -40, top: -60, transform: [{ rotate: "28deg" }] }]} />
      <View pointerEvents="none" style={[s.streak, s.streakThin, { right: -30, top: -40, transform: [{ rotate: "28deg" }] }]} />
      <View pointerEvents="none" style={s.heroEdge} />
      <View style={s.heroBody}>{children}</View>
    </View>
  );
}

export function HeroTitle({ children, style }) {
  return <Text style={[s.heroTitle, style]}>{children}</Text>;
}

export function HeroText({ children, style }) {
  return <Text style={[s.heroText, style]}>{children}</Text>;
}

/** Solid white pill on the hero ("Get Started"). */
export function HeroButton({ label, onPress, icon }) {
  return (
    <Pressable onPress={onPress} style={({ pressed }) => [s.heroBtn, pressed && s.pressed]}>
      {icon ? <Ionicons name={icon} size={18} color={fx.ink} style={{ marginRight: 8 }} /> : null}
      <Text style={s.heroBtnText}>{label}</Text>
    </Pressable>
  );
}

/** Frosted pill on the hero ("Developer Docs"). */
export function HeroGlassButton({ label, onPress, icon }) {
  return (
    <Pressable onPress={onPress} style={({ pressed }) => [s.heroGlass, pressed && s.pressed]}>
      {icon ? <Ionicons name={icon} size={18} color="#FFFFFF" style={{ marginRight: 8 }} /> : null}
      <Text style={s.heroGlassText}>{label}</Text>
    </Pressable>
  );
}

/** Small glass chip with an icon ("How it works", "Integrations"). */
export function Badge({ icon, label, style }) {
  return (
    <View style={[s.badge, style]}>
      {icon ? <Ionicons name={icon} size={14} color={fx.ink} style={{ marginRight: 6 }} /> : null}
      <Text style={s.badgeText}>{label}</Text>
    </View>
  );
}

/** Big, tight section headline. */
export function Headline({ children, style, center }) {
  return <Text style={[s.headline, center && { textAlign: "center" }, style]}>{children}</Text>;
}

export function Lede({ children, style, center }) {
  return <Text style={[s.lede, center && { textAlign: "center" }, style]}>{children}</Text>;
}

/** Soft rounded-square icon tile. */
export function IconTile({ icon, size = 48, color = brand.tealDeep, style }) {
  return (
    <View style={[s.tile, { width: size, height: size, borderRadius: size * 0.3 }, style]}>
      <Ionicons name={icon} size={Math.round(size * 0.44)} color={color} />
    </View>
  );
}

/** Icon tile + title + text, as in "Create a Link". */
export function FeatureRow({ icon, title, text, onPress, accent }) {
  const body = (
    <View style={s.feature}>
      <IconTile icon={icon} />
      <View style={{ marginTop: 12 }}>
        <Text style={[s.featureTitle, accent && { color: brand.tealDeep }]}>{title}</Text>
        {text ? <Text style={s.featureText}>{text}</Text> : null}
      </View>
    </View>
  );
  return onPress ? <Pressable onPress={onPress}>{body}</Pressable> : body;
}

/** The glowing primary button ("Explore Integrations"). */
export function GlowButton({ label, onPress, disabled, busy, style }) {
  const off = disabled || busy;
  return (
    <Pressable
      onPress={off ? undefined : onPress}
      style={({ pressed }) => [s.glowOuter, off && s.glowOff, pressed && !off && s.pressed, style]}
    >
      <LinearGradient
        colors={off ? ["#9FCFCB", "#8CC2BE"] : [fx.heroFrom, brand.tealDeep]}
        start={{ x: 0, y: 0 }}
        end={{ x: 0, y: 1 }}
        style={s.glowInner}
      >
        <Text style={s.glowText}>{busy ? "Working…" : label}</Text>
      </LinearGradient>
    </Pressable>
  );
}

/** "Enter Amount ........ Step 2 of 3" with a progress bar. */
export function StepProgress({ title, step, total = 3 }) {
  const pct = Math.max(0, Math.min(1, step / total));
  return (
    <View style={s.step}>
      <View style={s.stepRow}>
        <Text style={s.stepTitle}>{title}</Text>
        <Text style={s.stepCount}>Step {step} of {total}</Text>
      </View>
      <View style={s.stepTrack}>
        <LinearGradient
          colors={[fx.heroFrom, brand.tealDeep]}
          start={{ x: 0, y: 0 }}
          end={{ x: 1, y: 0 }}
          style={[s.stepFill, { width: `${pct * 100}%` }]}
        />
      </View>
    </View>
  );
}

export function initialsOf(name, fallback = "FN") {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  return (parts.slice(0, 2).map((p) => p[0]).join("") || fallback).toUpperCase();
}

/** Round initials avatar with a white ring. */
export function Avatar({ name, size = 72, style }) {
  return (
    <View style={[s.avatarRing, { width: size + 6, height: size + 6, borderRadius: (size + 6) / 2 }, style]}>
      <LinearGradient
        colors={["#D6F3F1", "#A9E2DE"]}
        style={{ width: size, height: size, borderRadius: size / 2, alignItems: "center", justifyContent: "center" }}
      >
        <Text style={[s.avatarText, { fontSize: size * 0.34 }]}>{initialsOf(name)}</Text>
      </LinearGradient>
    </View>
  );
}

/** Light page header: avatar, greeting, and a round glass bell with an orange dot. */
export function TopBar({ name, subtitle, unread, onBell, topInset = 0 }) {
  return (
    <View style={[s.topBar, { paddingTop: topInset + 10 }]}>
      <Avatar name={name} size={42} />
      <View style={{ flex: 1, marginLeft: 12 }}>
        <Text style={s.topHello} numberOfLines={1}>{subtitle}</Text>
        <Text style={s.topName} numberOfLines={1}>{name}</Text>
      </View>
      {onBell ? (
        <Pressable
          onPress={onBell}
          hitSlop={10}
          style={s.bell}
          accessibilityLabel={unread ? `${unread} unread notifications` : "Notifications"}
        >
          <Ionicons name="notifications-outline" size={21} color={fx.ink} />
          {unread > 0 ? <View style={s.bellDot} /> : null}
        </Pressable>
      ) : null}
    </View>
  );
}

/** Horizontal chip strip used for sub-sections (Pay / Recipients / History…). */
export function ChipTabs({ items, value, onChange }) {
  return (
    <View style={s.chips}>
      {items.map((t) => {
        const on = t.key === value;
        return (
          <Pressable key={t.key} onPress={() => onChange(t.key)} style={[s.chip, on && s.chipOn]}>
            <Text style={[s.chipText, on && s.chipTextOn]}>{t.label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

const s = StyleSheet.create({
  pressed: { opacity: 0.86, transform: [{ scale: 0.985 }] },

  heroWrap: {
    borderRadius: 28,
    overflow: "hidden",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.28,
    shadowRadius: 26,
    shadowOffset: { width: 0, height: 14 },
    elevation: 10,
  },
  streak: {
    position: "absolute",
    width: 170,
    height: 420,
    borderRadius: 90,
    backgroundColor: "rgba(255,255,255,0.10)",
  },
  streakThin: { width: 90, backgroundColor: "rgba(255,255,255,0.08)" },
  heroEdge: {
    ...StyleSheet.absoluteFillObject,
    borderRadius: 28,
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.22)",
  },
  heroBody: { padding: 24 },
  heroTitle: {
    color: "#FFFFFF",
    fontSize: 36,
    lineHeight: 40,
    fontWeight: "800",
    letterSpacing: -1,
    textAlign: "center",
  },
  heroText: {
    color: "rgba(255,255,255,0.92)",
    fontSize: 15,
    lineHeight: 22,
    textAlign: "center",
    marginTop: 12,
  },
  heroBtn: {
    marginTop: 22,
    height: 54,
    borderRadius: 16,
    backgroundColor: "#FFFFFF",
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
  },
  heroBtnText: { color: fx.ink, fontSize: 16, fontWeight: "700" },
  heroGlass: {
    marginTop: 12,
    height: 54,
    borderRadius: 16,
    backgroundColor: "rgba(255,255,255,0.18)",
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.45)",
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
  },
  heroGlassText: { color: "#FFFFFF", fontSize: 16, fontWeight: "700" },

  badge: {
    alignSelf: "center",
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 12,
    backgroundColor: "rgba(255,255,255,0.85)",
    borderWidth: 1,
    borderColor: "rgba(11,31,30,0.10)",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.08,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 3 },
  },
  badgeText: { fontSize: 13, fontWeight: "600", color: fx.ink },

  headline: {
    fontSize: 32,
    lineHeight: 36,
    fontWeight: "800",
    letterSpacing: -0.9,
    color: fx.ink,
    marginTop: 14,
  },
  lede: { fontSize: 15, lineHeight: 22, color: fx.inkSoft, marginTop: 10 },

  tile: {
    backgroundColor: fx.tile,
    borderWidth: 1,
    borderColor: "rgba(11,31,30,0.08)",
    alignItems: "center",
    justifyContent: "center",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.10,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 4 },
    elevation: 2,
  },
  feature: { paddingVertical: 12 },
  featureTitle: { fontSize: 20, fontWeight: "600", color: fx.ink, letterSpacing: -0.3 },
  featureText: { fontSize: 15, lineHeight: 21, color: fx.inkSoft, marginTop: 4 },

  glowOuter: {
    borderRadius: 18,
    padding: 3,
    backgroundColor: "rgba(15,191,181,0.25)",
    shadowColor: brand.teal,
    shadowOpacity: 0.55,
    shadowRadius: 18,
    shadowOffset: { width: 0, height: 8 },
    elevation: 8,
  },
  glowOff: { shadowOpacity: 0, backgroundColor: "rgba(0,0,0,0.04)" },
  glowInner: {
    height: 52,
    borderRadius: 15,
    alignItems: "center",
    justifyContent: "center",
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.35)",
  },
  glowText: { color: "#FFFFFF", fontSize: 16, fontWeight: "700", letterSpacing: 0.1 },

  step: { marginBottom: 18 },
  stepRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "baseline" },
  stepTitle: { fontSize: 18, fontWeight: "700", color: fx.ink },
  stepCount: { fontSize: 13, color: fx.inkSoft },
  stepTrack: {
    marginTop: 10,
    height: 5,
    borderRadius: 3,
    backgroundColor: "rgba(0,125,119,0.12)",
    overflow: "hidden",
  },
  stepFill: { height: 5, borderRadius: 3 },

  avatarRing: {
    backgroundColor: "#FFFFFF",
    alignItems: "center",
    justifyContent: "center",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.16,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 4 },
    elevation: 3,
  },
  avatarText: { fontWeight: "800", color: brand.tealDeep },

  topBar: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 12 },
  topHello: { fontSize: 13, color: fx.inkSoft },
  topName: { fontSize: 18, fontWeight: "800", color: fx.ink, letterSpacing: -0.3 },
  bell: {
    width: 42,
    height: 42,
    borderRadius: 21,
    backgroundColor: "rgba(255,255,255,0.9)",
    borderWidth: 1,
    borderColor: "rgba(11,31,30,0.08)",
    alignItems: "center",
    justifyContent: "center",
  },
  bellDot: {
    position: "absolute",
    top: 9,
    right: 10,
    width: 9,
    height: 9,
    borderRadius: 5,
    backgroundColor: brand.orange,
    borderWidth: 1.5,
    borderColor: "#FFFFFF",
  },

  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8, paddingHorizontal: 16, paddingBottom: 6 },
  chip: {
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 12,
    backgroundColor: "rgba(255,255,255,0.85)",
    borderWidth: 1,
    borderColor: "rgba(11,31,30,0.08)",
  },
  chipOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  chipText: { fontSize: 14, fontWeight: "600", color: fx.inkSoft },
  chipTextOn: { color: "#FFFFFF" },
});
