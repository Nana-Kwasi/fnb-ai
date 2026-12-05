/**
 * Profile and security, as on the bank's app:
 *
 *   Settings     Personal details · Face ID · Change passcode · Registered devices · Block profile
 *   Profile      name, National ID, email, phone, address — read-only; changes go through a branch
 *   Passcode     current (or password the first time) → new → confirm, on the teal keypad
 */
import React, { useCallback, useEffect, useState } from "react";
import { ActivityIndicator, Modal, Pressable, StyleSheet, Switch, Text, TextInput, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import { useAuth } from "../context/AuthContext";
import { blockProfile, getDevices, getProfile, getProtection, removeDevice, setPasscode } from "../api";
import { GlowButton, fx } from "../components/Fintech";
import GlassModal from "../components/GlassModal";
import PasscodePad from "../components/PasscodePad";
import { authenticate, biometricAvailable, biometricEnabled, setBiometricEnabled } from "../biometric";
import { setPasscodeEnabled } from "../passcode";
import { brand } from "../theme";
import { Sheet } from "./Services4";

function Row({ icon, title, sub, onPress, right, danger, last }) {
  return (
    <Pressable onPress={onPress} disabled={!onPress} style={({ pressed }) => [s.row, !last && s.line, pressed && { backgroundColor: "rgba(0,169,172,0.05)" }]}>
      {danger ? (
        <View style={[s.icon, { backgroundColor: "rgba(229,92,30,0.12)" }]}><Ionicons name={icon} size={21} color="#E2571E" /></View>
      ) : (
        <LinearGradient colors={["#3FB7B4", "#1E8F95"]} style={s.icon}><Ionicons name={icon} size={20} color="#FFFFFF" /></LinearGradient>
      )}
      <View style={{ flex: 1 }}>
        <Text style={s.title}>{title}</Text>
        {sub ? <Text style={s.sub}>{sub}</Text> : null}
      </View>
      {right !== undefined ? right : onPress ? <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} /> : null}
    </Pressable>
  );
}
const Card = ({ children }) => <View style={s.card}>{children}</View>;

function Detail({ label, title, value }) {
  return (
    <>
      <Text style={s.group}>{label}</Text>
      <Card>
        <View style={{ padding: 16 }}>
          <Text style={s.title}>{title}</Text>
          <Text style={s.value}>{value || "Not on file"}</Text>
        </View>
      </Card>
    </>
  );
}
const fmtCard = (c) => (c && /^GHA\d{10}$/.test(c.replace(/-/g, "")) ? `GHA-${c.replace(/\D/g, "").slice(0, 9)}-${c.replace(/\D/g, "").slice(9)}` : c);

/** Create or change the passcode. */
export function ChangePasscode({ visible, hasPasscode, onClose, onDone }) {
  const { authHeader } = useAuth();
  const [step, setStep] = useState("start"); // password | current | new | confirm | done
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [fresh, setFresh] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  // Whether a passcode existed when the screen opened. It must not change mid-flow: creating one
  // reloads the profile (has_passcode becomes true), which would otherwise restart this screen.
  const [hadPasscode, setHadPasscode] = useState(hasPasscode);
  useEffect(() => {
    if (visible) {
      setHadPasscode(hasPasscode);
      setStep(hasPasscode ? "current" : "password"); setCurrent(""); setPassword(""); setFresh(""); setErr("");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible]);
  const weak = (c) => (new Set(c).size === 1 ? "Don't use the same digit five times"
    : "0123456789".includes(c) || "9876543210".includes(c) ? "Don't use digits in a row, like 12345" : "");

  const submit = async (confirm) => {
    if (confirm !== fresh) { setStep("new"); return "Those didn't match. Start again."; }
    try {
      await setPasscode(authHeader, hadPasscode ? { current_passcode: current, new_passcode: fresh } : { password, new_passcode: fresh });
      await setPasscodeEnabled(true);
      setStep("done");
      onDone?.();
      return null;
    } catch (e) {
      if (e?.status === 401 && hadPasscode) { setStep("current"); }
      if (e?.status === 401 && !hadPasscode) { setErr(e?.message || "That password is wrong"); setStep("password"); return null; }
      if (e?.status === 423) { await setPasscodeEnabled(false); onClose(); }
      return e?.message || "Couldn't save your passcode";
    }
  };

  return (
    <Modal visible={visible} animationType="slide" presentationStyle="fullScreen" onRequestClose={onClose}>
      {step === "password" ? (
        <View style={s.pwWrap}>
          <LinearGradient colors={["#0B8A8A", "#006E70", "#005A5C"]} style={StyleSheet.absoluteFill} />
          <Pressable onPress={onClose} hitSlop={12} style={s.pwClose}><Ionicons name="close" size={22} color="#FFFFFF" /></Pressable>
          <Text style={s.pwTitle}>Create a passcode</Text>
          <Text style={s.pwSub}>First, confirm it's you with your password.</Text>
          <TextInput style={s.pwInput} value={password} onChangeText={setPassword} secureTextEntry autoCapitalize="none"
            placeholder="Password" placeholderTextColor="rgba(255,255,255,0.6)" maxLength={128} />
          {err ? <Text style={s.pwErr}>{err}</Text> : null}
          <GlowButton tone="light" label="Continue" busy={busy} disabled={password.length < 4} style={{ marginTop: 18 }}
            onPress={() => { setErr(""); setBusy(false); setStep("new"); }} />
        </View>
      ) : step === "done" ? (
        <View style={[s.pwWrap, { alignItems: "center" }]}>
          <LinearGradient colors={["#0B8A8A", "#006E70", "#005A5C"]} style={StyleSheet.absoluteFill} />
          <View style={s.okRing}><Ionicons name="checkmark" size={44} color="#FFFFFF" /></View>
          <Text style={[s.pwTitle, { textAlign: "center" }]}>{hadPasscode ? "Passcode changed" : "Passcode created"}</Text>
          <Text style={[s.pwSub, { textAlign: "center" }]}>Use it to open the app. Never share it — the bank will never ask for it.</Text>
          <GlowButton tone="light" label="Done" style={{ marginTop: 26, alignSelf: "stretch" }} onPress={onClose} />
        </View>
      ) : (
        <PasscodePad
          resetKey={step}
          onClose={onClose}
          title={step === "current" ? "What is your current passcode?" : step === "new" ? "Create your new passcode" : "Confirm your new passcode"}
          subtitle={step === "current" ? "Your passcode is a 5-digit identification code you normally use for signing in to your app"
            : step === "new" ? "Avoid your birthday, repeated digits or 12345" : "Enter the same 5 digits again"}
          onComplete={async (code) => {
            if (step === "current") { setCurrent(code); setStep("new"); return null; }
            if (step === "new") {
              const w = weak(code);
              if (w) return w;
              if (hadPasscode && code === current) return "Choose a passcode different from your current one";
              setFresh(code); setStep("confirm"); return null;
            }
            return submit(code);
          }}
        />
      )}
    </Modal>
  );
}

export default function ProfileSecurity({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [profile, setProfile] = useState(null);
  const [view, setView] = useState(null); // details | devices
  const [modal, setModal] = useState(null); // passcode | block
  const [bioOk, setBioOk] = useState(false);
  const [bioOn, setBioOn] = useState(false);
  const [devices, setDevices] = useState([]);
  const [blocked, setBlocked] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  const load = useCallback(() => {
    if (!authHeader) return;
    getProfile(authHeader).then(setProfile).catch(() => {});
    getDevices(authHeader).then((d) => setDevices(d.devices || [])).catch(() => {});
    getProtection(authHeader).then(setBlocked).catch(() => {});
  }, [authHeader]);
  useEffect(() => {
    if (!visible) return;
    setView(null); setMsg(""); load();
    biometricAvailable().then(setBioOk);
    biometricEnabled().then(setBioOn);
  }, [visible, load]);

  const toggleBio = async (on) => {
    if (on && !(await authenticate("Turn on Face ID"))) return;
    await setBiometricEnabled(on);
    setBioOn(on);
  };
  const block = async () => {
    setBusy(true);
    try { await blockProfile(authHeader); setModal(null); setMsg("Your profile is blocked. No money can leave your accounts. To unblock it, call 0800 770 522."); load(); }
    catch (e) { setMsg(e?.message || "Couldn't block your profile"); setModal(null); }
    finally { setBusy(false); }
  };
  const addr = profile?.address;

  return (
    <Sheet visible={visible} title={view === "details" ? "Profile" : view === "devices" ? "Registered devices" : "Settings"}
      onClose={() => (view ? setView(null) : onClose())}>
      {view === "details" ? (
        <>
          <Text style={s.bigName}>{profile?.full_name}</Text>
          <Detail label="Identification" title="National ID" value={fmtCard(profile?.national_id)} />
          <Detail label="Email addresses" title="Personal (Primary)" value={profile?.email} />
          <Detail label="Phone numbers" title="Mobile (Primary)" value={profile?.phone} />
          <Detail label="Addresses" title="Personal (Primary)"
            value={addr ? [addr.line, addr.digital, addr.city, addr.country].filter(Boolean).join("\n") : null} />
          <Text style={s.note}>To change these details, visit any First National Bank branch with your Ghana Card — it keeps your account safe from anyone pretending to be you.</Text>
        </>
      ) : view === "devices" ? (
        <>
          <Text style={s.note}>Phones signed in to your profile. Remove any you don't recognise, then change your password.</Text>
          <Card>
            {devices.map((d, i) => (
              <Row key={d.id} icon="phone-portrait-outline" title={`${d.name}${d.this_device ? " · this phone" : ""}`}
                sub={`Last used ${new Date(d.last_seen).toLocaleString()}`} last={i === devices.length - 1}
                right={d.this_device ? null : (
                  <Pressable onPress={() => removeDevice(authHeader, d.id).then(load)} hitSlop={8} style={s.remove}><Text style={s.removeText}>Remove</Text></Pressable>
                )} />
            ))}
          </Card>
        </>
      ) : (
        <>
          <Card>
            <Row icon="person-outline" title="Personal details" sub={profile?.full_name} last onPress={() => setView("details")} />
          </Card>
          <Text style={s.group}>Security</Text>
          <Card>
            <Row icon="scan-outline" title="Face ID" sub={bioOk ? "For biometric approvals and authentication" : "Not set up on this phone"}
              right={<Switch value={bioOn} disabled={!bioOk} onValueChange={toggleBio} trackColor={{ true: brand.teal, false: "#D4E3E1" }} />} />
            <Row icon="keypad-outline" title={profile?.has_passcode ? "Change passcode" : "Create passcode"}
              sub={profile?.has_passcode ? "Create a new passcode to secure your account" : "Open the app with 5 digits instead of your password"}
              onPress={() => setModal("passcode")} />
            <Row icon="laptop-outline" title="Registered devices" sub="View and manage your registered devices" last onPress={() => setView("devices")} />
          </Card>
          <Card>
            <Row icon="ban-outline" title={blocked?.protected ? "Profile blocked" : "Block profile"} danger last
              sub={blocked?.protected ? "Call 0800 770 522 to unblock" : "Stop all money leaving your accounts"}
              onPress={blocked?.protected ? undefined : () => setModal("block")} />
          </Card>
          {msg ? <Text style={s.msg}>{msg}</Text> : null}
        </>
      )}

      <ChangePasscode visible={modal === "passcode"} hasPasscode={!!profile?.has_passcode} onClose={() => setModal(null)} onDone={load} />
      <GlassModal visible={modal === "block"} title="Block your profile?" onClose={() => setModal(null)}
        footer={<GlowButton label="Block profile" busy={busy} onPress={block} />}>
        <Text style={s.blockText}>Use this if your phone is lost or you think someone else has your details.</Text>
        {["No money can leave any of your accounts — payments, transfers, airtime and cash withdrawals all stop.",
          "Money can still come in.",
          "For your safety it can't be undone in the app. Call 0800 770 522 to unblock it."].map((t) => (
          <View key={t} style={s.bullet}><Ionicons name="ellipse" size={6} color={fx.inkSoft} style={{ marginTop: 8 }} /><Text style={s.bulletText}>{t}</Text></View>
        ))}
      </GlassModal>
      {!profile && visible ? <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 20 }} /> : null}
    </Sheet>
  );
}

const s = StyleSheet.create({
  card: {
    backgroundColor: "rgba(255,255,255,0.7)", borderRadius: 24, marginBottom: 14, overflow: "hidden",
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: "#00585A", shadowOpacity: 0.07, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 2,
  },
  row: { flexDirection: "row", alignItems: "center", gap: 14, paddingHorizontal: 16, paddingVertical: 15 },
  line: { borderBottomWidth: 1, borderBottomColor: "rgba(0,125,119,0.07)" },
  icon: { width: 44, height: 44, borderRadius: 14, alignItems: "center", justifyContent: "center" },
  title: { fontSize: 16, fontWeight: "700", color: fx.ink },
  sub: { fontSize: 13, color: fx.inkSoft, marginTop: 2, lineHeight: 18 },
  value: { fontSize: 15.5, color: fx.ink, marginTop: 4, lineHeight: 22 },
  group: { fontSize: 13.5, fontWeight: "600", color: fx.inkSoft, marginBottom: 8, marginLeft: 6, marginTop: 4 },
  bigName: { fontSize: 28, fontWeight: "800", color: fx.ink, textAlign: "center", marginVertical: 14, letterSpacing: -0.4 },
  note: { fontSize: 13, color: fx.inkSoft, lineHeight: 19, marginBottom: 12, marginHorizontal: 4 },
  msg: { fontSize: 14, color: brand.tealDeep, fontWeight: "600", marginHorizontal: 4 },
  remove: { paddingHorizontal: 12, paddingVertical: 7, borderRadius: 12, backgroundColor: "rgba(179,57,46,0.08)" },
  removeText: { color: "#B3392E", fontWeight: "700", fontSize: 13 },
  blockText: { fontSize: 15, color: fx.ink, lineHeight: 22, marginBottom: 8 },
  bullet: { flexDirection: "row", gap: 10, marginTop: 6 },
  bulletText: { flex: 1, fontSize: 14, color: fx.ink, lineHeight: 20 },
  pwWrap: { flex: 1, padding: 24, paddingTop: 110 },
  pwClose: { position: "absolute", top: 60, left: 20, width: 40, height: 40, borderRadius: 20, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(255,255,255,0.14)" },
  pwTitle: { color: "#FFFFFF", fontSize: 28, fontWeight: "800", letterSpacing: -0.4 },
  pwSub: { color: "rgba(255,255,255,0.85)", fontSize: 15, marginTop: 8, lineHeight: 21 },
  pwInput: {
    marginTop: 26, fontSize: 17, color: "#FFFFFF", padding: 16, borderRadius: 18,
    backgroundColor: "rgba(255,255,255,0.14)", borderWidth: 1, borderColor: "rgba(255,255,255,0.35)",
  },
  pwErr: { color: "#FFE1B3", fontWeight: "700", marginTop: 10 },
  okRing: { width: 96, height: 96, borderRadius: 48, borderWidth: 2, borderColor: "rgba(255,255,255,0.8)", alignItems: "center", justifyContent: "center", marginBottom: 20, marginTop: 60 },
});
