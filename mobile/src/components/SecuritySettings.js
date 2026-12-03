import React, { useEffect, useState } from "react";
import { Pressable, StyleSheet, Switch, Text, TextInput, View } from "react-native";
import { useAuth } from "../context/AuthContext";
import {
  getAlertSettings,
  getDevices,
  getNotificationPrefs,
  removeDevice,
  setAlertSettings,
  setNotificationPrefs,
} from "../api";
import { authenticate, biometricAvailable, biometricEnabled, setBiometricEnabled } from "../biometric";
import { brand } from "../theme";
import { fx } from "./Fintech";

/** Face ID / fingerprint unlock, and the inContact alert amount. */
export default function SecuritySettings() {
  const { authHeader } = useAuth();
  const [bioOk, setBioOk] = useState(false);
  const [bioOn, setBioOn] = useState(false);
  const [threshold, setThreshold] = useState("");
  const [msg, setMsg] = useState("");
  const [prefs, setPrefs] = useState(null);
  const [devices, setDevices] = useState([]);
  const loadDevices = () => authHeader && getDevices(authHeader).then((d) => setDevices(d.devices || [])).catch(() => {});

  useEffect(() => {
    biometricAvailable().then(setBioOk);
    biometricEnabled().then(setBioOn);
    if (authHeader) {
      getNotificationPrefs(authHeader).then(setPrefs).catch(() => {});
      loadDevices();
      getAlertSettings(authHeader)
        .then((d) => setThreshold(d.incontact_threshold ? String(d.incontact_threshold) : ""))
        .catch(() => {});
    }
  }, [authHeader]);

  const toggleBio = async (on) => {
    setMsg("");
    if (on && !(await authenticate("Turn on Face ID / fingerprint unlock"))) return;
    await setBiometricEnabled(on);
    setBioOn(on);
    setMsg(on ? "The app will ask for Face ID or your fingerprint when it opens." : "Biometric unlock is off.");
  };

  const saveThreshold = async () => {
    setMsg("");
    try {
      const d = await setAlertSettings(authHeader, Number(threshold || 0));
      setMsg(d.incontact_threshold
        ? `inContact alerts for transactions of GHS ${Number(d.incontact_threshold).toLocaleString()} or more.`
        : "inContact alerts for every transaction.");
    } catch (e) {
      setMsg(e?.message || "Could not save");
    }
  };

  const togglePref = async (group, key, value) => {
    if (!prefs) return;
    const prev = prefs;
    setPrefs({ ...prefs, [group]: { ...prefs[group], [key]: value } });
    try {
      setPrefs({ ...prev, ...(await setNotificationPrefs(authHeader, { [group]: { [key]: value } })) });
    } catch (e) {
      setPrefs(prev);
      setMsg(e?.message || "Could not save");
    }
  };

  const LABELS = {
    Transactions: "Money in and out", Scheduled: "Scheduled payments", Accounts: "Accounts and letters",
    Cards: "Cards", Offers: "Offers and news", Security: "Security alerts (always on)",
    push: "Push notifications", sms: "SMS", email: "Email",
  };

  return (
    <>
    <View style={s.card}>
      <Text style={s.title}>Security & alerts</Text>
      <View style={s.row}>
        <View style={{ flex: 1 }}>
          <Text style={s.name}>Face ID / fingerprint unlock</Text>
          <Text style={s.sub}>{bioOk ? "Ask for biometrics when the app opens" : "Not set up on this phone"}</Text>
        </View>
        <Switch value={bioOn} disabled={!bioOk} onValueChange={toggleBio}
          trackColor={{ true: brand.teal, false: "#D4E3E1" }} />
      </View>
      <View style={s.row}>
        <View style={{ flex: 1 }}>
          <Text style={s.name}>inContact alert amount</Text>
          <Text style={s.sub}>Alert me for transactions at or above this (empty = every one). Security alerts always come through.</Text>
        </View>
        <TextInput
          style={s.input}
          value={threshold}
          onChangeText={(t) => setThreshold(t.replace(/[^0-9.]/g, ""))}
          keyboardType="decimal-pad"
          placeholder="GHS"
          placeholderTextColor="#9BB3B1"
        />
      </View>
      <Pressable style={s.save} onPress={saveThreshold}>
        <Text style={s.saveText}>Save alert amount</Text>
      </Pressable>
      {msg ? <Text style={s.msg}>{msg}</Text> : null}
    </View>
    <View style={s.card}>
      <Text style={s.title}>Devices</Text>
      <Text style={s.sub}>Phones signed in to your account. Remove any you don't recognise — then change your password.</Text>
      {devices.map((d) => (
        <View key={d.id} style={s.row}>
          <View style={{ flex: 1 }}>
            <Text style={s.name}>{d.name}{d.this_device ? " (this phone)" : ""}</Text>
            <Text style={s.sub}>Last used {new Date(d.last_seen).toLocaleString()}</Text>
          </View>
          {d.this_device ? null : (
            <Pressable onPress={() => removeDevice(authHeader, d.id).then(loadDevices)} hitSlop={8}>
              <Text style={{ color: "#B3392E", fontWeight: "700" }}>Remove</Text>
            </Pressable>
          )}
        </View>
      ))}
    </View>
    {prefs ? (
      <View style={s.card}>
        <Text style={s.title}>Notifications</Text>
        <Text style={s.sub}>What we tell you about</Text>
        {Object.keys(prefs.categories).map((k) => (
          <View key={k} style={s.row}>
            <Text style={[s.name, { flex: 1 }]}>{LABELS[k] || k}</Text>
            <Switch value={!!prefs.categories[k]} disabled={k === "Security"}
              onValueChange={(v) => togglePref("categories", k, v)} trackColor={{ true: brand.teal, false: "#D4E3E1" }} />
          </View>
        ))}
        <Text style={[s.sub, { marginTop: 8 }]}>How we tell you</Text>
        {Object.keys(prefs.channels).map((k) => (
          <View key={k} style={s.row}>
            <Text style={[s.name, { flex: 1 }]}>{LABELS[k] || k}</Text>
            <Switch value={!!prefs.channels[k]} onValueChange={(v) => togglePref("channels", k, v)}
              trackColor={{ true: brand.teal, false: "#D4E3E1" }} />
          </View>
        ))}
        <Text style={s.sub}>{prefs.note}</Text>
      </View>
    ) : null}
    </>
  );
}

const s = StyleSheet.create({
  card: {
    backgroundColor: "rgba(255,255,255,0.9)", borderRadius: 24, padding: 16, marginBottom: 18,
    borderWidth: 1, borderColor: "#FFFFFF",
  },
  title: { fontSize: 17, fontWeight: "800", color: fx.ink, marginBottom: 4 },
  row: { flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 12 },
  name: { fontSize: 15, fontWeight: "600", color: fx.ink },
  sub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2, lineHeight: 17 },
  input: {
    width: 96, textAlign: "right", fontSize: 15, fontWeight: "700", color: fx.ink,
    paddingVertical: 8, paddingHorizontal: 10, borderRadius: 10, backgroundColor: "#F4FAF9",
  },
  save: {
    marginTop: 4, height: 44, borderRadius: 14, alignItems: "center", justifyContent: "center",
    borderWidth: 1, borderColor: "rgba(0,125,119,0.3)",
  },
  saveText: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
  msg: { marginTop: 10, fontSize: 13, color: brand.tealDeep },
});
