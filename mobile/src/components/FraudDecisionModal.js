import React, { useEffect, useState } from "react";
import { Modal, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { BlurView } from "expo-blur";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { brand } from "../theme";

/**
 * What the customer sees when fraud stops a payment.
 *
 * A stopped payment is the moment the bank is most likely to be shouted at, so it is worth
 * doing properly. Three things have to land, in this order: the money is still there, this was
 * a deliberate check rather than a crash, and here is what the check noticed. The reasons come
 * from the model itself, so what the customer reads and what an agent sees on the case are the
 * same sentences.
 *
 * Two shapes, one component. A hold ("we need to confirm this") is amber and offers a way
 * forward; a block is red and does not pretend there is one.
 */

function scoreBand(score) {
  const n = Number(score);
  if (!Number.isFinite(n)) return null;
  const pct = Math.round(n * 100);
  if (n >= 0.7) return { pct, label: "High risk" };
  if (n >= 0.3) return { pct, label: "Elevated risk" };
  return { pct, label: "Low risk" };
}

function hhmm(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export default function FraudDecisionModal({
  visible, decision, onClose, onGetHelp, onConfirm, onResend, onCancelPayment, confirmState,
}) {
  const insets = useSafeAreaInsets();
  const held = !!decision?.requiresVerification;
  // A hold is approved with the 6-digit code sent to the phone on file — not with a tap. A tap
  // happens on the same device that started the payment, so it proves nothing about who is
  // holding it.
  const [askCode, setAskCode] = useState(false);
  const [code, setCode] = useState("");
  useEffect(() => {
    if (!visible) {
      setAskCode(false);
      setCode("");
    }
  }, [visible]);
  const st = confirmState?.state;
  const sending = st === "sending";
  const sent = st === "sent";
  const cooling = st === "cooling";
  const cancelled = st === "cancelled";
  const codeStep = held && !sent && !cooling && !cancelled && (askCode || st === "code" || sending);
  const confirmError = st === "code" || st === "error" || st === "cancelled" ? confirmState?.message || "" : "";
  const notice = st === "code" ? confirmState?.notice || "" : "";
  const scamPattern = !!decision?.coolingOffMinutes;
  // A payment waiting on a reviewer is a third state, not a variant of the other two. The
  // customer can do nothing to release it, so it must not be offered an action that implies
  // they can — "Confirm it was me" on a manual review is a button that changes nothing.
  const review = !!decision?.underReview;
  const accent = review ? "#1F5F8B" : held ? "#B7791F" : "#B3392E";
  const wash = review
    ? "rgba(31,95,139,0.10)"
    : held
      ? "rgba(183,121,31,0.10)"
      : "rgba(179,57,46,0.10)";
  const band = scoreBand(decision?.fraudScore);
  const reasons = decision?.reasons || [];

  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onClose} statusBarTranslucent>
      <View style={styles.root}>
        <BlurView
          intensity={Platform.OS === "android" ? 18 : 28}
          tint="dark"
          style={StyleSheet.absoluteFill}
        />
        <Pressable style={StyleSheet.absoluteFill} onPress={onClose} />

        <View style={[styles.sheet, { marginBottom: insets.bottom + 16 }]}>
          <BlurView
            intensity={Platform.OS === "android" ? 20 : 40}
            tint="light"
            style={StyleSheet.absoluteFill}
          />
          {/* The blur has to sit on something opaque enough to read text against, and on
              Android it may not render at all — so the pane carries its own near-white base. */}
          <View style={[StyleSheet.absoluteFill, styles.pane]} />
          <View pointerEvents="none" style={styles.hairline} />

          <View style={styles.body}>
            <View style={[styles.badge, { backgroundColor: wash, borderColor: accent }]}>
              <Text style={[styles.badgeText, { color: accent }]}>
                {sent
                  ? "Payment sent"
                  : cooling
                    ? "Safety pause"
                    : cancelled
                      ? "Payment cancelled"
                      : review
                        ? "Under review"
                        : held
                          ? "Payment held"
                          : "Payment stopped"}
              </Text>
            </View>

            <Text style={styles.title}>
              {sent
                ? "Thanks — it's on its way"
                : cooling
                ? `Approved — sending at ${hhmm(confirmState?.sendAt) || "soon"}`
                : cancelled
                ? "This payment was cancelled"
                : codeStep
                ? "Enter your code"
                : review
                ? "Our team is reviewing this"
                : held
                  ? "We need to check this with you"
                  : "This payment was stopped"}
            </Text>
            <Text style={styles.lede}>
              {sent
                ? "You approved it with your code, so we've sent the payment."
                : cooling
                ? "For your safety this payment waits a few minutes before it goes, and you can cancel it until then. Nothing has left your account yet."
                : cancelled
                ? "Nothing left your account."
                : codeStep
                ? `We sent a 6-digit code to your phone${decision?.otpSentBySms ? "" : " and your notifications"}. It expires in 5 minutes.`
                : review
                ? "Nothing has left your account. Someone is looking at it now and we will come back to you."
                : held
                  ? "Nothing has left your account. If this was you, approve it with the code we send to your phone."
                  : "Nothing has left your account."}
            </Text>

            {band ? (
              <View style={styles.scoreRow}>
                <View style={styles.scoreTrack}>
                  <View
                    style={[styles.scoreFill, { width: `${Math.max(4, band.pct)}%`, backgroundColor: accent }]}
                  />
                </View>
                <Text style={[styles.scoreText, { color: accent }]}>
                  {band.label} · {band.pct}%
                </Text>
              </View>
            ) : null}

            {(scamPattern && held && !sent && !cancelled) || cooling ? (
              <View style={styles.scam}>
                <Text style={styles.scamTitle}>Is someone on the phone with you?</Text>
                <Text style={styles.scamText}>
                  This looks like a pattern used in phone scams. If anyone asked you to make this
                  payment or to read out a code — even if they say they are from the bank — hang
                  up and {cooling ? "cancel it now" : "tap \"It wasn't me\""}. First National
                  Bank will never ask you for a code.
                </Text>
              </View>
            ) : null}

            {codeStep ? (
              <View style={styles.codeWrap}>
                <TextInput
                  style={styles.codeInput}
                  value={code}
                  onChangeText={(t) => setCode(t.replace(/\D/g, "").slice(0, 6))}
                  keyboardType="number-pad"
                  textContentType="oneTimeCode"
                  autoComplete="sms-otp"
                  placeholder="••••••"
                  placeholderTextColor="#A9BDBB"
                  maxLength={6}
                  autoFocus
                  accessibilityLabel="6-digit code"
                />
                {notice ? <Text style={styles.notice}>{notice}</Text> : null}
              </View>
            ) : null}

            {reasons.length && !codeStep && !cooling && !cancelled ? (
              <View style={styles.reasonBox}>
                <Text style={styles.reasonHead}>What we noticed</Text>
                <ScrollView style={{ maxHeight: 190 }} showsVerticalScrollIndicator={false}>
                  {reasons.map((r, i) => (
                    <View key={`${i}-${String(r).slice(0, 24)}`} style={styles.reasonRow}>
                      <View style={[styles.dot, { backgroundColor: accent }]} />
                      <Text style={styles.reasonText}>{String(r)}</Text>
                    </View>
                  ))}
                </ScrollView>
              </View>
            ) : null}

            {decision?.transactionId ? (
              <Text style={styles.ref}>Reference {decision.transactionId}</Text>
            ) : null}

            {confirmError ? <Text style={styles.confirmError}>{confirmError}</Text> : null}

            <View style={styles.actions}>
              {sent || cancelled ? (
                <Pressable style={[styles.primary, { backgroundColor: brand.tealDeep }]} onPress={onClose}>
                  <Text style={styles.primaryText}>Done</Text>
                </Pressable>
              ) : cooling ? (
                <>
                  {onCancelPayment ? (
                    <Pressable style={[styles.primary, { backgroundColor: "#B3392E" }]} onPress={onCancelPayment}>
                      <Text style={styles.primaryText}>Cancel this payment</Text>
                    </Pressable>
                  ) : null}
                  <Pressable style={styles.secondary} onPress={onClose}>
                    <Text style={styles.secondaryText}>Done</Text>
                  </Pressable>
                </>
              ) : codeStep && onConfirm ? (
                <>
                  <Pressable
                    style={[styles.primary, { backgroundColor: accent, opacity: sending || code.length !== 6 ? 0.55 : 1 }]}
                    onPress={sending || code.length !== 6 ? undefined : () => onConfirm(code)}
                  >
                    <Text style={styles.primaryText}>{sending ? "Checking…" : "Approve payment"}</Text>
                  </Pressable>
                  {onResend ? (
                    <Pressable style={styles.secondary} onPress={() => { setCode(""); onResend(); }}>
                      <Text style={styles.secondaryText}>Send a new code</Text>
                    </Pressable>
                  ) : null}
                  {onGetHelp ? (
                    <Pressable style={styles.secondary} onPress={onGetHelp}>
                      <Text style={[styles.secondaryText, { color: "#B3392E" }]}>It wasn't me</Text>
                    </Pressable>
                  ) : null}
                </>
              ) : held && onConfirm ? (
                <>
                  <Pressable
                    style={[styles.primary, { backgroundColor: accent }]}
                    onPress={() => setAskCode(true)}
                  >
                    <Text style={styles.primaryText}>Yes, it was me — enter code</Text>
                  </Pressable>
                  {onGetHelp ? (
                    <Pressable style={styles.secondary} onPress={onGetHelp}>
                      <Text style={[styles.secondaryText, { color: "#B3392E" }]}>It wasn't me</Text>
                    </Pressable>
                  ) : null}
                </>
              ) : onGetHelp ? (
                <Pressable style={[styles.primary, { backgroundColor: accent }]} onPress={onGetHelp}>
                  <Text style={styles.primaryText}>Ask about this</Text>
                </Pressable>
              ) : null}
              {sent || cancelled || cooling ? null : (
                <Pressable style={styles.secondary} onPress={onClose}>
                  <Text style={styles.secondaryText}>Close</Text>
                </Pressable>
              )}
            </View>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, justifyContent: "flex-end", paddingHorizontal: 14 },
  sheet: {
    borderRadius: 28, overflow: "hidden", borderWidth: 1,
    borderColor: "rgba(255,255,255,0.75)",
    shadowColor: "#06201F", shadowOpacity: 0.28, shadowRadius: 30,
    shadowOffset: { width: 0, height: 14 }, elevation: 14,
  },
  pane: { backgroundColor: "rgba(252,254,253,0.90)", borderRadius: 28 },
  hairline: {
    ...StyleSheet.absoluteFillObject, borderRadius: 28, borderWidth: 1,
    borderColor: "rgba(0,133,127,0.14)", margin: 1,
  },
  body: { padding: 22 },

  badge: {
    alignSelf: "flex-start", borderWidth: 1, borderRadius: 999,
    paddingHorizontal: 12, paddingVertical: 5, marginBottom: 14,
  },
  badgeText: { fontSize: 12, fontWeight: "700", letterSpacing: 0.6, textTransform: "uppercase" },

  title: { fontSize: 25, fontWeight: "800", color: "#0F2B2A", letterSpacing: -0.3, lineHeight: 30 },
  lede: { fontSize: 15, color: "#37504E", marginTop: 8, lineHeight: 21 },

  scoreRow: { marginTop: 18 },
  scoreTrack: {
    height: 7, borderRadius: 4, backgroundColor: "rgba(15,43,42,0.09)", overflow: "hidden",
  },
  scoreFill: { height: 7, borderRadius: 4 },
  scoreText: { marginTop: 7, fontSize: 13, fontWeight: "700" },

  reasonBox: {
    marginTop: 18, borderRadius: 16, padding: 14,
    backgroundColor: "rgba(255,255,255,0.62)",
    borderWidth: 1, borderColor: "rgba(0,133,127,0.12)",
  },
  reasonHead: {
    fontSize: 11, fontWeight: "700", color: "#5C7A78",
    letterSpacing: 0.8, textTransform: "uppercase", marginBottom: 9,
  },
  reasonRow: { flexDirection: "row", alignItems: "flex-start", marginBottom: 9 },
  dot: { width: 6, height: 6, borderRadius: 3, marginTop: 7, marginRight: 10 },
  reasonText: { flex: 1, fontSize: 14.5, color: "#1D3937", lineHeight: 20 },

  ref: { marginTop: 14, fontSize: 12.5, color: "#7D9593" },
  scam: {
    marginTop: 16, borderRadius: 16, padding: 14, backgroundColor: "rgba(179,57,46,0.08)",
    borderWidth: 1, borderColor: "rgba(179,57,46,0.25)",
  },
  scamTitle: { fontSize: 15, fontWeight: "700", color: "#8E2A22" },
  scamText: { fontSize: 14, color: "#5A2A25", marginTop: 6, lineHeight: 20 },
  codeWrap: { marginTop: 18, alignItems: "center" },
  codeInput: {
    width: "100%", textAlign: "center", fontSize: 32, fontWeight: "800", letterSpacing: 12,
    color: "#0F2B2A", paddingVertical: 14, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.95)",
    borderWidth: 1.5, borderColor: "rgba(0,133,127,0.35)",
  },
  notice: { marginTop: 8, fontSize: 13, color: brand.tealDeep, fontWeight: "600" },
  confirmError: { marginTop: 12, fontSize: 14, color: "#B3392E", lineHeight: 19 },

  actions: { marginTop: 20 },
  primary: { borderRadius: 14, paddingVertical: 15, alignItems: "center" },
  primaryText: { color: "#FFFFFF", fontSize: 16, fontWeight: "700" },
  secondary: { paddingVertical: 13, alignItems: "center", marginTop: 4 },
  secondaryText: { color: brand.tealDeep, fontSize: 15.5, fontWeight: "700" },
});
