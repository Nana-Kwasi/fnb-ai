/**
 * Getting into the app without a branch visit.
 *
 * OpenAccountScreen — new customers, the way banks in Ghana onboard digitally:
 *   1. Account & ID      account type, name, Ghana Card, date of birth, mobile number
 *   2. Verify phone      6-digit code sent to that number
 *   3. Your photo        selfie matched against the Ghana Card record (NIA)
 *   4. About you         gender, email, GhanaPost digital address, home address, work,
 *                        source of funds, income, reason for the account, next of kin
 *   5. Sign-in details   username and password
 * Each step is saved on the server; the app keeps the application id and resume token in the
 * phone's secure storage, so closing the app half-way carries on where it stopped.
 *
 * EnrolScreen — "Register for mobile banking": someone who already has an FNB account (opened at
 * a branch) proves it with the account number, the phone on file and the Ghana Card on file,
 * then a code, then chooses a password.
 */
import React, { useEffect, useMemo, useRef, useState } from "react";
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import * as SecureStore from "expo-secure-store";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  enrolComplete,
  enrolStart,
  onboardingComplete,
  onboardingIdentity,
  onboardingOptions,
  onboardingProfile,
  onboardingResume,
  onboardingVerifyPhone,
  openAccountStart,
} from "../api";
import { GlassIconButton, GlassPane, Screen } from "../components/Glass";
import { GlowButton, StepProgress, fx } from "../components/Fintech";
import { ListPickerSheet } from "../components/Pickers";
import FnbLogo from "../components/FnbLogo";
import { CreatePasscodeModal } from "../components/PasscodePad";
import { brand } from "../theme";
import {
  ageOn,
  checkCode,
  checkEmail,
  checkFullName,
  checkGhanaCard,
  checkGps,
  checkPassword,
  checkPhone,
  checkUsername,
  digits,
  formatGhanaCard,
  formatGps,
  formatPhone,
  isoDate,
  localPhone,
} from "../validate";

const SAVED = "fnb_onboarding";
const STEPS = { STARTED: 2, PHONE_VERIFIED: 3, ID_CHECKED: 4, PROFILE_DONE: 5 };
const TITLES = ["Account & ID", "Verify your phone", "Your photo", "About you", "Sign-in details"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const FALLBACK = {
  products: [
    { key: "SMART", label: "Smart Account" },
    { key: "GOLD", label: "Gold Lifestyle Cheque Account" },
    { key: "LIFESTART", label: "Lifestart Student Account" },
    { key: "FUTURE_FORWARD", label: "Future Forward Youth Account" },
  ],
  occupations: [], sources_of_funds: [], income_bands: [], purposes: [], relationships: [], genders: ["Female", "Male"],
};
const PRODUCT_NOTE = {
  SMART: "Everyday account · no minimum balance",
  GOLD: "Cheque account with lifestyle rewards",
  LIFESTART: "For students in tertiary education",
  FUTURE_FORWARD: "For young people under 25",
};

function Shell({ title, onBack, children }) {
  const insets = useSafeAreaInsets();
  return (
    <Screen>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
        <View style={[s.head, { paddingTop: insets.top + 6 }]}>
          <GlassIconButton icon="arrow-back" onPress={onBack} label="Back" />
          <Text style={s.headTitle} numberOfLines={1}>{title}</Text>
          <FnbLogo size={34} />
        </View>
        <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: insets.bottom + 40 }} keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag" showsVerticalScrollIndicator={false}>
          {children}
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

function Field({ label, error, hint, right, ...props }) {
  return (
    <View style={{ marginTop: 14 }}>
      <Text style={s.label}>{label}</Text>
      <View style={[s.inputWrap, error && s.inputBad]}>
        <TextInput style={s.input} placeholderTextColor="#9BB3B1" {...props} />
        {right}
      </View>
      {error ? <Text style={s.fieldErr}>{error}</Text> : hint ? <Text style={s.hint}>{hint}</Text> : null}
    </View>
  );
}

function Dropdown({ label, value, placeholder = "Choose", options, onChange, error, title, flex }) {
  const [open, setOpen] = useState(false);
  const cur = options.find((o) => o.key === value);
  return (
    <View style={[{ marginTop: 14 }, flex ? { flex } : null]}>
      {label ? <Text style={s.label}>{label}</Text> : null}
      <Pressable onPress={() => setOpen(true)} style={[s.inputWrap, s.dropdown, error && s.inputBad]}>
        <Text style={[s.dropText, !cur && { color: "#9BB3B1" }]} numberOfLines={1}>{cur ? cur.label : placeholder}</Text>
        <Ionicons name="chevron-down" size={18} color={fx.inkSoft} />
      </Pressable>
      {error ? <Text style={s.fieldErr}>{error}</Text> : null}
      <ListPickerSheet visible={open} title={title || label || placeholder} selectedKey={value} onClose={() => setOpen(false)}
        onPick={(o) => onChange(o.key)} options={options} searchable={options.length > 12} />
    </View>
  );
}

const asOptions = (list) => (list || []).map((x) => ({ key: x, label: x }));

function useOptions() {
  const [o, setO] = useState(FALLBACK);
  useEffect(() => {
    onboardingOptions().then(setO).catch(() => {});
  }, []);
  return o;
}

function ErrorBox({ text }) {
  if (!text) return null;
  return (
    <View style={s.errBox}>
      <Ionicons name="alert-circle" size={18} color="#B3392E" />
      <Text style={s.errText}>{text}</Text>
    </View>
  );
}

export function OpenAccountScreen({ onBack, onDone }) {
  const opts = useOptions();
  const [step, setStep] = useState(1);
  const [app, setApp] = useState(null);
  const [saved, setSaved] = useState(null);
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [notice, setNotice] = useState("");
  const [done, setDone] = useState(null);

  const [product, setProduct] = useState("SMART");
  const [name, setName] = useState("");
  const [card, setCard] = useState("GHA-");
  const [dobD, setDobD] = useState(null);
  const [dobM, setDobM] = useState(null);
  const [dobY, setDobY] = useState(null);
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [p, setP] = useState({ gender: null, email: "", gps: "", address: "", occupation: null, employer: "", source: null,
    income: null, purpose: null, nokName: "", nokRel: null, nokPhone: "" });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [agree, setAgree] = useState(false);

  const cam = useRef(null);
  const [camPerm, setCamPerm] = useState(null);
  const CameraView = useMemo(() => {
    try {
      return require("expo-camera").CameraView;
    } catch {
      return null;
    }
  }, []);

  useEffect(() => {
    SecureStore.getItemAsync(SAVED).then((v) => v && setSaved(JSON.parse(v))).catch(() => {});
  }, []);
  useEffect(() => {
    setTried(false);
    setErr("");
    if (step === 3) {
      require("expo-camera").Camera.requestCameraPermissionsAsync().then((r) => setCamPerm(r.granted)).catch(() => setCamPerm(false));
    }
  }, [step]);

  const dob = isoDate(dobY, dobM, dobD);
  const age = ageOn(dob);
  const e1 = {
    name: checkFullName(name),
    card: checkGhanaCard(card),
    dob: !dob ? (dobD && dobM && dobY ? "That date doesn't exist" : "Choose your date of birth")
      : age < 0 || age > 120 ? "Enter a real date of birth"
        : product === "FUTURE_FORWARD" && age >= 25 ? "Future Forward is for people under 25"
          : product !== "FUTURE_FORWARD" && age < 18 ? "You need to be 18 or older — or choose Future Forward" : "",
    phone: checkPhone(phone),
  };
  const salaried = p.occupation === "Salaried employee" || p.occupation === "Civil / public servant";
  const e4 = {
    gender: p.gender ? "" : "Choose one",
    email: checkEmail(p.email),
    gps: checkGps(p.gps),
    address: p.address.trim().length < 5 ? "Enter your house number and street or area" : "",
    occupation: p.occupation ? "" : "Choose your occupation",
    employer: salaried && p.employer.trim().length < 2 ? "Enter your employer's name" : "",
    source: p.source ? "" : "Choose one",
    income: p.income ? "" : "Choose one",
    purpose: p.purpose ? "" : "Choose one",
    nokName: checkFullName(p.nokName),
    nokRel: p.nokRel ? "" : "Choose one",
    nokPhone: checkPhone(p.nokPhone) || (localPhone(p.nokPhone) === localPhone(phone) ? "Your next of kin needs their own number" : ""),
  };
  const e5 = {
    username: checkUsername(username),
    password: checkPassword(password),
    password2: !password2 ? "Type it again" : password2 !== password ? "The passwords don't match" : "",
    agree: agree ? "" : "Please accept to continue",
  };
  const ok = (e) => Object.values(e).every((x) => !x);
  const show = (msg) => (tried ? msg : "");

  const run = async (fn) => {
    setBusy(true);
    setErr("");
    setNotice("");
    try {
      await fn();
    } catch (ex) {
      setErr(ex?.message || "Something went wrong");
    } finally {
      setBusy(false);
    }
  };
  const remember = (a) => SecureStore.setItemAsync(SAVED, JSON.stringify({ application_id: a.application_id, resume_token: a.resume_token }));

  const resume = () => run(async () => {
    const r = await onboardingResume(saved.application_id, saved.resume_token);
    const d = r.data || {};
    setApp(saved);
    if (d.full_name) setName(d.full_name);
    if (d.phone) setPhone(formatPhone(d.phone));
    if (d.product) setProduct(d.product);
    setStep(STEPS[r.status] || 1);
    setSaved(null);
  });
  const next1 = () => {
    setTried(true);
    if (!ok(e1)) return;
    run(async () => {
      const r = await openAccountStart({ full_name: name.trim(), ghana_card: card, date_of_birth: dob, phone: localPhone(phone), product });
      const a = { application_id: r.application_id, resume_token: r.resume_token };
      await remember(a);
      setApp(a);
      setStep(2);
    });
  };
  const next2 = () => {
    setTried(true);
    if (checkCode(code)) return;
    run(async () => {
      await onboardingVerifyPhone(app.application_id, { resume_token: app.resume_token, code: digits(code, 6) });
      setStep(3);
    });
  };
  const resend = () => run(async () => {
    await onboardingResume(app.application_id, app.resume_token);
    setNotice("A new code is on its way.");
  });
  const next3 = () => run(async () => {
    const pic = await cam.current?.takePictureAsync({ base64: true, quality: 0.5 });
    if (!pic?.base64) throw new Error("Couldn't take the photo — try again in good light");
    await onboardingIdentity(app.application_id, { resume_token: app.resume_token, image_base64: pic.base64 });
    setStep(4);
  });
  const next4 = () => {
    setTried(true);
    if (!ok(e4)) return;
    run(async () => {
      await onboardingProfile(app.application_id, {
        resume_token: app.resume_token, gender: p.gender, email: p.email.trim(), digital_address: p.gps,
        residential_address: p.address.trim(), occupation: p.occupation, employer: p.employer.trim(),
        source_of_funds: p.source, monthly_income: p.income, purpose: p.purpose,
        next_of_kin: { full_name: p.nokName.trim(), relationship: p.nokRel, phone: localPhone(p.nokPhone) },
      });
      setStep(5);
    });
  };
  const next5 = () => {
    setTried(true);
    if (!ok(e5)) return;
    run(async () => {
      const r = await onboardingComplete(app.application_id, { resume_token: app.resume_token, username: username.trim(), password });
      await SecureStore.deleteItemAsync(SAVED);
      setPassword("");
      setPassword2("");
      setDone(r);
    });
  };

  const years = useMemo(() => {
    const y = new Date().getFullYear();
    return Array.from({ length: 100 }, (_, i) => ({ key: y - i, label: String(y - i) }));
  }, []);

  if (done) {
    return (
      <Shell title="Account open" onBack={onBack}>
        <GlassPane tint="rgba(255,255,255,0.85)" style={{ marginTop: 20 }}>
          <View style={s.okIcon}><Ionicons name="checkmark" size={36} color="#FFFFFF" /></View>
          <Text style={s.big}>Welcome to First National Bank</Text>
          <Text style={[s.p, { textAlign: "center" }]}>Your {done.product} is open.</Text>
          <View style={s.doneBox}>
            <View style={s.kv}><Text style={s.k}>Account number</Text><Text style={s.v}>{done.account_id}</Text></View>
            <View style={s.kv}><Text style={s.k}>Username</Text><Text style={s.v}>{done.username}</Text></View>
          </View>
          <Text style={[s.note, { marginTop: 12 }]}>Add money by MoMo top-up or a transfer. Collect your debit card at any branch.</Text>
          <GlowButton label="Sign in" style={{ marginTop: 18 }} onPress={() => onDone?.(done.username)} />
        </GlassPane>
      </Shell>
    );
  }

  const productOpts = (opts.products || []).map((x) => ({ key: x.key, label: x.label, sub: PRODUCT_NOTE[x.key] }));

  return (
    <Shell title="Open an account" onBack={onBack}>
      <StepProgress title={TITLES[step - 1]} step={step} total={5} />
      {saved && step === 1 ? (
        <Pressable style={s.resume} onPress={resume}>
          <Ionicons name="play-forward-outline" size={20} color={brand.tealDeep} />
          <Text style={s.resumeText}>Continue the application you started</Text>
        </Pressable>
      ) : null}

      {step === 1 ? (
        <GlassPane tint="rgba(255,255,255,0.75)">
          <Dropdown label="Account type" value={product} options={productOpts} onChange={setProduct} title="Choose an account" />
          <Text style={s.hint}>{PRODUCT_NOTE[product]}</Text>
          <Field label="Full name (exactly as on your Ghana Card)" value={name}
            onChangeText={(t) => setName(t.replace(/[^A-Za-zÀ-ÿ' -]/g, "").slice(0, 120))}
            autoCapitalize="words" autoComplete="name" error={show(e1.name)} />
          <Field label="Ghana Card number" value={card} onChangeText={(t) => setCard(formatGhanaCard(t))}
            keyboardType="number-pad" maxLength={15} error={show(e1.card)} hint="GHA-123456789-0" />
          <Text style={[s.label, { marginTop: 14, marginBottom: -8 }]}>Date of birth</Text>
          <View style={{ flexDirection: "row", gap: 8 }}>
            <Dropdown value={dobD} placeholder="Day" title="Day" flex={0.8}
              options={Array.from({ length: 31 }, (_, i) => ({ key: i + 1, label: String(i + 1) }))} onChange={setDobD} />
            <Dropdown value={dobM} placeholder="Month" title="Month" flex={1.4}
              options={MONTHS.map((m, i) => ({ key: i + 1, label: m }))} onChange={setDobM} />
            <Dropdown value={dobY} placeholder="Year" title="Year" flex={1} options={years} onChange={setDobY} />
          </View>
          {show(e1.dob) ? <Text style={s.fieldErr}>{e1.dob}</Text> : null}
          <Field label="Mobile number" value={phone} onChangeText={(t) => setPhone(formatPhone(t))} keyboardType="phone-pad"
            placeholder="024 123 4567" autoComplete="tel" error={show(e1.phone)} hint="We'll send a code to this number" />
          <GlowButton label="Continue" style={{ marginTop: 20 }} busy={busy} onPress={next1} />
        </GlassPane>
      ) : step === 2 ? (
        <GlassPane tint="rgba(255,255,255,0.75)">
          <Text style={s.p}>Enter the 6-digit code we sent by SMS to {phone || "your phone"}.</Text>
          <Field label="Code" value={code} onChangeText={(t) => setCode(digits(t, 6))} keyboardType="number-pad"
            textContentType="oneTimeCode" autoComplete="sms-otp" maxLength={6} error={show(checkCode(code))} />
          <GlowButton label="Verify" style={{ marginTop: 20 }} busy={busy} onPress={next2} />
          <Pressable onPress={resend} style={s.linkBtn} disabled={busy}><Text style={s.link}>Send a new code</Text></Pressable>
          {notice ? <Text style={[s.hint, { textAlign: "center" }]}>{notice}</Text> : null}
        </GlassPane>
      ) : step === 3 ? (
        <GlassPane tint="rgba(255,255,255,0.75)">
          <Text style={s.p}>Take a clear photo of your face — no hat or glasses, in good light. We match it with your Ghana Card record.</Text>
          {camPerm === false ? <Text style={s.fieldErr}>Allow camera access in Settings to continue.</Text> : CameraView ? (
            <View style={s.camera}>
              <CameraView ref={cam} style={StyleSheet.absoluteFill} facing="front" />
              <View pointerEvents="none" style={s.faceOval} />
            </View>
          ) : null}
          <GlowButton label="Take photo" icon="camera-outline" style={{ marginTop: 18 }} busy={busy} disabled={!camPerm} onPress={next3} />
        </GlassPane>
      ) : step === 4 ? (
        <>
          <GlassPane tint="rgba(255,255,255,0.75)">
            <Text style={s.section}>Contact and address</Text>
            <Dropdown label="Gender" value={p.gender} options={asOptions(opts.genders)} onChange={(v) => setP({ ...p, gender: v })} error={show(e4.gender)} />
            <Field label="Email (optional)" value={p.email} onChangeText={(t) => setP({ ...p, email: t.trim().slice(0, 120) })}
              autoCapitalize="none" keyboardType="email-address" autoComplete="email" error={show(e4.email)} />
            <Field label="GhanaPost digital address" value={p.gps} onChangeText={(t) => setP({ ...p, gps: formatGps(t) })}
              autoCapitalize="characters" placeholder="GA-123-4567" maxLength={12} error={show(e4.gps)} hint="Find it in the GhanaPost GPS app" />
            <Field label="Home address (house number, street, area, town)" value={p.address}
              onChangeText={(t) => setP({ ...p, address: t.slice(0, 160) })} error={show(e4.address)} />
          </GlassPane>
          <GlassPane tint="rgba(255,255,255,0.75)">
            <Text style={s.section}>Work and money</Text>
            <Dropdown label="Occupation" value={p.occupation} options={asOptions(opts.occupations)} onChange={(v) => setP({ ...p, occupation: v })} error={show(e4.occupation)} />
            {salaried || p.occupation === "Business owner" ? (
              <Field label={salaried ? "Employer" : "Business name"} value={p.employer} onChangeText={(t) => setP({ ...p, employer: t.slice(0, 120) })}
                error={show(e4.employer)} />
            ) : null}
            <Dropdown label="Main source of funds" value={p.source} options={asOptions(opts.sources_of_funds)} onChange={(v) => setP({ ...p, source: v })} error={show(e4.source)} />
            <Dropdown label="Monthly income" value={p.income} options={asOptions(opts.income_bands)} onChange={(v) => setP({ ...p, income: v })} error={show(e4.income)} />
            <Dropdown label="Main reason for the account" value={p.purpose} options={asOptions(opts.purposes)} onChange={(v) => setP({ ...p, purpose: v })} error={show(e4.purpose)} />
          </GlassPane>
          <GlassPane tint="rgba(255,255,255,0.75)">
            <Text style={s.section}>Next of kin</Text>
            <Text style={s.hint}>Someone we can contact in an emergency.</Text>
            <Field label="Full name" value={p.nokName} onChangeText={(t) => setP({ ...p, nokName: t.replace(/[^A-Za-zÀ-ÿ' -]/g, "").slice(0, 120) })}
              autoCapitalize="words" error={show(e4.nokName)} />
            <Dropdown label="Relationship" value={p.nokRel} options={asOptions(opts.relationships)} onChange={(v) => setP({ ...p, nokRel: v })} error={show(e4.nokRel)} />
            <Field label="Their mobile number" value={p.nokPhone} onChangeText={(t) => setP({ ...p, nokPhone: formatPhone(t) })}
              keyboardType="phone-pad" placeholder="024 123 4567" error={show(e4.nokPhone)} />
          </GlassPane>
          <GlowButton label="Continue" busy={busy} onPress={next4} />
        </>
      ) : (
        <GlassPane tint="rgba(255,255,255,0.75)">
          <Field label="Choose a username" value={username} onChangeText={(t) => setUsername(t.replace(/[^a-zA-Z0-9_.]/g, "").slice(0, 30))}
            autoCapitalize="none" autoCorrect={false} autoComplete="username-new" error={show(e5.username)} hint="4–30 letters, numbers, dots or underscores" />
          <Field label="Choose a password" value={password} onChangeText={setPassword} secureTextEntry={!showPw} autoCapitalize="none"
            autoComplete="password-new" textContentType="newPassword" error={show(e5.password)} hint="8 or more characters, letters and numbers"
            right={(
              <Pressable onPress={() => setShowPw(!showPw)} hitSlop={10} style={{ paddingRight: 12 }}>
                <Ionicons name={showPw ? "eye-off-outline" : "eye-outline"} size={20} color={fx.inkSoft} />
              </Pressable>
            )} />
          <Field label="Type the password again" value={password2} onChangeText={setPassword2} secureTextEntry={!showPw} autoCapitalize="none"
            textContentType="newPassword" error={show(e5.password2)} />
          <Pressable style={s.agreeRow} onPress={() => setAgree(!agree)}>
            <View style={[s.check, agree && s.checkOn]}>{agree ? <Ionicons name="checkmark" size={16} color="#FFFFFF" /> : null}</View>
            <Text style={s.agreeText}>I confirm my details are true, and I accept First National Bank's account terms and privacy notice.</Text>
          </Pressable>
          {show(e5.agree) ? <Text style={s.fieldErr}>{e5.agree}</Text> : null}
          <GlowButton label="Open my account" style={{ marginTop: 18 }} busy={busy} onPress={next5} />
        </GlassPane>
      )}
      <ErrorBox text={err} />
      <View style={s.secure}>
        <Ionicons name="lock-closed" size={14} color={brand.tealDeep} />
        <Text style={s.note}>Your details are encrypted and saved securely, so you can stop and come back.</Text>
      </View>
    </Shell>
  );
}

export function EnrolScreen({ onBack, onDone }) {
  const [account, setAccount] = useState("");
  const [phone, setPhone] = useState("");
  const [card, setCard] = useState("GHA-");
  const [app, setApp] = useState(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [done, setDone] = useState(null);
  const show = (m) => (tried ? m : "");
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
  const e1 = {
    account: account.trim().length < 6 ? "Enter your account number" : "",
    card: checkGhanaCard(card),
    phone: checkPhone(phone),
  };
  const e2 = {
    code: checkCode(code),
    password: checkPassword(password),
    password2: password2 !== password ? "The passwords don't match" : "",
  };
  const start = () => {
    setTried(true);
    if (Object.values(e1).some(Boolean)) return;
    run(async () => {
      setApp(await enrolStart({ account_number: account.trim(), phone: localPhone(phone), ghana_card: card }));
      setTried(false);
    });
  };
  const [pcOpen, setPcOpen] = useState(false);
  const finish = () => {
    setTried(true);
    if (Object.values(e2).some(Boolean)) return;
    setPcOpen(true); // step 3: choose the 5-digit passcode
  };
  const finishWithPasscode = (passcode) => {
    setPcOpen(false);
    return run(async () => {
      setDone(await enrolComplete(app.application_id, { resume_token: app.resume_token, code: digits(code, 6), password, passcode }));
      setPassword("");
      setPassword2("");
    });
  };

  if (done) {
    return (
      <Shell title="You're registered" onBack={onBack}>
        <GlassPane tint="rgba(255,255,255,0.85)" style={{ marginTop: 20 }}>
          <View style={s.okIcon}><Ionicons name="checkmark" size={36} color="#FFFFFF" /></View>
          <Text style={s.big}>Mobile banking is ready</Text>
          <Text style={[s.p, { textAlign: "center" }]}>Sign in once with your username {done.username} and password. After that, open the app with your 5-digit passcode.</Text>
          <GlowButton label="Sign in" style={{ marginTop: 18 }} onPress={() => onDone?.(done.username)} />
        </GlassPane>
      </Shell>
    );
  }
  return (
    <Shell title="Register for mobile banking" onBack={onBack}>
      <StepProgress title={app ? "Confirm it's you" : "Your account"} step={app ? 2 : 1} total={3} />
      <GlassPane tint="rgba(255,255,255,0.75)">
        {!app ? (
          <>
            <Text style={s.p}>For customers who already have a First National Bank account. Use the details the bank holds for you.</Text>
            <Field label="Account number" value={account} onChangeText={(t) => setAccount(t.replace(/[^A-Za-z0-9-]/g, "").slice(0, 40))}
              autoCapitalize="none" autoCorrect={false} error={show(e1.account)} />
            <Field label="Ghana Card number" value={card} onChangeText={(t) => setCard(formatGhanaCard(t))} keyboardType="number-pad"
              maxLength={15} error={show(e1.card)} />
            <Field label="Mobile number registered with the bank" value={phone} onChangeText={(t) => setPhone(formatPhone(t))}
              keyboardType="phone-pad" placeholder="024 123 4567" error={show(e1.phone)} />
            <GlowButton label="Send me a code" style={{ marginTop: 20 }} busy={busy} onPress={start} />
          </>
        ) : (
          <>
            <Text style={s.p}>Enter the code we sent by SMS to {phone}, then choose a password.</Text>
            <Field label="Code" value={code} onChangeText={(t) => setCode(digits(t, 6))} keyboardType="number-pad"
              textContentType="oneTimeCode" maxLength={6} error={show(e2.code)} />
            <Field label="New password" value={password} onChangeText={setPassword} secureTextEntry autoCapitalize="none"
              textContentType="newPassword" error={show(e2.password)} hint="8 or more characters, letters and numbers" />
            <Field label="Type it again" value={password2} onChangeText={setPassword2} secureTextEntry autoCapitalize="none"
              textContentType="newPassword" error={show(e2.password2)} />
            <GlowButton label="Next: create your passcode" style={{ marginTop: 20 }} busy={busy} onPress={finish} />
          </>
        )}
      </GlassPane>
      <ErrorBox text={err} />
      <CreatePasscodeModal visible={pcOpen} onCancel={() => setPcOpen(false)} onDone={finishWithPasscode} />
      <Text style={[s.note, { marginTop: 12 }]}>
        Changed your phone number? Visit a branch with your Ghana Card to update it first — we only send codes to the number on file.
      </Text>
    </Shell>
  );
}

const s = StyleSheet.create({
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 16, paddingBottom: 10, gap: 10 },
  headTitle: { flex: 1, textAlign: "center", fontSize: 19, fontWeight: "700", color: fx.ink },
  section: { fontSize: 15, fontWeight: "700", color: fx.ink, marginBottom: 2 },
  label: { fontSize: 13.5, fontWeight: "700", color: fx.inkSoft, marginBottom: 7 },
  inputWrap: {
    flexDirection: "row", alignItems: "center", borderRadius: 16, backgroundColor: "rgba(255,255,255,0.92)",
    borderWidth: 1, borderColor: "rgba(0,125,119,0.14)",
  },
  inputBad: { borderColor: "#D9534A", backgroundColor: "rgba(255,245,244,0.95)" },
  input: { flex: 1, fontSize: 16, color: fx.ink, paddingVertical: 14, paddingHorizontal: 14 },
  dropdown: { paddingVertical: 15, paddingHorizontal: 14, justifyContent: "space-between" },
  dropText: { flex: 1, fontSize: 16, color: fx.ink, marginRight: 8 },
  fieldErr: { color: "#B3392E", fontSize: 12.5, marginTop: 5, fontWeight: "600" },
  hint: { color: fx.inkSoft, fontSize: 12.5, marginTop: 5 },
  p: { fontSize: 15, color: fx.ink, lineHeight: 22 },
  note: { fontSize: 12.5, color: fx.inkSoft, lineHeight: 18, flexShrink: 1 },
  secure: { flexDirection: "row", gap: 8, marginTop: 14, paddingHorizontal: 4 },
  errBox: {
    flexDirection: "row", gap: 8, alignItems: "flex-start", marginTop: 4, padding: 12, borderRadius: 14,
    backgroundColor: "rgba(255,240,238,0.95)", borderWidth: 1, borderColor: "rgba(179,57,46,0.2)",
  },
  errText: { flex: 1, color: "#8E2A22", fontSize: 14, fontWeight: "600" },
  big: { fontSize: 24, fontWeight: "800", color: fx.ink, textAlign: "center", marginTop: 14, letterSpacing: -0.3 },
  okIcon: { alignSelf: "center", width: 70, height: 70, borderRadius: 35, backgroundColor: brand.teal, alignItems: "center", justifyContent: "center" },
  doneBox: { marginTop: 16, borderRadius: 16, backgroundColor: "rgba(230,246,245,0.7)", paddingHorizontal: 14 },
  kv: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 12 },
  k: { fontSize: 14, color: fx.inkSoft },
  v: { fontSize: 14, fontWeight: "700", color: fx.ink },
  camera: { height: 340, borderRadius: 24, overflow: "hidden", backgroundColor: "#000", marginTop: 14, alignItems: "center", justifyContent: "center" },
  faceOval: { width: 200, height: 260, borderRadius: 130, borderWidth: 3, borderColor: "rgba(255,255,255,0.9)" },
  resume: { flexDirection: "row", alignItems: "center", gap: 10, padding: 14, borderRadius: 16, backgroundColor: "rgba(230,246,245,0.9)", marginBottom: 12 },
  resumeText: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
  linkBtn: { alignItems: "center", paddingTop: 14 },
  link: { color: brand.tealDeep, fontWeight: "700", fontSize: 14.5 },
  agreeRow: { flexDirection: "row", gap: 12, alignItems: "flex-start", marginTop: 18 },
  check: { width: 24, height: 24, borderRadius: 7, borderWidth: 1.5, borderColor: "rgba(0,125,119,0.4)", alignItems: "center", justifyContent: "center", backgroundColor: "#FFFFFF" },
  checkOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  agreeText: { flex: 1, fontSize: 13.5, color: fx.ink, lineHeight: 19 },
});
