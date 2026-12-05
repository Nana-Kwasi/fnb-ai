import React, { useState } from "react";
import {
  View,
  Text,
  Pressable,
  StyleSheet,
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useAuth } from "../context/AuthContext";
import { loginUser, makeBasicAuth } from "../api";
import { markSignedIn, setPasscodeEnabled } from "../passcode";
import { GlassCard, GlassField, Screen } from "../components/Glass";
import { Badge, GlowButton, HeroCard, HeroText, HeroTitle } from "../components/Fintech";
import { palette, radius, spacing, type } from "../theme";

export default function LoginScreen({ onRegister, onEnrol }) {
  const { setUser } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    const u = username.trim();
    const p = password;
    if (!u || !p) {
      setError("Enter your username and password");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const authHeader = makeBasicAuth(u, p);
      const out = await loginUser(authHeader);
      // The profile's passcode (set when registering for mobile banking) unlocks this phone from now on.
      await setPasscodeEnabled(!!out.has_passcode);
      markSignedIn();
      await setUser(u, p, { accountId: out.account_id || null, careToken: out.care_token || null });
    } catch (e) {
      const m = String(e?.message || "");
      setError(/invalid credentials/i.test(m) ? "The username or password isn't right." : m || "Couldn't sign in. Check your connection and try again.");
      setPassword("");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Screen art="full">
      <KeyboardAvoidingView
        behavior={Platform.OS === "ios" ? "padding" : undefined}
        style={{ flex: 1 }}
      >
        <ScrollView contentContainerStyle={styles.container} keyboardShouldPersistTaps="handled">
        <HeroCard>
          <Badge icon="shield-checkmark-outline" label="First National Bank" style={styles.heroBadge} />
          <HeroTitle>Change the way you money</HeroTitle>
          <HeroText>
            Advanced fraud protection, rigorous security features, and 24/7 in-app customer
            support — your safety is our priority.
          </HeroText>
        </HeroCard>

        <Text style={styles.title}>Welcome back</Text>
        <Text style={styles.subtitle}>Sign in to your accounts</Text>

        <GlassCard style={{ marginTop: spacing.lg }}>
          <GlassField
            value={username}
            onChangeText={(t) => { setUsername(t.replace(/[^a-zA-Z0-9_.]/g, "").slice(0, 30)); setError(""); }}
            placeholder="Username"
            autoCapitalize="none"
            autoCorrect={false}
          />
          <GlassField
            style={{ marginTop: spacing.sm }}
            value={password}
            onChangeText={(t) => { setPassword(t); setError(""); }}
            placeholder="Password"
            secureTextEntry
          />
          {error ? <Text style={styles.error}>{error}</Text> : null}
          <GlowButton
            style={{ marginTop: spacing.md }}
            onPress={submit}
            busy={loading}
            label="Sign in"
          />
        </GlassCard>

        {onRegister ? (
          <Pressable onPress={onRegister} style={styles.link} hitSlop={12}>
            <Text style={styles.linkText}>New to First National Bank? Open an account</Text>
          </Pressable>
        ) : null}
        {onEnrol ? (
          <Pressable onPress={onEnrol} style={styles.link} hitSlop={12}>
            <Text style={styles.linkText}>Already bank with us? Register for mobile banking</Text>
          </Pressable>
        ) : null}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flexGrow: 1, padding: spacing.lg, paddingTop: 70, justifyContent: "center" },
  heroBadge: { backgroundColor: "rgba(255,255,255,0.92)", marginBottom: 14 },
  title: { ...type.title, color: palette.text, marginTop: spacing.xl },
  subtitle: { ...type.body, color: palette.textDim, marginTop: 4 },
  error: { ...type.caption, color: palette.danger, marginTop: spacing.sm },
  link: { marginTop: spacing.lg, alignItems: "center" },
  linkText: { ...type.body, color: palette.accent },
});
