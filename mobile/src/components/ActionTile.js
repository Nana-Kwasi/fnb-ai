/**
 * The bank's action tile: a soft white glass card with a rounded-square icon chip. Chips
 * alternate between the bank's teal and amber, with a white line icon and a dark label.
 */
import React from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";

const TONES = {
  teal: ["#3FB7B4", "#1E8F95", "#17767D"],
  amber: ["#FBC04A", "#F2A332", "#E58A1F"],
};

export default function ActionTile({ icon, label, onPress, width, height = 84, tone = "teal" }) {
  const chip = Math.round(height * 0.5);
  return (
    <Pressable onPress={onPress} accessibilityRole="button" accessibilityLabel={label}
      style={({ pressed }) => [s.shadow, { width }, pressed && { opacity: 0.9, transform: [{ scale: 0.96 }] }]}>
      <LinearGradient colors={["#FFFFFF", "#F7FAFB", "#EEF3F5"]} start={{ x: 0.3, y: 0 }} end={{ x: 0.7, y: 1 }} style={[s.tile, { height }]}>
        <LinearGradient colors={TONES[tone] || TONES.teal} start={{ x: 0.1, y: 0 }} end={{ x: 0.9, y: 1 }}
          style={[s.chip, { width: chip, height: chip, borderRadius: chip * 0.3 }]}>
          <View pointerEvents="none" style={[s.chipGloss, { borderTopLeftRadius: chip * 0.3, borderTopRightRadius: chip * 0.3 }]} />
          <Ionicons name={icon} size={Math.round(chip * 0.52)} color="#FFFFFF" />
        </LinearGradient>
        <Text style={s.label} numberOfLines={1} adjustsFontSizeToFit minimumFontScale={0.75}>{label}</Text>
      </LinearGradient>
    </Pressable>
  );
}

const s = StyleSheet.create({
  shadow: {
    borderRadius: 20, backgroundColor: "#FFFFFF",
    shadowColor: "#1D4E5A", shadowOpacity: 0.1, shadowRadius: 10, shadowOffset: { width: 0, height: 5 }, elevation: 3,
  },
  tile: { borderRadius: 20, alignItems: "center", justifyContent: "center", overflow: "hidden", borderWidth: 1, borderColor: "#FFFFFF" },
  chip: {
    alignItems: "center", justifyContent: "center", overflow: "hidden",
    shadowColor: "#0E3D44", shadowOpacity: 0.18, shadowRadius: 4, shadowOffset: { width: 0, height: 2 },
  },
  chipGloss: { position: "absolute", top: 0, left: 0, right: 0, height: "45%", backgroundColor: "rgba(255,255,255,0.16)" },
  label: { marginTop: 7, fontSize: 12, fontWeight: "600", color: "#12262B", paddingHorizontal: 4 },
});
