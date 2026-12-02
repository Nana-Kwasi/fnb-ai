import React, { useState } from "react";
import {
  View,
  Text,
  Pressable,
  StyleSheet,
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useAuth } from "../context/AuthContext";
import { loginUser, makeBasicAuth } from "../api";
import { GlassButton, GlassCard, GlassField, Screen } from "../components/Glass";
import { palette, radius, spacing, type } from "../theme";

export default function LoginScreen({ onRegister }) {
  const { setUser } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    const u = username.trim();
    const p = password;
    if (!u || !p) {
      setError("Username and password required");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const authHeader = makeBasicAuth(u, p);
      const out = await loginUser(authHeader);
      await setUser(u, p, { accountId: out.account_id || null, careToken: out.care_token || null });
    } catch (e) {
      setError(e.message || "Login failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Screen>
      <KeyboardAvoidingView
        behavior={Platform.OS === "ios" ? "padding" : undefined}
        style={styles.container}
      >
        <View style={styles.mark}>
          <Ionicons name="shield-checkmark" size={26} color={palette.accent} />
        </View>
        <Text style={styles.title}>Welcome back</Text>
        <Text style={styles.subtitle}>Sign in to your accounts</Text>

        <GlassCard style={{ marginTop: spacing.lg }}>
          <GlassField
            value={username}
            onChangeText={(t) => { setUsername(t); setError(""); }}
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
          <GlassButton
            style={{ marginTop: spacing.md }}
            onPress={submit}
            disabled={loading}
            title="Sign in"
          >
            {loading ? <ActivityIndicator color={palette.ink} /> : null}
          </GlassButton>
        </GlassCard>

        {onRegister ? (
          <Pressable onPress={onRegister} style={styles.link} hitSlop={12}>
            <Text style={styles.linkText}>Create an account</Text>
          </Pressable>
        ) : null}
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, padding: spacing.lg, justifyContent: "center" },
  mark: {
    width: 54,
    height: 54,
    borderRadius: radius.md,
    backgroundColor: "rgba(34,211,238,0.14)",
    borderWidth: 1,
    borderColor: palette.glassBorder,
    alignItems: "center",
    justifyContent: "center",
    marginBottom: spacing.md,
  },
  title: { ...type.display, color: palette.text },
  subtitle: { ...type.body, color: palette.textDim, marginTop: 4 },
  error: { ...type.caption, color: palette.danger, marginTop: spacing.sm },
  link: { marginTop: spacing.lg, alignItems: "center" },
  linkText: { ...type.body, color: palette.accent },
});
