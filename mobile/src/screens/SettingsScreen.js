import React, { useState } from "react";
import { ActivityIndicator, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useApiKey } from "../context/ApiKeyContext";
import { Screen } from "../components/Glass";
import SecuritySettings from "../components/SecuritySettings";
import { GlowButton, fx } from "../components/Fintech";
import FnbLogo from "../components/FnbLogo";
import { TAB_CLEARANCE } from "../components/FnbTabBar";
import { usePullRefresh } from "../components/PullRefresh";
import { brand } from "../theme";

/**
 * Settings: security, devices and notifications first — the things a customer comes here for —
 * and the test connection settings folded away at the bottom.
 */
export default function SettingsScreen() {
  const insets = useSafeAreaInsets();
  const { apiKey, baseUrl, setApiKey, resetApiKey, setBaseUrl, loaded, isDefaultKey } = useApiKey();
  const [keyInput, setKeyInput] = useState(apiKey);
  const [baseInput, setBaseInput] = useState(baseUrl);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState("");
  const [devOpen, setDevOpen] = useState(false);
  // Pull to refresh reloads the security, device and notification settings from the bank.
  const [gen, setGen] = useState(0);
  const refresh = usePullRefresh(async () => {
    setGen((g) => g + 1);
    await new Promise((r) => setTimeout(r, 600));
  });

  if (!loaded) {
    return (
      <Screen>
        <View style={styles.centered}><ActivityIndicator size="large" color={brand.tealDeep} /></View>
      </Screen>
    );
  }

  const save = async () => {
    setSaving(true);
    setMsg("");
    try {
      await setApiKey(keyInput.trim());
      await setBaseUrl(baseInput.trim());
      setMsg("Saved.");
    } catch (e) {
      setMsg(e.message || "Save failed");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Screen>
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={{ flex: 1 }}>
        <View style={[styles.head, { paddingTop: insets.top + 8 }]}>
          <Pressable onLongPress={() => setDevOpen(true)} delayLongPress={3000}><FnbLogo size={38} /></Pressable>
          <View style={{ marginLeft: 12 }}>
            <Text style={styles.headTitle}>Settings</Text>
            <Text style={styles.headSub}>Security, devices and alerts</Text>
          </View>
        </View>
        <ScrollView {...refresh.props} contentContainerStyle={[styles.scroll, { paddingBottom: TAB_CLEARANCE }]} showsVerticalScrollIndicator={false}>
      {refresh.indicator}
          <SecuritySettings key={gen} />

          {devOpen ? (
          <View style={styles.card}>
            <Pressable style={styles.devHead} onPress={() => setDevOpen(false)}>
              <View style={styles.devIcon}><Ionicons name="construct-outline" size={18} color={brand.tealDeep} /></View>
              <View style={{ flex: 1 }}>
                <Text style={styles.title}>Connection</Text>
                <Text style={styles.sub}>Test server address and key</Text>
              </View>
              <Ionicons name={devOpen ? "chevron-up" : "chevron-down"} size={18} color={fx.inkSoft} />
            </Pressable>
            {devOpen ? (
              <>
                <Text style={styles.label}>API key</Text>
                <TextInput style={styles.input} value={keyInput} onChangeText={setKeyInput} placeholder="bankai_live_..."
                  placeholderTextColor="#8AA5A3" autoCapitalize="none" autoCorrect={false} />
                <Text style={styles.label}>Server address</Text>
                <TextInput style={styles.input} value={baseInput} onChangeText={setBaseInput} placeholder="http://192.168.1.x:8000"
                  placeholderTextColor="#8AA5A3" autoCapitalize="none" keyboardType="url" />
                <Text style={styles.hint}>
                  On a real phone use your computer's address (e.g. http://192.168.1.x:8000). Sign-in and payments use the
                  same machine on ports 8001 and 8002.
                </Text>
                {msg ? <Text style={styles.msg}>{msg}</Text> : null}
                <GlowButton label="Save" busy={saving} onPress={save} />
                {!isDefaultKey ? (
                  <Pressable style={styles.linkBtn} onPress={async () => { await resetApiKey(); setMsg("Reset to First National Bank's key."); }}>
                    <Text style={styles.linkBtnText}>Reset to the bank's key</Text>
                  </Pressable>
                ) : null}
              </>
            ) : null}
          </View>
          ) : null}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  centered: { flex: 1, justifyContent: "center", alignItems: "center" },
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 12 },
  headTitle: { fontSize: 22, fontWeight: "800", color: fx.ink, letterSpacing: -0.3 },
  headSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 1 },
  scroll: { paddingHorizontal: 16, paddingTop: 4 },
  card: {
    backgroundColor: "rgba(255,255,255,0.62)", borderRadius: 24, padding: 18, marginBottom: 14,
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: "#00585A", shadowOpacity: 0.07, shadowRadius: 16, shadowOffset: { width: 0, height: 8 }, elevation: 2,
  },
  devHead: { flexDirection: "row", alignItems: "center", gap: 10 },
  devIcon: { width: 34, height: 34, borderRadius: 12, backgroundColor: "rgba(0,169,172,0.12)", alignItems: "center", justifyContent: "center" },
  title: { fontSize: 16, fontWeight: "700", color: fx.ink },
  sub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  label: { fontSize: 13, fontWeight: "700", color: fx.inkSoft, marginBottom: 6, marginTop: 16 },
  input: {
    backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)", borderRadius: 14,
    padding: 14, color: fx.ink, fontSize: 15,
  },
  hint: { fontSize: 12, color: fx.inkSoft, marginVertical: 12, lineHeight: 17 },
  msg: { fontSize: 13, color: brand.tealDeep, marginBottom: 10 },
  linkBtn: { marginTop: 12, padding: 8, alignItems: "center" },
  linkBtnText: { color: fx.inkSoft, fontSize: 13, textDecorationLine: "underline" },
});
