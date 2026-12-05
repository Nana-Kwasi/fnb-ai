/**
 * Pay/Receive — the middle tab.
 *
 *   Hub       Scan to pay · Receive · Transfer
 *   Scan      full-screen camera; only First National Bank's signed codes are accepted
 *   Amount    payee from the bank's records, amount on a keypad with a PAY key
 *   Receive   a brand-new code every time, into the account you choose; pays once, 15 minutes
 *   Transfer  the existing transfer and payment screens
 *
 * Every step is a view inside this one screen — no pop-ups stacked on pop-ups — so going back
 * from the camera can never leave a blank screen behind.
 *
 * QR safety on the phone (the server enforces the rest — see features4.py):
 *   • a scanned code is never opened or followed: a web link gets a phishing warning;
 *   • the name shown is the bank's record of the payee, not anything printed in the code;
 *   • the fixed amount on a code can't be changed;
 *   • with Face ID / fingerprint unlock on, every QR payment is confirmed with it;
 *   • the camera is switched off whenever this screen isn't showing.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ActivityIndicator, Modal, Pressable, ScrollView, Share, StyleSheet, Text, View } from "react-native";
import { useIsFocused } from "@react-navigation/native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import QRCode from "react-native-qrcode-svg";
import { useAuth } from "../context/AuthContext";
import { getAccounts, qrPay, qrReport, qrRequest, qrResolve, qrStatus } from "../api";
import { authenticate, biometricEnabled } from "../biometric";
import { GlassIconButton, GlassPane, GlassSheetBg, Screen } from "../components/Glass";
import { GlowButton, fx, initialsOf } from "../components/Fintech";
import { ListPickerSheet, money } from "../components/Pickers";
import { ReceiptSheet, TransactionSearchSheet } from "../components/Banking";
import FnbLogo from "../components/FnbLogo";
import { usePullRefresh } from "../components/PullRefresh";
import { brand } from "../theme";
import MoveMoneyScreen from "./MoveMoneyScreen";
import { VerifySheet } from "./Services4";

const RED = "#C4362B";

function useGhsAccounts(authHeader) {
  const [accounts, setAccounts] = useState([]);
  const reload = useCallback(() => {
    if (!authHeader) return Promise.resolve();
    return getAccounts(authHeader)
      .then((d) => setAccounts((d.accounts || []).filter((a) => a.currency === "GHS")))
      .catch(() => {});
  }, [authHeader]);
  useEffect(() => {
    reload();
  }, [reload]);
  return [accounts, reload];
}

function accLabel(a) {
  return a ? `${a.name || a.product_name} ••${String(a.account_id).slice(-4)}` : "Choose account";
}

export default function PayReceiveScreen({ navigation, route }) {
  const insets = useSafeAreaInsets();
  const focused = useIsFocused();
  const { authHeader } = useAuth();
  const [view, setView] = useState("hub");
  const [accounts, reloadAccounts] = useGhsAccounts(authHeader);
  const [fromId, setFromId] = useState(null);
  const [pickFrom, setPickFrom] = useState(false);
  const [scanned, setScanned] = useState(null); // { payload, info }
  const [paid, setPaid] = useState(null);
  const [verifyCode, setVerifyCode] = useState(null);
  // When Home opened a step directly (Send, Scan), back returns to Home — not to this hub.
  const [origin, setOrigin] = useState(null);
  // Opened from Home's Receive button: the hub shows only Scan and Receive.
  const [viaReceive, setViaReceive] = useState(false);

  useEffect(() => {
    if (!fromId && accounts[0]) setFromId(accounts[0].account_id);
  }, [accounts, fromId]);
  const from = accounts.find((a) => a.account_id === fromId);

  // Shortcuts from Home ("Scan", "Receive", "Send") and a second tap on the tab (back to hub).
  useEffect(() => {
    const p = route?.params || {};
    if (p.start) {
      // "receive" from Home opens the Pay/Receive hub first; Send and Scan go straight in.
      const target = p.start === "receive" ? "hub" : p.start;
      setView(target);
      setViaReceive(p.start === "receive");
      setOrigin(target === "hub" ? null : p.from || null);
      navigation.setParams({ start: undefined, from: undefined });
    } else if (p.reset) {
      setView("hub");
      setOrigin(null);
      setViaReceive(false);
      navigation.setParams({ reset: undefined });
    }
  }, [route?.params, navigation]);

  // Leaving the tab switches the camera off and returns to the hub.
  const back = () => {
    if (origin) {
      setOrigin(null);
      setView("hub");
      navigation.navigate(origin);
    } else setView("hub");
  };

  useEffect(() => {
    if (!focused) setViaReceive(false);
    if (!focused && view !== "hub") {
      setView("hub");
      setOrigin(null);
    }
    if (focused) reloadAccounts();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focused]);

  useEffect(() => {
    navigation.setOptions({ tabBarHidden: !(view === "hub" || view === "transfer") });
  }, [view, navigation]);

  if (view === "transfer") {
    return <MoveMoneyScreen navigation={navigation} onBack={back} />;
  }
  if (view === "scan" && focused) {
    return (
      <ScanView
        onBack={back}
        onResult={(payload, info) => {
          setScanned({ payload, info });
          setView(info.verified && !info.own_code ? "amount" : "warn");
        }}
        onVerifyDoc={(code) => {
          setView("hub");
          setVerifyCode(code);
        }}
        authHeader={authHeader}
      />
    );
  }
  if (view === "warn" && scanned) {
    return (
      <WarnView
        info={scanned.info}
        onReport={() => qrReport(authHeader, scanned.payload, scanned.info.kind).catch(() => {})}
        onScanAgain={() => setView("scan")}
        onBack={back}
      />
    );
  }
  if (view === "amount" && scanned) {
    return (
      <AmountView
        info={scanned.info}
        payload={scanned.payload}
        accounts={accounts}
        fromId={fromId}
        setFromId={setFromId}
        authHeader={authHeader}
        onBack={back}
        onPaid={(r) => {
          setPaid(r);
          reloadAccounts();
          setView("done");
        }}
      />
    );
  }
  if (view === "done" && paid) {
    return <DoneView paid={paid} authHeader={authHeader} onDone={back} />;
  }
  if (view === "receive") {
    return <ReceiveView accounts={accounts} authHeader={authHeader} onBack={() => setView("hub")} />;
  }

  // ── Hub ──
  return <Hub {...{ insets, from, accounts, fromId, setFromId, pickFrom, setPickFrom, setView, verifyCode, setVerifyCode, reloadAccounts, showTransfer: !viaReceive }} />;
}

function Hub({ insets, from, accounts, fromId, setFromId, pickFrom, setPickFrom, setView, verifyCode, setVerifyCode, reloadAccounts, showTransfer }) {
  const refresh = usePullRefresh(reloadAccounts, { tint: "#FFFFFF" });
  return (
    <Screen>
      <LinearGradient colors={["#00A9AC", "#00878A", "#E9F7F6"]} locations={[0, 0.42, 0.75]} style={StyleSheet.absoluteFill} />
      <ScrollView {...refresh.props} style={{ marginTop: insets.top }} contentContainerStyle={{ paddingTop: 8, paddingHorizontal: 16, paddingBottom: 140 }} showsVerticalScrollIndicator={false}>
      {refresh.indicator}
        <View style={st.hubHead}>
          <FnbLogo size={34} />
          <Text style={st.hubTitle}>Pay / Receive</Text>
        </View>

        <GlassPane tint="rgba(255,255,255,0.86)" style={{ borderRadius: 28 }}>
          <View style={st.rowCenter}>
            <Ionicons name="scan-outline" size={20} color={fx.ink} />
            <Text style={st.cardHeading}>Scan to pay</Text>
          </View>
          <Pressable onPress={() => setView("scan")} style={({ pressed }) => [st.scanArt, pressed && { opacity: 0.85 }]}>
            <View style={[st.corner, st.cTL]} />
            <View style={[st.corner, st.cTR]} />
            <View style={[st.corner, st.cBL]} />
            <View style={[st.corner, st.cBR]} />
            <Ionicons name="qr-code-outline" size={84} color={brand.tealDeep} />
            <Text style={st.scanTap}>Tap to scan a QR code</Text>
          </Pressable>
          <Pressable style={st.fromRow} onPress={() => setPickFrom(true)}>
            <View style={st.fromIcon}><Text style={st.fromCedi}>₵</Text></View>
            <View style={{ flex: 1 }}>
              <Text style={st.fromTitle}>{accLabel(from)}</Text>
              <Text style={st.fromSub}>{from ? `Pay from · ${money(from.balance, "GHS")} available` : "Pay from"}</Text>
            </View>
            <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
          </Pressable>
        </GlassPane>

        <GlassPane tint="rgba(255,255,255,0.78)" padded={false} style={{ borderRadius: 24 }}>
          <Pressable style={st.navRow} onPress={() => setView("receive")}>
            <View style={[st.navIcon, { backgroundColor: "rgba(250,157,30,0.16)" }]}>
              <Ionicons name="qr-code" size={20} color={brand.orangeDeep} />
            </View>
            <View style={{ flex: 1 }}>
              <Text style={st.navTitle}>Receive</Text>
              <Text style={st.navSub}>Show a new code for someone to pay you</Text>
            </View>
            <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
          </Pressable>
          {showTransfer ? (
            <>
              <View style={st.divider} />
              <Pressable style={st.navRow} onPress={() => setView("transfer")}>
                <View style={st.navIcon}>
                  <Ionicons name="swap-horizontal" size={20} color={brand.tealDeep} />
                </View>
                <View style={{ flex: 1 }}>
                  <Text style={st.navTitle}>Transfer</Text>
                  <Text style={st.navSub}>Own accounts, other banks, abroad</Text>
                </View>
                <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
              </Pressable>
            </>
          ) : null}
        </GlassPane>

        <View style={st.safety}>
          <Ionicons name="shield-checkmark" size={16} color={brand.tealDeep} />
          <Text style={st.safetyText}>
            We only accept First National Bank's signed QR codes and never open links. Always check the
            name before you pay.
          </Text>
        </View>
      </ScrollView>
      <ListPickerSheet visible={pickFrom} title="Pay from" selectedKey={fromId} onPick={(o) => setFromId(o.key)}
        onClose={() => setPickFrom(false)}
        options={accounts.map((a) => ({ key: a.account_id, label: a.name || a.product_name, sub: a.account_id, right: money(a.balance, "GHS") }))} />
      <VerifySheet visible={!!verifyCode} initialCode={verifyCode} onClose={() => setVerifyCode(null)} />
    </Screen>
  );
}

// ── Scanner ─────────────────────────────────────────────────────────────────────────────────

function ScanView({ onBack, onResult, onVerifyDoc, authHeader }) {
  const insets = useSafeAreaInsets();
  const [perm, setPerm] = useState(null);
  const [torch, setTorch] = useState(false);
  const [checking, setChecking] = useState(false);
  const [err, setErr] = useState("");
  const done = useRef(false);
  const cam = useMemo(() => {
    try {
      return require("expo-camera");
    } catch {
      return {};
    }
  }, []);
  useEffect(() => {
    cam.Camera?.requestCameraPermissionsAsync?.().then((p) => setPerm(!!p?.granted)).catch(() => setPerm(false));
  }, [cam]);

  const onScan = async ({ data }) => {
    if (done.current) return;
    done.current = true;
    const text = String(data || "").slice(0, 2048);
    if (text.startsWith("FNB-VERIFY:")) {
      onVerifyDoc(text.slice(11, 60));
      return;
    }
    setChecking(true);
    setErr("");
    try {
      const info = await qrResolve(authHeader, text);
      onResult(text, info);
    } catch (e) {
      setErr(e?.message || "Couldn't check this code");
      setChecking(false);
      setTimeout(() => {
        done.current = false;
      }, 1500);
    }
  };
  const CameraView = cam.CameraView;

  return (
    <View style={{ flex: 1, backgroundColor: "#000" }}>
      {perm && CameraView ? (
        <CameraView style={StyleSheet.absoluteFill} facing="back" enableTorch={torch}
          barcodeScannerSettings={{ barcodeTypes: ["qr"] }} onBarcodeScanned={checking ? undefined : onScan} />
      ) : null}
      <View style={[st.scanTop, { paddingTop: insets.top + 8 }]}>
        <GlassIconButton icon="close" onPress={onBack} label="Close scanner" />
        <Text style={st.scanTitle}>Scan to pay</Text>
        <GlassIconButton icon={torch ? "flash" : "flash-outline"} onPress={() => setTorch(!torch)} label="Torch" />
      </View>
      <View style={st.scanMiddle} pointerEvents="none">
        <View style={st.scanFrame}>
          <View style={[st.corner, st.cTL, st.cW]} />
          <View style={[st.corner, st.cTR, st.cW]} />
          <View style={[st.corner, st.cBL, st.cW]} />
          <View style={[st.corner, st.cBR, st.cW]} />
          {checking ? <ActivityIndicator color="#FFFFFF" size="large" /> : null}
        </View>
        <Text style={st.scanHint}>
          {perm === false
            ? "Camera access is off. Turn it on in Settings › First National Bank."
            : checking
              ? "Checking with the bank…"
              : "Point at a First National Bank payment code"}
        </Text>
        {err ? <Text style={[st.scanHint, { color: "#FFB4AC" }]}>{err}</Text> : null}
      </View>
      <View style={[st.scanBottom, { paddingBottom: insets.bottom + 18 }]}>
        <Ionicons name="lock-closed" size={14} color="rgba(255,255,255,0.85)" />
        <Text style={st.scanFoot}>Links in QR codes are never opened</Text>
      </View>
    </View>
  );
}

// ── Not a valid code ────────────────────────────────────────────────────────────────────────

function WarnView({ info, onReport, onScanAgain, onBack }) {
  const insets = useSafeAreaInsets();
  const [reported, setReported] = useState(false);
  const title = info.own_code
    ? "You can't pay your own account"
    : info.kind === "link"
      ? "This QR code is a web link"
      : info.kind === "expired"
        ? "This code has expired"
        : info.kind === "inactive"
          ? "This code can't be paid"
          : "Not a First National Bank code";
  const danger = !info.own_code && (info.kind === "link" || info.kind === "unknown");
  return (
    <Screen>
      <View style={{ flex: 1, paddingTop: insets.top + 8, paddingHorizontal: 18 }}>
        <GlassIconButton icon="arrow-back" onPress={onBack} label="Back" />
        <View style={{ flex: 1, justifyContent: "center" }}>
          <GlassPane tint="rgba(255,255,255,0.9)" style={{ borderRadius: 28 }}>
            <View style={[st.bigBadge, { backgroundColor: danger ? RED : brand.orange }]}>
              <Ionicons name={danger ? "warning" : info.own_code ? "ban-outline" : "time-outline"} size={34} color="#FFFFFF" />
            </View>
            <Text style={[st.warnTitle, danger && { color: RED }]}>{title}</Text>
            <Text style={st.warnText}>
              {info.own_code
                ? "This code was made by you to receive money into your own account, so it can't be paid from this profile. To move money between your accounts, use Transfer."
                : info.warning}
            </Text>
            {danger ? (
              <Text style={st.warnSmall}>
                We haven't opened it. First National Bank will never ask you to sign in, or give a PIN
                or code, through a QR code.
              </Text>
            ) : null}
            {danger ? (
              <GlowButton tone="light" icon="flag-outline" label={reported ? "Reported — thank you" : "Report this code"}
                disabled={reported} style={{ marginTop: 18 }} onPress={() => { onReport(); setReported(true); }} />
            ) : null}
            <GlowButton label="Scan another code" icon="scan-outline" style={{ marginTop: 12 }} onPress={onScanAgain} />
          </GlassPane>
        </View>
      </View>
    </Screen>
  );
}

// ── Amount keypad ───────────────────────────────────────────────────────────────────────────

const KEYS = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"], [".", "0", "00"]];

function AmountView({ info, payload, accounts, fromId, setFromId, authHeader, onBack, onPaid }) {
  const insets = useSafeAreaInsets();
  const fixed = info.amount != null;
  const [amt, setAmt] = useState(fixed ? String(info.amount) : "");
  const [pick, setPick] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const from = accounts.find((a) => a.account_id === fromId);
  const value = Number(amt || 0);
  const max = info.max_amount || 5000;

  const press = (k) => {
    if (fixed || busy) return;
    setErr("");
    setAmt((cur) => typeKey(cur, k));
  };

  const pay = async () => {
    if (!(value > 0)) return;
    if (value > max) return setErr(`QR payments are up to ${money(max, "GHS")}. Use Transfer for more.`);
    if (from && Number(from.balance) < value) return setErr("There isn't enough in that account.");
    setBusy(true);
    setErr("");
    try {
      if (await biometricEnabled()) {
        const ok = await authenticate(`Pay ${money(value, "GHS")} to ${info.payee}`);
        if (!ok) {
          setBusy(false);
          return null;
        }
      }
      const r = await qrPay(authHeader, { payload, from_account_id: fromId, amount: fixed ? null : value });
      onPaid({ ...r, from: accLabel(from) });
    } catch (e) {
      setErr(e?.message || "The payment didn't go through");
    } finally {
      setBusy(false);
    }
    return null;
  };

  const display = amt ? Number(amt.endsWith(".") ? amt.slice(0, -1) : amt).toLocaleString(undefined, {
    minimumFractionDigits: amt.includes(".") ? Math.min(2, amt.split(".")[1].length) : 0,
    maximumFractionDigits: 2,
  }) + (amt.endsWith(".") ? "." : "") : "";

  return (
    <Screen>
      <View style={{ flex: 1, paddingTop: insets.top + 8 }}>
        <View style={st.amtHead}>
          <GlassIconButton icon="arrow-back" onPress={onBack} label="Back" />
        </View>
        <View style={st.payee}>
          <View style={st.payeeAvatar}><Text style={st.payeeInit}>{initialsOf(info.payee)}</Text></View>
          <View style={{ flex: 1, marginLeft: 12 }}>
            <Text style={st.payeeName} numberOfLines={1}>{info.payee}</Text>
            <View style={st.verified}>
              <Ionicons name="shield-checkmark" size={13} color={brand.tealDeep} />
              <Text style={st.verifiedText}>Verified by First National Bank · ••{info.account_ending}</Text>
            </View>
          </View>
        </View>

        <View style={{ paddingHorizontal: 16 }}>
          <GlassPane tint="rgba(255,255,255,0.85)" style={{ borderRadius: 22 }}>
            <View style={st.amtRow}>
              <Text style={st.cedi}>GH₵</Text>
              {display ? (
                <Text style={st.amtValue} numberOfLines={1} adjustsFontSizeToFit>{display}</Text>
              ) : (
                <Text style={st.amtPlaceholder}>Enter amount</Text>
              )}
            </View>
            {info.note ? <Text style={st.amtNote}>For: {info.note}</Text> : null}
            {fixed ? <Text style={st.amtNote}>Amount set by {info.payee.split(" ")[0]} — it can't be changed.</Text> : null}
          </GlassPane>
          <Pressable style={st.fromChip} onPress={() => setPick(true)}>
            <Ionicons name="wallet-outline" size={16} color={brand.tealDeep} />
            <Text style={st.fromChipText} numberOfLines={1}>
              From {accLabel(from)}{from ? ` · ${money(from.balance, "GHS")}` : ""}
            </Text>
            <Ionicons name="chevron-down" size={16} color={brand.tealDeep} />
          </Pressable>
          {err ? <Text style={st.err}>{err}</Text> : null}
        </View>

        <View style={{ flex: 1 }} />
        <View style={[st.pad, { paddingBottom: insets.bottom + 10 }]}>
          <View style={{ flex: 3 }}>
            {KEYS.map((row, r) => (
              <View key={r} style={st.padRow}>
                {row.map((k) => (
                  <Pressable key={k} onPress={() => (k === "00" ? (press("0"), press("0")) : press(k))}
                    style={({ pressed }) => [st.key, pressed && !fixed && st.keyDown, fixed && { opacity: 0.45 }]}>
                    <Text style={st.keyText}>{k}</Text>
                  </Pressable>
                ))}
              </View>
            ))}
          </View>
          <View style={{ flex: 1 }}>
            <Pressable onPress={() => press("⌫")} onLongPress={() => !fixed && setAmt("")}
              style={({ pressed }) => [st.key, st.keySide, pressed && st.keyDown]} accessibilityLabel="Delete">
              <Ionicons name="backspace-outline" size={24} color={fx.ink} />
            </Pressable>
            <Pressable onPress={pay} disabled={!(value > 0) || busy}
              style={({ pressed }) => [st.payKey, !(value > 0) && st.payKeyOff, pressed && { opacity: 0.85 }]}>
              <LinearGradient colors={value > 0 ? [brand.teal, brand.tealDeep] : ["#CFE3E2", "#C3DAD9"]}
                style={[StyleSheet.absoluteFill, { borderRadius: 16 }]} />
              {busy ? <ActivityIndicator color="#FFFFFF" /> : <Text style={st.payKeyText}>PAY</Text>}
            </Pressable>
          </View>
        </View>
      </View>
      <ListPickerSheet visible={pick} title="Pay from" selectedKey={fromId} onPick={(o) => setFromId(o.key)} onClose={() => setPick(false)}
        options={accounts.map((a) => ({ key: a.account_id, label: a.name || a.product_name, sub: a.account_id, right: money(a.balance, "GHS") }))} />
    </Screen>
  );
}

// ── Amount pop-up for Receive ───────────────────────────────────────────────────────────────

function typeKey(cur, k) {
  if (k === "⌫") return cur.slice(0, -1);
  let next = cur;
  if (k === ".") next = cur.includes(".") ? cur : (cur || "0") + ".";
  else next = cur === "0" ? k : cur + k;
  const [i, d] = next.split(".");
  if (i.length > 6 || (d && d.length > 2)) return cur;
  return next;
}

/** A frosted bottom sheet with a keypad: the amount the payer will see fixed on the code. */
function AmountPadSheet({ visible, onClose, onSet }) {
  const insets = useSafeAreaInsets();
  const [amt, setAmt] = useState("");
  useEffect(() => {
    if (visible) setAmt("");
  }, [visible]);
  const value = Number(amt || 0);
  const tooBig = value > 5000;
  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <View style={st.sheetRoot}>
        <Pressable style={st.sheetBackdrop} onPress={onClose} />
        <View style={[st.sheet, { paddingBottom: insets.bottom + 12 }]}>
          <GlassSheetBg />
          <View style={st.sheetHandle} />
          <View style={st.sheetHead}>
            <View style={{ width: 36 }} />
            <Text style={st.sheetTitle}>Amount to receive</Text>
            <Pressable onPress={onClose} hitSlop={10} style={st.sheetClose}>
              <Ionicons name="close" size={18} color={fx.ink} />
            </Pressable>
          </View>
          <View style={st.sheetAmt}>
            <Text style={st.cedi}>GH₵</Text>
            <Text style={[amt ? st.amtValue : st.amtPlaceholder, { flex: 0 }]} numberOfLines={1} adjustsFontSizeToFit>
              {amt || "0.00"}
            </Text>
          </View>
          <Text style={[st.sheetHint, tooBig && { color: RED }]}>
            {tooBig ? "QR payments are up to GH₵ 5,000" : "The payer can't change this amount"}
          </Text>
          <View style={st.sheetPad}>
            <View style={{ flex: 3 }}>
              {KEYS.map((row, r) => (
                <View key={r} style={st.padRow}>
                  {row.map((k) => (
                    <Pressable key={k} onPress={() => setAmt((c) => (k === "00" ? typeKey(typeKey(c, "0"), "0") : typeKey(c, k)))}
                      style={({ pressed }) => [st.key, pressed && st.keyDown]}>
                      <Text style={st.keyText}>{k}</Text>
                    </Pressable>
                  ))}
                </View>
              ))}
            </View>
            <View style={{ flex: 1 }}>
              <Pressable onPress={() => setAmt((c) => typeKey(c, "⌫"))} onLongPress={() => setAmt("")}
                style={({ pressed }) => [st.key, st.keySide, pressed && st.keyDown]} accessibilityLabel="Delete">
                <Ionicons name="backspace-outline" size={24} color={fx.ink} />
              </Pressable>
              <Pressable onPress={() => onSet(value)} disabled={!(value > 0) || tooBig}
                style={({ pressed }) => [st.payKey, pressed && { opacity: 0.85 }]}>
                <LinearGradient colors={value > 0 && !tooBig ? [brand.teal, brand.tealDeep] : ["#CFE3E2", "#C3DAD9"]}
                  style={[StyleSheet.absoluteFill, { borderRadius: 16 }]} />
                <Text style={st.payKeyText}>SET</Text>
              </Pressable>
            </View>
          </View>
        </View>
      </View>
    </Modal>
  );
}

// ── Paid ────────────────────────────────────────────────────────────────────────────────────

function DoneView({ paid, authHeader, onDone }) {
  const insets = useSafeAreaInsets();
  const [receipt, setReceipt] = useState(false);
  return (
    <Screen>
      <View style={{ flex: 1, padding: 18, paddingTop: insets.top + 40, justifyContent: "center" }}>
        <GlassPane tint="rgba(255,255,255,0.9)" style={{ borderRadius: 28 }}>
          <View style={[st.bigBadge, { backgroundColor: brand.teal }]}>
            <Ionicons name="checkmark" size={38} color="#FFFFFF" />
          </View>
          <Text style={st.doneAmount}>{money(paid.amount, "GHS")}</Text>
          <Text style={st.doneTo}>paid to {paid.payee}</Text>
          <View style={st.doneBox}>
            {[["From", paid.from], ["To account", `••${paid.account_ending || ""}`], ["Reference", paid.transaction_id]].map(([k, v]) => (
              <View key={k} style={st.kv}>
                <Text style={st.k}>{k}</Text>
                <Text style={st.v} numberOfLines={1}>{v}</Text>
              </View>
            ))}
          </View>
          <GlowButton label="Done" style={{ marginTop: 18 }} onPress={onDone} />
          <GlowButton tone="light" label="View receipt" icon="receipt-outline" style={{ marginTop: 10 }} onPress={() => setReceipt(true)} />
        </GlassPane>
      </View>
      <ReceiptSheet visible={receipt} authHeader={authHeader} transactionId={paid.transaction_id} onClose={() => setReceipt(false)} />
    </Screen>
  );
}

// ── Receive ─────────────────────────────────────────────────────────────────────────────────

function ReceiveView({ accounts, authHeader, onBack }) {
  const insets = useSafeAreaInsets();
  const [intoId, setIntoId] = useState(null);
  const [pick, setPick] = useState(false);
  const [amount, setAmount] = useState(null);
  const [askAmount, setAskAmount] = useState(false);
  const [code, setCode] = useState(null);
  const [left, setLeft] = useState(0);
  const [received, setReceived] = useState(null);
  const [err, setErr] = useState("");
  const [history, setHistory] = useState(false);
  const [receipt, setReceipt] = useState(null);
  const qrRef = useRef(null);
  const into = accounts.find((a) => a.account_id === intoId);

  useEffect(() => {
    if (!intoId && accounts[0]) setIntoId(accounts[0].account_id);
  }, [accounts, intoId]);

  // A brand-new code every time: on opening, on changing account or amount, and on expiry.
  const generate = useCallback(async () => {
    if (!intoId) return;
    setErr("");
    setReceived(null);
    try {
      setCode(await qrRequest(authHeader, { account_id: intoId, amount }));
    } catch (e) {
      setCode(null);
      setErr(e?.message || "Couldn't create a code");
    }
  }, [authHeader, intoId, amount]);
  useEffect(() => {
    generate();
  }, [generate]);

  // Countdown, and a quiet check every 3 seconds for the payment landing.
  useEffect(() => {
    if (!code || received) return undefined;
    const tick = () => setLeft(Math.max(0, Math.round((new Date(code.expires_at).getTime() - Date.now()) / 1000)));
    tick();
    const t1 = setInterval(tick, 1000);
    const t2 = setInterval(async () => {
      try {
        const sres = await qrStatus(authHeader, code.payload);
        if (sres.status === "USED") setReceived(sres);
        else if (sres.status === "EXPIRED" || sres.status === "REPLACED") generate();
      } catch {
        /* next poll */
      }
    }, 3000);
    return () => {
      clearInterval(t1);
      clearInterval(t2);
    };
  }, [code, received, authHeader, generate]);
  useEffect(() => {
    if (code && left === 0 && !received) generate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [left]);

  const share = () => {
    if (!qrRef.current) return;
    qrRef.current.toDataURL(async (b64) => {
      try {
        const FileSystem = require("expo-file-system/legacy");
        const path = `${FileSystem.cacheDirectory}fnb-receive-${Date.now()}.png`;
        await FileSystem.writeAsStringAsync(path, b64, { encoding: FileSystem.EncodingType.Base64 });
        await Share.share({ url: path, message: "Scan with the First National Bank app to pay me. Works once, for 15 minutes." });
      } catch {
        /* share cancelled */
      }
    });
  };

  const mm = String(Math.floor(left / 60)).padStart(2, "0");
  const ss = String(left % 60).padStart(2, "0");

  return (
    <View style={{ flex: 1 }}>
      <LinearGradient colors={["#FBB040", "#FA9D1E", "#E2860A"]} style={StyleSheet.absoluteFill} />
      <ScrollView contentContainerStyle={{ paddingTop: insets.top + 8, paddingHorizontal: 16, paddingBottom: insets.bottom + 30 }}
        showsVerticalScrollIndicator={false}>
        <View style={st.recvHead}>
          <GlassIconButton icon="arrow-back" onPress={onBack} label="Back" />
          <Text style={st.recvTitle}>Receive</Text>
          <GlassIconButton icon="refresh" onPress={generate} label="New code" />
        </View>

        <GlassPane tint="rgba(255,255,255,0.9)" style={{ borderRadius: 28 }}>
          <View style={st.rowCenter}>
            <Ionicons name="person-circle-outline" size={20} color={fx.ink} />
            <Text style={st.cardHeading}>For individuals</Text>
          </View>
          <Pressable style={st.intoPill} onPress={() => setPick(true)}>
            <Text style={st.intoText} numberOfLines={1}>
              {code?.shown_as || ""} · into {accLabel(into)}
            </Text>
            <Ionicons name="chevron-down" size={16} color={brand.tealDeep} />
          </Pressable>

          {received ? (
            <View style={st.qrBox}>
              <View style={[st.bigBadge, { backgroundColor: brand.teal }]}>
                <Ionicons name="checkmark" size={38} color="#FFFFFF" />
              </View>
              <Text style={st.doneAmount}>{money(received.paid_amount, "GHS")}</Text>
              <Text style={st.doneTo}>received from {received.paid_by}</Text>
              <GlowButton label="Receive again" icon="qr-code-outline" style={{ marginTop: 16, alignSelf: "stretch" }} onPress={generate} />
              <GlowButton tone="light" label="View receipt" style={{ marginTop: 10, alignSelf: "stretch" }} onPress={() => setReceipt(received.transaction_id)} />
            </View>
          ) : (
            <View style={st.qrBox}>
              {code ? (
                <View style={st.qrFrame}>
                  <QRCode value={code.payload} size={220} ecl="H" color="#0B1F1E" backgroundColor="#FFFFFF" getRef={(r) => { qrRef.current = r; }} />
                  <View style={st.qrLogo}><FnbLogo size={44} /></View>
                </View>
              ) : (
                <View style={[st.qrFrame, { width: 248, height: 248, alignItems: "center", justifyContent: "center" }]}>
                  {err ? <Text style={st.err}>{err}</Text> : <ActivityIndicator color={brand.tealDeep} />}
                </View>
              )}
              {code?.amount ? <Text style={st.recvAmount}>{money(code.amount, "GHS")}</Text> : null}
              {code ? (
                <View style={st.timer}>
                  <Ionicons name="time-outline" size={14} color={brand.orangeDeep} />
                  <Text style={st.timerText}>Pays once · new code in {mm}:{ss}</Text>
                </View>
              ) : null}
            </View>
          )}

          {!received ? (
            <View style={st.recvActions}>
              <Pressable style={st.recvAction} onPress={() => (amount ? setAmount(null) : setAskAmount(true))}>
                <Ionicons name={amount ? "close-circle-outline" : "create-outline"} size={20} color={brand.tealDeep} />
                <Text style={st.recvActionText}>{amount ? "Clear amount" : "Specify amount"}</Text>
              </Pressable>
              <View style={st.vline} />
              <Pressable style={st.recvAction} onPress={share} disabled={!code}>
                <Ionicons name="share-outline" size={20} color={brand.tealDeep} />
                <Text style={st.recvActionText}>Share picture</Text>
              </Pressable>
            </View>
          ) : null}

        </GlassPane>

        <GlassPane tint="rgba(255,255,255,0.88)" padded={false} style={{ borderRadius: 22 }}>
          <Pressable style={st.navRow} onPress={() => setHistory(true)}>
            <View style={st.navIcon}><Ionicons name="receipt-outline" size={20} color={brand.tealDeep} /></View>
            <Text style={[st.navTitle, { flex: 1 }]}>Transaction history</Text>
            <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
          </Pressable>
        </GlassPane>

        <Text style={st.recvNote}>
          Every code is new, works once and expires after 15 minutes, so an old screenshot can't be
          paid again. The payer sees your name from our records — check theirs matches before you
          hand over goods.
        </Text>
      </ScrollView>
      <AmountPadSheet visible={askAmount} onClose={() => setAskAmount(false)}
        onSet={(v) => { setAmount(v); setAskAmount(false); }} />
      <ListPickerSheet visible={pick} title="Receive into" selectedKey={intoId} onPick={(o) => setIntoId(o.key)} onClose={() => setPick(false)}
        options={accounts.map((a) => ({ key: a.account_id, label: a.name || a.product_name, sub: a.account_id, right: money(a.balance, "GHS") }))} />
      <TransactionSearchSheet visible={history} authHeader={authHeader} initialQuery="QR payment"
        onClose={() => setHistory(false)} onOpenReceipt={(id) => { setHistory(false); setTimeout(() => setReceipt(id), 400); }} />
      <ReceiptSheet visible={!!receipt} authHeader={authHeader} transactionId={receipt} onClose={() => setReceipt(null)} />
    </View>
  );
}

const st = StyleSheet.create({
  hubHead: { flexDirection: "row", alignItems: "center", gap: 10, marginBottom: 18, marginTop: 4 },
  hubTitle: { fontSize: 24, fontWeight: "800", color: "#FFFFFF", letterSpacing: -0.3 },
  rowCenter: { flexDirection: "row", alignItems: "center", gap: 8 },
  cardHeading: { fontSize: 16, fontWeight: "700", color: fx.ink },

  scanArt: {
    marginTop: 16, height: 210, borderRadius: 22, backgroundColor: "rgba(230,246,245,0.7)",
    alignItems: "center", justifyContent: "center",
  },
  scanTap: { marginTop: 10, fontSize: 14, fontWeight: "700", color: brand.tealDeep },
  corner: { position: "absolute", width: 30, height: 30, borderColor: brand.teal },
  cTL: { top: 14, left: 14, borderTopWidth: 4, borderLeftWidth: 4, borderTopLeftRadius: 12 },
  cTR: { top: 14, right: 14, borderTopWidth: 4, borderRightWidth: 4, borderTopRightRadius: 12 },
  cBL: { bottom: 14, left: 14, borderBottomWidth: 4, borderLeftWidth: 4, borderBottomLeftRadius: 12 },
  cBR: { bottom: 14, right: 14, borderBottomWidth: 4, borderRightWidth: 4, borderBottomRightRadius: 12 },
  cW: { borderColor: "#FFFFFF", width: 44, height: 44 },

  fromRow: { flexDirection: "row", alignItems: "center", marginTop: 16, gap: 12 },
  fromIcon: { width: 36, height: 36, borderRadius: 18, backgroundColor: brand.teal, alignItems: "center", justifyContent: "center" },
  fromCedi: { color: "#FFFFFF", fontSize: 18, fontWeight: "700" },
  fromTitle: { fontSize: 15, fontWeight: "700", color: fx.ink },
  fromSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },

  navRow: { flexDirection: "row", alignItems: "center", paddingHorizontal: 16, paddingVertical: 16, gap: 12 },
  navIcon: { width: 40, height: 40, borderRadius: 14, backgroundColor: "rgba(0,169,172,0.12)", alignItems: "center", justifyContent: "center" },
  navTitle: { fontSize: 16, fontWeight: "700", color: fx.ink },
  navSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  divider: { height: 1, backgroundColor: "rgba(0,125,119,0.08)", marginLeft: 68 },
  safety: { flexDirection: "row", gap: 8, paddingHorizontal: 6, marginTop: 4 },
  safetyText: { flex: 1, fontSize: 12.5, lineHeight: 18, color: fx.inkSoft },

  scanTop: { position: "absolute", top: 0, left: 0, right: 0, flexDirection: "row", alignItems: "center", justifyContent: "space-between", paddingHorizontal: 18, zIndex: 2 },
  scanTitle: { color: "#FFFFFF", fontSize: 18, fontWeight: "700" },
  scanMiddle: { flex: 1, alignItems: "center", justifyContent: "center" },
  scanFrame: { width: 250, height: 250, alignItems: "center", justifyContent: "center" },
  scanHint: { color: "#FFFFFF", fontSize: 15, fontWeight: "600", marginTop: 26, textAlign: "center", paddingHorizontal: 30 },
  scanBottom: { flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 6 },
  scanFoot: { color: "rgba(255,255,255,0.85)", fontSize: 13 },

  bigBadge: { alignSelf: "center", width: 68, height: 68, borderRadius: 34, alignItems: "center", justifyContent: "center" },
  warnTitle: { fontSize: 22, fontWeight: "800", color: fx.ink, textAlign: "center", marginTop: 14, letterSpacing: -0.3 },
  warnText: { fontSize: 15, color: fx.ink, textAlign: "center", marginTop: 8, lineHeight: 22 },
  warnSmall: { fontSize: 13, color: fx.inkSoft, textAlign: "center", marginTop: 10, lineHeight: 19 },

  amtHead: { paddingHorizontal: 16, marginBottom: 14 },
  payee: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, marginBottom: 16 },
  payeeAvatar: { width: 52, height: 52, borderRadius: 16, backgroundColor: brand.teal, alignItems: "center", justifyContent: "center" },
  payeeInit: { color: "#FFFFFF", fontSize: 19, fontWeight: "700" },
  payeeName: { fontSize: 20, fontWeight: "800", color: fx.ink, letterSpacing: -0.3 },
  verified: { flexDirection: "row", alignItems: "center", gap: 4, marginTop: 3 },
  verifiedText: { fontSize: 12.5, color: brand.tealDeep, fontWeight: "600" },
  amtRow: { flexDirection: "row", alignItems: "center", minHeight: 58 },
  cedi: { fontSize: 26, fontWeight: "700", color: fx.ink, marginRight: 10 },
  amtValue: { flex: 1, fontSize: 40, fontWeight: "800", color: fx.ink, letterSpacing: -1 },
  amtPlaceholder: { flex: 1, fontSize: 30, fontWeight: "600", color: "#A9BFBD" },
  amtNote: { fontSize: 13, color: fx.inkSoft, marginTop: 6 },
  fromChip: {
    flexDirection: "row", alignItems: "center", gap: 8, alignSelf: "flex-start", paddingHorizontal: 14, paddingVertical: 10,
    borderRadius: 16, backgroundColor: "rgba(255,255,255,0.75)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
  },
  fromChipText: { fontSize: 14, fontWeight: "700", color: brand.tealDeep, maxWidth: 260 },
  err: { color: RED, fontSize: 14, marginTop: 10, fontWeight: "600" },

  pad: { flexDirection: "row", paddingHorizontal: 8, paddingTop: 8, backgroundColor: "rgba(255,255,255,0.55)", borderTopLeftRadius: 24, borderTopRightRadius: 24, borderTopWidth: 1, borderColor: "rgba(255,255,255,0.95)" },
  padRow: { flexDirection: "row" },
  key: {
    flex: 1, height: 58, margin: 4, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.92)", alignItems: "center", justifyContent: "center",
    shadowColor: "#00585A", shadowOpacity: 0.06, shadowRadius: 4, shadowOffset: { width: 0, height: 2 },
  },
  keyDown: { backgroundColor: "#DDF1F0" },
  keyText: { fontSize: 24, fontWeight: "600", color: fx.ink },
  keySide: { flex: 0, height: 58 },
  payKey: { flex: 1, margin: 4, borderRadius: 16, alignItems: "center", justifyContent: "center", overflow: "hidden" },
  payKeyOff: { opacity: 0.9 },
  payKeyText: { color: "#FFFFFF", fontSize: 20, fontWeight: "900", letterSpacing: 1.5 },

  doneAmount: { fontSize: 34, fontWeight: "800", color: fx.ink, textAlign: "center", marginTop: 14, letterSpacing: -1 },
  doneTo: { fontSize: 15, color: fx.inkSoft, textAlign: "center", marginTop: 4 },
  doneBox: { marginTop: 18, borderRadius: 18, backgroundColor: "rgba(230,246,245,0.6)", paddingHorizontal: 14 },
  kv: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 12 },
  k: { fontSize: 14, color: fx.inkSoft },
  v: { fontSize: 14, fontWeight: "700", color: fx.ink, maxWidth: "62%" },

  recvHead: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginBottom: 16 },
  recvTitle: { fontSize: 20, fontWeight: "800", color: "#FFFFFF" },
  intoPill: {
    flexDirection: "row", alignItems: "center", gap: 6, alignSelf: "center", marginTop: 12, paddingHorizontal: 14, paddingVertical: 8,
    borderRadius: 14, backgroundColor: "rgba(0,169,172,0.1)",
  },
  intoText: { fontSize: 13.5, fontWeight: "700", color: brand.tealDeep, maxWidth: 270 },
  qrBox: { alignItems: "center", marginTop: 16 },
  qrFrame: { padding: 14, backgroundColor: "#FFFFFF", borderRadius: 22, borderWidth: 1, borderColor: "rgba(0,125,119,0.12)" },
  qrLogo: {
    position: "absolute", top: "50%", left: "50%", marginLeft: -26, marginTop: -26, width: 52, height: 52, borderRadius: 26,
    backgroundColor: "#FFFFFF", alignItems: "center", justifyContent: "center",
  },
  recvAmount: { fontSize: 26, fontWeight: "800", color: fx.ink, marginTop: 12 },
  timer: { flexDirection: "row", alignItems: "center", gap: 6, marginTop: 10 },
  timerText: { fontSize: 13, fontWeight: "700", color: brand.orangeDeep },
  recvActions: { flexDirection: "row", marginTop: 16, borderTopWidth: 1, borderTopColor: "rgba(0,125,119,0.08)", paddingTop: 12 },
  recvAction: { flex: 1, alignItems: "center", gap: 4 },
  recvActionText: { fontSize: 13, fontWeight: "700", color: brand.tealDeep },
  vline: { width: 1, backgroundColor: "rgba(0,125,119,0.1)" },
  sheetRoot: { flex: 1, justifyContent: "flex-end" },
  sheetBackdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.35)" },
  sheet: { borderTopLeftRadius: 28, borderTopRightRadius: 28, paddingTop: 10, paddingHorizontal: 8 },
  sheetHandle: { alignSelf: "center", width: 42, height: 5, borderRadius: 3, backgroundColor: "rgba(0,125,119,0.25)", marginBottom: 10 },
  sheetHead: { flexDirection: "row", alignItems: "center", paddingHorizontal: 8 },
  sheetTitle: { flex: 1, textAlign: "center", fontSize: 17, fontWeight: "700", color: fx.ink },
  sheetClose: {
    width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.1)",
  },
  sheetAmt: { flexDirection: "row", alignItems: "center", justifyContent: "center", marginTop: 18, paddingHorizontal: 16, minHeight: 56 },
  sheetHint: { textAlign: "center", fontSize: 13, color: fx.inkSoft, marginTop: 4, marginBottom: 12 },
  sheetPad: { flexDirection: "row" },
  recvNote: { fontSize: 12.5, color: "rgba(255,255,255,0.95)", lineHeight: 18, paddingHorizontal: 6, marginTop: 2 },
});
