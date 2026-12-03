import React, { useEffect } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { Screen } from "./Glass";
import { GlowButton, HeroCard, HeroText, HeroTitle } from "./Fintech";
import { authenticate } from "../biometric";
import { brand } from "../theme";

/** Shown instead of the app until Face ID / fingerprint passes. */
export default function LockScreen({ onUnlock, onUsePassword }) {
  const tryUnlock = async () => {
    if (await authenticate()) onUnlock();
  };
  useEffect(() => {
    tryUnlock();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <Screen>
      <View style={s.wrap}>
        <HeroCard>
          <View style={s.icon}>
            <Ionicons name="lock-closed" size={30} color="#FFFFFF" />
          </View>
          <HeroTitle style={{ fontSize: 30, lineHeight: 34 }}>Locked</HeroTitle>
          <HeroText>Use Face ID or your fingerprint to open your accounts.</HeroText>
        </HeroCard>
        <GlowButton label="Unlock" onPress={tryUnlock} style={{ marginTop: 26 }} />
        <Pressable onPress={onUsePassword} style={s.alt}>
          <Text style={s.altText}>Sign in with password instead</Text>
        </Pressable>
      </View>
    </Screen>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, justifyContent: "center", padding: 22 },
  icon: {
    alignSelf: "center", width: 60, height: 60, borderRadius: 30, marginBottom: 14,
    backgroundColor: "rgba(255,255,255,0.2)", alignItems: "center", justifyContent: "center",
  },
  alt: { alignItems: "center", paddingVertical: 18 },
  altText: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
});
