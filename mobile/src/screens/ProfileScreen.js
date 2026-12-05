/**
 * Me: who you are at the bank, your limits, documents and help — and sign out.
 */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, Alert, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import { getAccounts, updateLimit } from "../api";
import { GlassPane, Screen } from "../components/Glass";
import { GlowButton, fx, initialsOf } from "../components/Fintech";
import { money } from "../components/Pickers";
import FnbLogo from "../components/FnbLogo";
import { TAB_CLEARANCE } from "../components/FnbTabBar";
import ServicesHub from "./Services";
import careOpener from "../careOpener";
import { usePullRefresh } from "../components/PullRefresh";
import { brand } from "../theme";
import { formatAmount } from "../validate";
import ProfileSecurity from "./ProfileSecurity";

function Row({ icon, title, sub, onPress, danger, last }) {
  return (
    <Pressable onPress={onPress} style={({ pressed }) => [st.row, !last && st.rowLine, pressed && { backgroundColor: "rgba(0,169,172,0.05)" }]}>
      <View style={[st.rowIcon, danger && { backgroundColor: "rgba(179,57,46,0.1)" }]}>
        <Ionicons name={icon} size={19} color={danger ? "#B3392E" : brand.tealDeep} />
      </View>
      <View style={{ flex: 1 }}>
        <Text style={[st.rowTitle, danger && { color: "#B3392E" }]}>{title}</Text>
        {sub ? <Text style={st.rowSub}>{sub}</Text> : null}
      </View>
      {danger ? null : <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />}
    </Pressable>
  );
}

export default function ProfileScreen({ navigation }) {
  const insets = useSafeAreaInsets();
  const { user, authHeader, setUser } = useAuth();
  const [holder, setHolder] = useState("");
  const [accounts, setAccounts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [panel, setPanel] = useState(null); // "limit" | "deposit"
  const [acc, setAcc] = useState(null);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [services, setServices] = useState(null);
  const [security, setSecurity] = useState(false);

  const load = useCallback(async () => {
    if (!authHeader) return;
    try {
      const d = await getAccounts(authHeader);
      setHolder(d.holder_name || "");
      setAccounts(d.accounts || []);
      setAcc((cur) => cur || d.accounts?.[0]?.account_id || null);
    } catch {
      /* shown as empty */
    } finally {
      setLoading(false);
    }
  }, [authHeader]);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => navigation?.addListener?.("focus", load), [navigation, load]);

  const total = accounts.filter((a) => a.currency === "GHS").reduce((n, a) => n + Number(a.balance || 0), 0);
  const name = holder || user?.username || "";

  const submit = async () => {
    setBusy(true);
    setMsg("");
    try {
      const n = value === "" ? null : Number(value);
      if (n !== null && (!Number.isFinite(n) || n < 10 || n > 1000000)) {
        setMsg("Enter a limit between GHS 10 and GHS 1,000,000, or leave it empty for the bank's standard limit.");
        return;
      }
      await updateLimit(authHeader, { account_id: acc, daily_transfer_limit: n });
      setMsg(n === null ? "Daily limit set back to the bank's standard limit." : `Daily limit set to ${money(n, "GHS")}.`);
      setValue("");
      load();
    } catch (e) {
      setMsg(e?.message || "That didn't work");
    } finally {
      setBusy(false);
    }
  };

  const logout = () =>
    Alert.alert("Sign out", "Sign out of First National Bank on this phone?", [
      { text: "Cancel", style: "cancel" },
      { text: "Sign out", style: "destructive", onPress: () => setUser(null, null) },
    ]);

  const refresh = usePullRefresh(load);
  return (
    <Screen>
      <ScrollView {...refresh.props} style={{ marginTop: insets.top }} contentContainerStyle={{ paddingTop: 8, paddingHorizontal: 16, paddingBottom: TAB_CLEARANCE }}
        showsVerticalScrollIndicator={false}>
      {refresh.indicator}
        <View style={st.profile}>
          <LinearGradient colors={["#13BDB9", "#00A9AC", "#007A7D"]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={StyleSheet.absoluteFill} />
          <View pointerEvents="none" style={st.glow} />
          <View pointerEvents="none" style={st.edge} />
          <View style={st.profileTop}>
            <FnbLogo size={30} />
            <Text style={st.bankName}>First National Bank Ghana</Text>
          </View>
          <View style={st.avatar}><Text style={st.avatarText}>{initialsOf(name)}</Text></View>
          <Text style={st.name}>{name}</Text>
          <Text style={st.user}>@{user?.username}</Text>
          <View style={st.stats}>
            <View style={st.stat}>
              <Text style={st.statValue}>{loading ? "—" : accounts.length}</Text>
              <Text style={st.statLabel}>Accounts</Text>
            </View>
            <View style={st.statLine} />
            <View style={st.stat}>
              <Text style={st.statValue} numberOfLines={1} adjustsFontSizeToFit>{loading ? "—" : money(total, "GHS")}</Text>
              <Text style={st.statLabel}>Cedi balance</Text>
            </View>
          </View>
        </View>

        <GlassPane padded={false}>
          <Row icon="settings-outline" title="Profile and security" sub="View and edit settings associated to your profile" last
            onPress={() => setSecurity(true)} />
        </GlassPane>

        <Text style={st.group}>Banking</Text>
        <GlassPane padded={false}>
          <Row icon="speedometer-outline" title="Daily transfer limit" sub="Set a cap on what can leave each day"
            onPress={() => { setPanel(panel === "limit" ? null : "limit"); setMsg(""); }} />
          <Row icon="document-text-outline" title="Verify a document" sub="Check a statement or letter is genuine" onPress={() => setServices("verify")} />
          <Row icon="repeat-outline" title="Standing orders" sub="Weekly or monthly payments" last onPress={() => setServices("standing")} />
        </GlassPane>

        {panel ? (
          <GlassPane>
            <Text style={st.panelTitle}>Daily transfer limit</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 8, paddingVertical: 4 }}>
              {accounts.map((a) => (
                <Pressable key={a.account_id} onPress={() => setAcc(a.account_id)} style={[st.chip, acc === a.account_id && st.chipOn]}>
                  <Text style={[st.chipText, acc === a.account_id && { color: "#FFFFFF" }]} numberOfLines={1}>
                    {(a.name || a.product_name)} ••{String(a.account_id).slice(-4)}
                  </Text>
                </Pressable>
              ))}
            </ScrollView>
            <TextInput style={st.input} value={value} keyboardType="decimal-pad" onChangeText={(t) => setValue(formatAmount(t))}
              placeholder="GHS — empty for the bank's standard limit" placeholderTextColor="#9BB3B1" maxLength={10} />
            <GlowButton label="Save limit" busy={busy} disabled={!acc} style={{ marginTop: 12 }} onPress={submit} />
            {msg ? <Text style={st.msg}>{msg}</Text> : null}
          </GlassPane>
        ) : null}

        <Text style={st.group}>Help</Text>
        <GlassPane padded={false}>
          <Row icon="chatbubbles-outline" title="Talk to us" sub="Customer care, any time" onPress={() => careOpener.open?.()} />
          <Row icon="location-outline" title="Branches and ATMs" sub="Find First National Bank near you" onPress={() => setServices("finder")} />
          <Row icon="call-outline" title="Call us" sub="0800 770 522" last onPress={() => careOpener.open?.()} />
        </GlassPane>

        <GlassPane padded={false}>
          <Row icon="log-out-outline" title="Sign out" danger last onPress={logout} />
        </GlassPane>
        {loading ? <ActivityIndicator color={brand.tealDeep} /> : null}
        <Text style={st.version}>First National Bank Ghana · protected by FNB fraud monitoring</Text>
      </ScrollView>
      <ProfileSecurity visible={security} onClose={() => setSecurity(false)} />
      <ServicesHub visible={services !== null} initial={services || null} onClose={() => setServices(null)} />
    </Screen>
  );
}

const st = StyleSheet.create({
  profile: {
    borderRadius: 28, overflow: "hidden", padding: 20, alignItems: "center", marginBottom: 18,
    shadowColor: "#00585A", shadowOpacity: 0.28, shadowRadius: 22, shadowOffset: { width: 0, height: 12 }, elevation: 8,
  },
  glow: { position: "absolute", width: 260, height: 260, borderRadius: 130, top: -130, right: -70, backgroundColor: "rgba(255,255,255,0.14)" },
  edge: { ...StyleSheet.absoluteFillObject, borderRadius: 28, borderWidth: 1, borderColor: "rgba(255,255,255,0.28)" },
  profileTop: { flexDirection: "row", alignItems: "center", gap: 8, alignSelf: "flex-start" },
  bankName: { color: "#FFFFFF", fontSize: 13, fontWeight: "700" },
  avatar: {
    width: 78, height: 78, borderRadius: 39, marginTop: 14, backgroundColor: "rgba(255,255,255,0.22)",
    borderWidth: 2, borderColor: "rgba(255,255,255,0.7)", alignItems: "center", justifyContent: "center",
  },
  avatarText: { color: "#FFFFFF", fontSize: 28, fontWeight: "800" },
  name: { color: "#FFFFFF", fontSize: 22, fontWeight: "800", marginTop: 10, letterSpacing: -0.3 },
  user: { color: "rgba(255,255,255,0.8)", fontSize: 13, marginTop: 2 },
  stats: {
    flexDirection: "row", marginTop: 18, alignSelf: "stretch", borderRadius: 18, paddingVertical: 12,
    backgroundColor: "rgba(255,255,255,0.16)", borderWidth: 1, borderColor: "rgba(255,255,255,0.3)",
  },
  stat: { flex: 1, alignItems: "center", paddingHorizontal: 8 },
  statLine: { width: 1, backgroundColor: "rgba(255,255,255,0.3)" },
  statValue: { color: "#FFFFFF", fontSize: 17, fontWeight: "700" },
  statLabel: { color: "rgba(255,255,255,0.8)", fontSize: 12, marginTop: 2 },
  group: { fontSize: 12, fontWeight: "700", color: fx.inkSoft, letterSpacing: 0.8, textTransform: "uppercase", marginBottom: 8, marginLeft: 6 },
  row: { flexDirection: "row", alignItems: "center", gap: 12, paddingHorizontal: 16, paddingVertical: 14 },
  rowLine: { borderBottomWidth: 1, borderBottomColor: "rgba(0,125,119,0.07)" },
  rowIcon: { width: 38, height: 38, borderRadius: 13, backgroundColor: "rgba(0,169,172,0.11)", alignItems: "center", justifyContent: "center" },
  rowTitle: { fontSize: 15.5, fontWeight: "700", color: fx.ink },
  rowSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  panelTitle: { fontSize: 15, fontWeight: "700", color: fx.ink, marginBottom: 8 },
  chip: { paddingHorizontal: 12, paddingVertical: 9, borderRadius: 13, backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)" },
  chipOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  chipText: { fontSize: 13.5, fontWeight: "700", color: fx.ink, maxWidth: 200 },
  input: {
    marginTop: 12, fontSize: 16, color: fx.ink, padding: 14, borderRadius: 14,
    backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)",
  },
  msg: { marginTop: 10, color: brand.tealDeep, fontSize: 13.5, fontWeight: "600" },
  version: { textAlign: "center", fontSize: 12, color: fx.inkSoft, marginTop: 6 },
});
