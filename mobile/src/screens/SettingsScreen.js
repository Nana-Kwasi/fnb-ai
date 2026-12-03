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
import { useApiKey } from "../context/ApiKeyContext";
import { Screen } from "../components/Glass";
import SecuritySettings from "../components/SecuritySettings";
import { SCROLL_BOTTOM_INSET } from "../theme";

export default function SettingsScreen() {
  const { apiKey, baseUrl, setApiKey, resetApiKey, setBaseUrl, loaded, isDefaultKey } = useApiKey();
  const [keyInput, setKeyInput] = useState(apiKey);
  const [baseInput, setBaseInput] = useState(baseUrl);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState("");

  if (!loaded) {
    return (
      <View style={styles.centered}>
        <ActivityIndicator size="large" color="#007D77" />
      </View>
    );
  }

  const save = async () => {
    setSaving(true);
    setMsg("");
    try {
      await setApiKey(keyInput.trim());
      // Empty means "use the default" — which the context works out from the dev server, so it
      // must not be second-guessed with a hardcoded localhost here.
      await setBaseUrl(baseInput.trim());
      setMsg("Saved. Use Fraud and Care tabs to test.");
    } catch (e) {
      setMsg(e.message || "Save failed");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Screen>
      <KeyboardAvoidingView
        behavior={Platform.OS === "ios" ? "padding" : undefined}
        style={styles.container}
      >
        <ScrollView contentContainerStyle={[styles.scroll, { paddingBottom: SCROLL_BOTTOM_INSET }]}>
          <SecuritySettings />
          <Text style={styles.title}>API settings</Text>
          <Text style={styles.label}>API Key (from Admin onboard)</Text>
          <TextInput
            style={styles.input}
            value={keyInput}
            onChangeText={setKeyInput}
            placeholder="bankai_live_..."
            placeholderTextColor="#8AA5A3"
            autoCapitalize="none"
            autoCorrect={false}
          />
          <Text style={styles.label}>API Base URL</Text>
          <TextInput
            style={styles.input}
            value={baseInput}
            onChangeText={setBaseInput}
            placeholder="http://localhost:8000"
            placeholderTextColor="#8AA5A3"
            autoCapitalize="none"
            keyboardType="url"
          />
          <Text style={styles.hint}>
            On a real phone: your machine's IP, e.g. http://192.168.1.x:8000 — "localhost" means the
            phone itself, so sign-in fails with "Network request failed". iOS simulator: localhost.
            Android emulator: http://10.0.2.2:8000
          </Text>
          <Text style={styles.hint}>
            Sign-in and payments use the same machine on ports 8001 and 8002, so setting this address
            points all three.
          </Text>
          {msg ? <Text style={styles.msg}>{msg}</Text> : null}
          <TouchableOpacity
            style={[styles.btn, saving && styles.btnDisabled]}
            onPress={save}
            disabled={saving}
          >
            {saving ? (
              <ActivityIndicator color="#fff" />
            ) : (
              <Text style={styles.btnText}>Save</Text>
            )}
          </TouchableOpacity>

          {/* Recovery for the commonest wrong-key symptom. The key here has to be the bank key
              core-banking was started with, or every care message comes back "Token tenant
              mismatch" — which reads like a bug in the assistant rather than a setting.
              Hidden once the key already is the default, so it only appears when it can help. */}
          {!isDefaultKey ? (
            <TouchableOpacity
              style={styles.linkBtn}
              onPress={async () => {
                await resetApiKey();
                setMsg("Reset to First National Bank's key.");
              }}
            >
              <Text style={styles.linkBtnText}>Reset to the bank's key</Text>
            </TouchableOpacity>
          ) : null}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "transparent" },
  centered: { flex: 1, justifyContent: "center", alignItems: "center", backgroundColor: "transparent" },
  scroll: { padding: 20, paddingTop: 40 },
  title: { fontSize: 22, fontWeight: "700", color: "#0F2B2A", marginBottom: 24 },
  label: { fontSize: 12, color: "#4A6B69", marginBottom: 6, textTransform: "uppercase" },
  input: {
    backgroundColor: "rgba(15,43,42,0.05)",
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.18)",
    borderRadius: 16,
    padding: 14,
    color: "#0F2B2A",
    fontSize: 15,
    marginBottom: 16,
  },
  hint: { fontSize: 11, color: "#8AA5A3", marginBottom: 16 },
  msg: { fontSize: 13, color: "#0E9F6E", marginBottom: 12 },
  btn: {
    backgroundColor: "#007D77",
    padding: 14,
    borderRadius: 16,
    alignItems: "center",
  },
  btnDisabled: { opacity: 0.6 },
  btnText: { color: "#fff", fontWeight: "600", fontSize: 15 },
  // Secondary action: readable, but never competing with Save.
  linkBtn: { marginTop: 14, padding: 10, alignItems: "center" },
  linkBtnText: { color: "#4A6B69", fontSize: 13, textDecorationLine: "underline" },
});
