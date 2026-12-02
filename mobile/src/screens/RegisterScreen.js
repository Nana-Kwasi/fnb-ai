import React, { useState } from "react";
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
} from "react-native";
import { useAuth } from "../context/AuthContext";
import { registerUser, loginUser, makeBasicAuth } from "../api";
import { Screen } from "../components/Glass";
import { SCROLL_BOTTOM_INSET } from "../theme";

export default function RegisterScreen({ onLogin, onSuccess }) {
  const { setUser } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [country, setCountry] = useState("GH");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    const u = username.trim();
    const p = password;
    if (!u || !p || !fullName.trim()) {
      setError("Username, password and full name required");
      return;
    }
    setLoading(true);
    setError("");
    try {
      await registerUser({
        username: u,
        password: p,
        full_name: fullName.trim(),
        // Blank means blank. This used to substitute "user@example.com", which is worse than
        // sending nothing: the address looks real everywhere it is later used, so an adviser
        // emailing a customer about their booking writes to a placeholder and hears nothing
        // back, with no sign anything went wrong.
        email: email.trim(),
        phone: phone.trim() || "",
        country: country.trim() || "GH",
      });
      // Log in right after registering so we obtain the Care token + account id.
      // Registration alone does not mint the Care JWT — only /api/auth/login does.
      const authHeader = makeBasicAuth(u, p);
      const out = await loginUser(authHeader);
      await setUser(u, p, { accountId: out.account_id || null, careToken: out.care_token || null });
    } catch (e) {
      setError(e.message || "Registration failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Screen>
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={styles.container}>
        <ScrollView contentContainerStyle={[styles.scroll, { paddingBottom: SCROLL_BOTTOM_INSET }]} keyboardShouldPersistTaps="handled">
          <Text style={styles.title}>Create account</Text>
          <Text style={styles.subtitle}>Core banking demo</Text>
          <TextInput style={styles.input} value={username} onChangeText={(t) => { setUsername(t); setError(""); }} placeholder="Username" placeholderTextColor="#8AA5A3" autoCapitalize="none" />
          <TextInput style={styles.input} value={password} onChangeText={(t) => { setPassword(t); setError(""); }} placeholder="Password" placeholderTextColor="#8AA5A3" secureTextEntry />
          <TextInput style={styles.input} value={fullName} onChangeText={(t) => { setFullName(t); setError(""); }} placeholder="Full name" placeholderTextColor="#8AA5A3" />
          <TextInput style={styles.input} value={email} onChangeText={setEmail} placeholder="Email (optional)" placeholderTextColor="#8AA5A3" keyboardType="email-address" />
          <TextInput style={styles.input} value={phone} onChangeText={setPhone} placeholder="Phone (optional)" placeholderTextColor="#8AA5A3" keyboardType="phone-pad" />
          <TextInput style={styles.input} value={country} onChangeText={setCountry} placeholder="Country" placeholderTextColor="#8AA5A3" />
          {error ? <Text style={styles.error}>{error}</Text> : null}
          <TouchableOpacity style={[styles.btn, loading && styles.btnDisabled]} onPress={submit} disabled={loading}>
            {loading ? <ActivityIndicator color="#fff" /> : <Text style={styles.btnText}>Register</Text>}
          </TouchableOpacity>
          {onLogin ? (
            <TouchableOpacity style={styles.link} onPress={onLogin}>
              <Text style={styles.linkText}>Already have an account? Sign in</Text>
            </TouchableOpacity>
          ) : null}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "transparent" },
  scroll: { padding: 24, paddingTop: 40, paddingBottom: 48 },
  title: { fontSize: 26, fontWeight: "700", color: "#0F2B2A", marginBottom: 4 },
  subtitle: { fontSize: 14, color: "#8AA5A3", marginBottom: 24 },
  input: {
    backgroundColor: "rgba(15,43,42,0.05)",
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.18)",
    borderRadius: 16,
    padding: 14,
    color: "#0F2B2A",
    fontSize: 16,
    marginBottom: 12,
  },
  error: { fontSize: 13, color: "#F58220", marginBottom: 8 },
  btn: { backgroundColor: "#007D77", padding: 14, borderRadius: 16, alignItems: "center", marginTop: 8 },
  btnDisabled: { opacity: 0.6 },
  btnText: { color: "#FFFFFF", fontWeight: "700", fontSize: 16 },
  link: { marginTop: 20, alignItems: "center" },
  linkText: { color: "#00A9A0", fontSize: 14 },
});
