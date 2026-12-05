/**
 * The 5-digit passcode screen: deep teal, five glass boxes and a glass keypad.
 *
 *   <PasscodePad title="What is your current passcode?" onComplete={async (code) => errorOrNull} />
 *
 * onComplete gets the five digits; return a message to show it and clear the boxes, or null.
 */
import React, { useEffect, useRef, useState } from "react";
import { ActivityIndicator, Animated, Modal, Pressable, StyleSheet, Text, Vibration, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import { useSafeAreaInsets } from "react-native-safe-area-context";

const KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "bio", "0", "del"];

export default function PasscodePad({ title, subtitle, onComplete, onClose, onBiometric, footer, resetKey }) {
  const insets = useSafeAreaInsets();
  const [code, setCode] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const shake = useRef(new Animated.Value(0)).current;

  useEffect(() => { setCode(""); setErr(""); }, [resetKey, title]);

  const wobble = () => Animated.sequence([10, -10, 7, -7, 0].map((x) =>
    Animated.timing(shake, { toValue: x, duration: 55, useNativeDriver: true }))).start();

  const press = async (k) => {
    if (busy) return;
    if (k === "bio") { onBiometric?.(); return; }
    if (k === "del") { setCode((c) => c.slice(0, -1)); return; }
    if (code.length >= 5) return;
    const next = code + k;
    setCode(next);
    setErr("");
    if (next.length === 5) {
      setBusy(true);
      try {
        const msg = await onComplete(next);
        if (msg) {
          setErr(msg);
          setCode("");
          wobble();
          Vibration.vibrate(60);
        }
      } finally {
        setBusy(false);
      }
    }
  };

  return (
    <View style={s.root}>
      <LinearGradient colors={["#0B8A8A", "#006E70", "#005A5C"]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={StyleSheet.absoluteFill} />
      <View pointerEvents="none" style={s.glowA} />
      <View pointerEvents="none" style={s.glowB} />
      <View style={[s.top, { paddingTop: insets.top + 10 }]}>
        {onClose ? (
          <Pressable onPress={onClose} hitSlop={12} style={s.close} accessibilityLabel="Close">
            <Ionicons name="close" size={22} color="#FFFFFF" />
          </Pressable>
        ) : <View style={{ height: 40 }} />}
      </View>
      <View style={s.body}>
        <Text style={s.title}>{title}</Text>
        {subtitle ? <Text style={s.sub}>{subtitle}</Text> : null}
        <Animated.View style={[s.boxes, { transform: [{ translateX: shake }] }]}>
          {[0, 1, 2, 3, 4].map((i) => (
            <View key={i} style={[s.box, i === code.length && !busy && s.boxNext]}>
              {i < code.length ? <View style={s.dot} /> : null}
            </View>
          ))}
        </Animated.View>
        <View style={{ height: 28, justifyContent: "center" }}>
          {busy ? <ActivityIndicator color="#FFFFFF" /> : err ? <Text style={s.err}>{err}</Text> : null}
        </View>
      </View>
      <View style={[s.pad, { paddingBottom: insets.bottom + 14 }]}>
        {KEYS.map((k) => (
          <Pressable key={k} onPress={() => press(k)} disabled={k === "bio" && !onBiometric}
            style={({ pressed }) => [s.key, (k === "bio" || k === "del") && s.keyGhost, pressed && s.keyOn, k === "bio" && !onBiometric && { opacity: 0 }]}
            accessibilityLabel={k === "del" ? "Delete" : k === "bio" ? "Use Face ID" : k}>
            {k === "del" ? <Ionicons name="backspace-outline" size={26} color="#FFFFFF" />
              : k === "bio" ? <Ionicons name="scan-outline" size={26} color="#FFFFFF" />
                : <Text style={s.keyText}>{k}</Text>}
          </Pressable>
        ))}
        {footer ? <View style={s.footer}>{footer}</View> : null}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  root: { flex: 1 },
  glowA: { position: "absolute", width: 320, height: 320, borderRadius: 160, top: -120, right: -110, backgroundColor: "rgba(255,255,255,0.08)" },
  glowB: { position: "absolute", width: 260, height: 260, borderRadius: 130, bottom: 120, left: -140, backgroundColor: "rgba(255,190,80,0.08)" },
  top: { paddingHorizontal: 20 },
  close: {
    width: 40, height: 40, borderRadius: 20, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.14)", borderWidth: 1, borderColor: "rgba(255,255,255,0.25)",
  },
  body: { flex: 1, alignItems: "center", paddingHorizontal: 24, paddingTop: 30 },
  title: { color: "#FFFFFF", fontSize: 28, fontWeight: "800", textAlign: "center", letterSpacing: -0.4, lineHeight: 34 },
  sub: { color: "rgba(255,255,255,0.85)", fontSize: 15, textAlign: "center", marginTop: 10, lineHeight: 21 },
  boxes: { flexDirection: "row", gap: 12, marginTop: 34 },
  box: {
    width: 54, height: 62, borderRadius: 16, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.16)", borderWidth: 1.2, borderColor: "rgba(255,255,255,0.45)",
  },
  boxNext: { borderColor: "#FFFFFF", backgroundColor: "rgba(255,255,255,0.26)" },
  dot: { width: 14, height: 14, borderRadius: 7, backgroundColor: "#FFFFFF" },
  err: { color: "#FFE1B3", fontSize: 14, fontWeight: "700", textAlign: "center" },
  pad: { flexDirection: "row", flexWrap: "wrap", justifyContent: "center", paddingHorizontal: 34, gap: 14 },
  key: {
    width: "28%", height: 64, borderRadius: 22, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.14)", borderWidth: 1, borderColor: "rgba(255,255,255,0.22)",
  },
  keyGhost: { backgroundColor: "transparent", borderColor: "transparent" },
  keyOn: { backgroundColor: "rgba(255,255,255,0.3)" },
  keyText: { color: "#FFFFFF", fontSize: 26, fontWeight: "600" },
  footer: { width: "100%", alignItems: "center", marginTop: 4 },
});

/** Choose a passcode: enter 5 digits, then the same again. Calls onDone(code) — no network. */
export function CreatePasscodeModal({ visible, onCancel, onDone, title = "Create your passcode" }) {
  const [first, setFirst] = useState(null);
  useEffect(() => { if (visible) setFirst(null); }, [visible]);
  const weak = (c) => (new Set(c).size === 1 ? "Don't use the same digit five times"
    : "0123456789".includes(c) || "9876543210".includes(c) ? "Don't use digits in a row, like 12345" : "");
  return (
    <Modal visible={visible} animationType="slide" presentationStyle="fullScreen" onRequestClose={onCancel}>
      <PasscodePad
        resetKey={first ? "confirm" : "new"}
        onClose={onCancel}
        title={first ? "Confirm your passcode" : title}
        subtitle={first ? "Enter the same 5 digits again"
          : "You'll use these 5 digits to open the app. Avoid your birthday, repeated digits or 12345."}
        onComplete={async (code) => {
          if (!first) {
            const w = weak(code);
            if (w) return w;
            setFirst(code);
            return null;
          }
          if (code !== first) { setFirst(null); return "Those didn't match. Start again."; }
          await onDone(code);
          return null;
        }}
      />
    </Modal>
  );
}
