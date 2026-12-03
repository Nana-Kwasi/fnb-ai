/**
 * Getting into the app without a branch visit.
 *
 * OpenAccountScreen — new customers: details and Ghana Card → code to the phone → selfie →
 * username and password. Each step is saved on the server; the app keeps the application id and
 * resume token on this phone, so closing the app half-way carries on where it stopped.
 *
 * EnrolScreen — existing customers without the app: account number + the phone on file → code →
 * choose a password.
 */
import React, { useEffect, useRef, useState } from "react";
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import * as SecureStore from "expo-secure-store";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  enrolComplete,
  enrolStart,
  onboardingComplete,
  onboardingIdentity,
  onboardingResume,
  onboardingVerifyPhone,
  openAccountStart,
} from "../api";
import { Screen } from "../components/Glass";
import { GlowButton, StepProgress, fx } from "../components/Fintech";
import { brand } from "../theme";

const SAVED = "fnb_onboarding";
const PRODUCTS = [["SMART", "Smart Account"], ["GOLD", "Gold Lifestyle"], ["LIFESTART", "Lifestart Student"], ["FUTURE_FORWARD", "Future Forward (under 25)"]];
const STEPS = { STARTED: 2, PHONE_VERIFIED: 3, ID_CHECKED: 4 };
const TITLES = ["Your details", "Verify your phone", "Your photo", "Sign-in details"];

function Shell({ title, onBack, children }) {
  const insets = useSafeAreaInsets();
  return (
    <Screen>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
        <View style={[s.head, { paddingTop: insets.top + 6 }]}>
          <Pressable onPress={onBack} hitSlop={12}><Ionicons name="arrow-back" size={24} color={fx.ink} /></Pressable>
          <Text style={s.headTitle}>{title}</Text>
          <View style={{ width: 24 }} />
        </View>
        <ScrollView contentContainerStyle={{ padding: 18, paddingBottom: insets.bottom + 30 }} keyboardShouldPersistTaps="handled">
          {children}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const Field = ({ label, ...props }) => (
  <View style={{ marginTop: 12 }}>
    <Text style={s.label}>{label}</Text>
    <TextInput style={s.input} placeholderTextColor="#9BB3B1" {...props} />
  </View>
);

export function OpenAccountScreen({ onBack, onDone }) {
  const [step, setStep] = useState(1);
  const [app, setApp] = useState(null); // {application_id, resume_token}
  const [saved, setSaved] = useState(null);
  const [f, setF] = useState({ full_name: "", phone: "", email: "", date_of_birth: "", ghana_card: "GHA-", product: "SMART" });
  const [code, setCode] = useState("");
  const [testCode, setTestCode] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [done, setDone] = useState(null);
  const cam = useRef(null);
  const [camPerm, setCamPerm] = useState(null);
  let CameraView = null;
  try {
    CameraView = require("expo-camera").CameraView;
  } catch {
    CameraView = null;
  }

  useEffect(() => {
    SecureStore.getItemAsync(SAVED).then((v) => v && setSaved(JSON.parse(v))).catch(() => {});
  }, []);
  useEffect(() => {
    if (step === 3) {
      require("expo-camera").Camera.requestCameraPermissionsAsync().then((p) => setCamPerm(p.granted)).catch(() => setCamPerm(false));
    }
  }, [step]);

  const run = async (fn) => {
    setBusy(true);
    setErr("");
    try {
      await fn();
    } catch (e) {
      setErr(e?.message || "Something went wrong");
    } finally {
      setBusy(false);
    }
  };
  const remember = (a) => SecureStore.setItemAsync(SAVED, JSON.stringify({ application_id: a.application_id, resume_token: a.resume_token, kind: "OPEN" }));

  const resume = () => run(async () => {
    const r = await onboardingResume(saved.application_id, saved.resume_token);
    setApp(saved);
    setF((x) => ({ ...x, ...(r.data || {}) }));
    setTestCode(r.test_code || "");
    setStep(STEPS[r.status] || 1);
    setSaved(null);
  });
  const start = () => run(async () => {
    const r = await openAccountStart(f);
    const a = { application_id: r.application_id, resume_token: r.resume_token };
    await remember(a);
    setApp(a);
    setTestCode(r.test_code || "");
    setStep(2);
  });
  const verify = () => run(async () => {
    await onboardingVerifyPhone(app.application_id, { resume_token: app.resume_token, code });
    setStep(3);
  });
  const photo = () => run(async () => {
    const pic = await cam.current?.takePictureAsync({ base64: true, quality: 0.4 });
    if (!pic?.base64) throw new Error("Couldn't take the photo — try again");
    await onboardingIdentity(app.application_id, { resume_token: app.resume_token, image_base64: pic.base64 });
    setStep(4);
  });
  const finish = () => run(async () => {
    const r = await onboardingComplete(app.application_id, { resume_token: app.resume_token, username, password });
    await SecureStore.deleteItemAsync(SAVED);
    setDone(r);
  });

  if (done) {
    return (
      <Shell title="Account open" onBack={onBack}>
        <View style={s.okIcon}><Ionicons name="checkmark" size={36} color="#FFFFFF" /></View>
        <Text style={s.big}>Welcome to First National Bank</Text>
        <Text style={s.p}>Your {done.product} is open: {done.account_id}. Sign in as {done.username} and fund it by MoMo top-up or a transfer.</Text>
        {done.kyc?.provider === "sandbox" ? <Text style={s.note}>{done.kyc.note}</Text> : null}
        <GlowButton label="Sign in" style={{ marginTop: 18 }} onPress={() => onDone?.(done.username)} />
      </Shell>
    );
  }

  return (
    <Shell title="Open an account" onBack={onBack}>
      <StepProgress title={TITLES[step - 1]} step={step} total={4} />
      {saved && step === 1 ? (
        <Pressable style={s.resume} onPress={resume}>
          <Ionicons name="play-forward-outline" size={20} color={brand.tealDeep} />
          <Text style={s.resumeText}>Continue the application you started</Text>
        </Pressable>
      ) : null}

      {step === 1 ? (
        <>
          <Field label="Full name (as on your Ghana Card)" value={f.full_name} onChangeText={(t) => setF({ ...f, full_name: t })} />
          <Field label="Ghana Card number" value={f.ghana_card} autoCapitalize="characters" onChangeText={(t) => setF({ ...f, ghana_card: t })} placeholder="GHA-123456789-0" />
          <Field label="Date of birth (YYYY-MM-DD)" value={f.date_of_birth} onChangeText={(t) => setF({ ...f, date_of_birth: t })} placeholder="1995-04-12" />
          <Field label="Mobile number" value={f.phone} keyboardType="phone-pad" onChangeText={(t) => setF({ ...f, phone: t })} placeholder="0244 123 456" />
          <Field label="Email (optional)" value={f.email} autoCapitalize="none" keyboardType="email-address" onChangeText={(t) => setF({ ...f, email: t })} />
          <Text style={[s.label, { marginTop: 14 }]}>Account</Text>
          <View style={s.chips}>
            {PRODUCTS.map(([k, l]) => (
              <Pressable key={k} onPress={() => setF({ ...f, product: k })} style={[s.chip, f.product === k && s.chipOn]}>
                <Text style={[s.chipText, f.product === k && { color: "#FFFFFF" }]}>{l}</Text>
              </Pressable>
            ))}
          </View>
          <GlowButton label="Continue" style={{ marginTop: 18 }} busy={busy} disabled={!f.full_name || f.ghana_card.length < 15 || !f.date_of_birth || f.phone.length < 10} onPress={start} />
        </>
      ) : step === 2 ? (
        <>
          <Text style={s.p}>We sent a 6-digit code to {f.phone}.{testCode ? ` Test code: ${testCode}` : ""}</Text>
          <Field label="Code" value={code} keyboardType="number-pad" onChangeText={(t) => setCode(t.replace(/\D/g, "").slice(0, 6))} />
          <GlowButton label="Verify" style={{ marginTop: 18 }} busy={busy} disabled={code.length !== 6} onPress={verify} />
        </>
      ) : step === 3 ? (
        <>
          <Text style={s.p}>Take a clear photo of your face. We compare it with your Ghana Card record.</Text>
          {camPerm === false ? <Text style={s.err}>Allow camera access in Settings to continue.</Text> : CameraView ? (
            <View style={s.camera}><CameraView ref={cam} style={StyleSheet.absoluteFill} facing="front" /></View>
          ) : null}
          <GlowButton label="Take photo" style={{ marginTop: 18 }} busy={busy} disabled={!camPerm} onPress={photo} />
        </>
      ) : (
        <>
          <Field label="Choose a username" value={username} autoCapitalize="none" onChangeText={setUsername} />
          <Field label="Choose a password (8+ characters, letters and numbers)" value={password} secureTextEntry onChangeText={setPassword} />
          <GlowButton label="Open my account" style={{ marginTop: 18 }} busy={busy} disabled={username.length < 4 || password.length < 8} onPress={finish} />
        </>
      )}
      {err ? <Text style={s.err}>{err}</Text> : null}
      <Text style={s.note}>Your progress is saved on this phone — you can stop and come back.</Text>
    </Shell>
  );
}

export function EnrolScreen({ onBack, onDone }) {
  const [account, setAccount] = useState("");
  const [phone, setPhone] = useState("");
  const [app, setApp] = useState(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [done, setDone] = useState(null);
  const run = async (fn) => {
    setBusy(true); setErr("");
    try { await fn(); } catch (e) { setErr(e?.message || "Something went wrong"); } finally { setBusy(false); }
  };
  if (done) {
    return (
      <Shell title="You're set up" onBack={onBack}>
        <View style={s.okIcon}><Ionicons name="checkmark" size={36} color="#FFFFFF" /></View>
        <Text style={s.big}>The app is ready</Text>
        <Text style={s.p}>Sign in with your username {done.username} and the password you just chose.</Text>
        <GlowButton label="Sign in" style={{ marginTop: 18 }} onPress={() => onDone?.(done.username)} />
      </Shell>
    );
  }
  return (
    <Shell title="I already bank with FNB" onBack={onBack}>
      <StepProgress title={app ? "Confirm it's you" : "Find your account"} step={app ? 2 : 1} total={2} />
      {!app ? (
        <>
          <Field label="Account number" value={account} autoCapitalize="none" onChangeText={setAccount} />
          <Field label="Mobile number registered with the bank" value={phone} keyboardType="phone-pad" onChangeText={setPhone} />
          <GlowButton label="Send me a code" style={{ marginTop: 18 }} busy={busy} disabled={!account || phone.length < 10}
            onPress={() => run(async () => setApp(await enrolStart({ account_number: account, phone })))} />
        </>
      ) : (
        <>
          <Text style={s.p}>We sent a code to {phone}.{app.test_code ? ` Test code: ${app.test_code}` : ""}</Text>
          <Field label="Code" value={code} keyboardType="number-pad" onChangeText={(t) => setCode(t.replace(/\D/g, "").slice(0, 6))} />
          <Field label="Choose a password (8+ characters, letters and numbers)" value={password} secureTextEntry onChangeText={setPassword} />
          <GlowButton label="Finish" style={{ marginTop: 18 }} busy={busy} disabled={code.length !== 6 || password.length < 8}
            onPress={() => run(async () => setDone(await enrolComplete(app.application_id, { resume_token: app.resume_token, code, password })))} />
        </>
      )}
      {err ? <Text style={s.err}>{err}</Text> : null}
      <Text style={s.note}>Phone number changed? Visit a branch to update it first — we only send codes to the number on file.</Text>
    </Shell>
  );
}

const s = StyleSheet.create({
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 10 },
  headTitle: { flex: 1, textAlign: "center", fontSize: 20, fontWeight: "700", color: fx.ink },
  label: { fontSize: 14, fontWeight: "600", color: fx.inkSoft, marginBottom: 6 },
  input: { fontSize: 16, color: fx.ink, paddingVertical: 13, paddingHorizontal: 14, borderRadius: 14, backgroundColor: "rgba(255,255,255,0.95)", borderWidth: 1, borderColor: "rgba(11,31,30,0.08)" },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: { paddingHorizontal: 12, paddingVertical: 9, borderRadius: 12, backgroundColor: "rgba(255,255,255,0.9)", borderWidth: 1, borderColor: "rgba(11,31,30,0.08)" },
  chipOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  chipText: { fontSize: 14, fontWeight: "600", color: fx.ink },
  p: { fontSize: 15, color: fx.ink, lineHeight: 22, marginTop: 6 },
  note: { fontSize: 12.5, color: fx.inkSoft, marginTop: 16, lineHeight: 18 },
  err: { color: "#B3392E", fontSize: 14, marginTop: 12 },
  big: { fontSize: 26, fontWeight: "800", color: fx.ink, textAlign: "center", marginTop: 14 },
  okIcon: { alignSelf: "center", width: 70, height: 70, borderRadius: 35, backgroundColor: brand.teal, alignItems: "center", justifyContent: "center", marginTop: 20 },
  camera: { height: 340, borderRadius: 24, overflow: "hidden", backgroundColor: "#000", marginTop: 12 },
  resume: { flexDirection: "row", alignItems: "center", gap: 10, padding: 14, borderRadius: 16, backgroundColor: "#E6F6F4", marginBottom: 6 },
  resumeText: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
});
