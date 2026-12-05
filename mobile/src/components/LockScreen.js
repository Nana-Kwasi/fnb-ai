/**
 * Shown instead of the app until the customer proves it's them: the 5-digit passcode (checked by
 * the bank, five wrong tries and it's switched off) and/or Face ID / fingerprint.
 */
import React, { useEffect, useState } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useAuth } from "../context/AuthContext";
import { checkPasscode } from "../api";
import { Screen } from "./Glass";
import { GlowButton, HeroCard, HeroText, HeroTitle } from "./Fintech";
import PasscodePad from "./PasscodePad";
import { authenticate, biometricEnabled } from "../biometric";
import { passcodeEnabled, setPasscodeEnabled } from "../passcode";
import { brand } from "../theme";

export default function LockScreen({ onUnlock, onUsePassword }) {
  const { authHeader } = useAuth();
  const [mode, setMode] = useState(null); // null while checking | "passcode" | "bio"
  const [bio, setBio] = useState(false);

  const tryBio = async () => {
    if (await authenticate()) onUnlock();
  };
  useEffect(() => {
    (async () => {
      const [pc, b] = await Promise.all([passcodeEnabled(), biometricEnabled()]);
      setBio(b);
      setMode(pc ? "passcode" : "bio");
      if (b) tryBio();
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (mode === null) return <Screen />;

  if (mode === "passcode") {
    return (
      <PasscodePad
        title="Enter your passcode"
        subtitle="Your 5-digit passcode for First National Bank"
        onBiometric={bio ? tryBio : undefined}
        onComplete={async (code) => {
          try {
            await checkPasscode(authHeader, code);
            onUnlock();
            return null;
          } catch (e) {
            if (e?.status === 423) {
              await setPasscodeEnabled(false);
              onUsePassword();
              return null;
            }
            return e?.message || "That passcode is wrong";
          }
        }}
        footer={
          <Pressable onPress={onUsePassword} hitSlop={8} style={{ paddingVertical: 10 }}>
            <Text style={s.forgot}>Forgot passcode? Sign in with password</Text>
          </Pressable>
        }
      />
    );
  }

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
        <GlowButton label="Unlock" onPress={tryBio} style={{ marginTop: 26 }} />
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
  forgot: { color: "rgba(255,255,255,0.92)", fontSize: 14.5, fontWeight: "700" },
});
