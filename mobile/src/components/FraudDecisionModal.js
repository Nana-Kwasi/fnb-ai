import React from "react";
import { Modal, Platform, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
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

export default function FraudDecisionModal({
  visible, decision, onClose, onGetHelp, onConfirm, confirmState,
}) {
  const insets = useSafeAreaInsets();
  const held = !!decision?.requiresVerification;
  // Confirming a hold sends the payment right here. It used to open the chat with a message
  // typed out, which the assistant could not act on — so "confirm it was you and it can go
  // through" sent nothing.
  const sending = confirmState?.state === "sending";
  const sent = confirmState?.state === "sent";
  const confirmError = confirmState?.state === "error" ? confirmState.message : "";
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
                {sent ? "Payment sent" : review ? "Under review" : held ? "Payment held" : "Payment stopped"}
              </Text>
            </View>

            <Text style={styles.title}>
              {sent
                ? "Thanks — it's on its way"
                : review
                ? "Our team is reviewing this"
                : held
                  ? "We need to check this with you"
                  : "This payment was stopped"}
            </Text>
            <Text style={styles.lede}>
              {sent
                ? "You confirmed it was you, so we've sent the payment."
                : review
                ? "Nothing has left your account. Someone is looking at it now and we will come back to you."
                : held
                  ? "Nothing has left your account. If this was you, confirm and we'll send it now."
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

            {reasons.length ? (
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
              {sent ? (
                <Pressable style={[styles.primary, { backgroundColor: brand.tealDeep }]} onPress={onClose}>
                  <Text style={styles.primaryText}>Done</Text>
                </Pressable>
              ) : held && onConfirm ? (
                <>
                  <Pressable
                    style={[styles.primary, { backgroundColor: accent, opacity: sending ? 0.6 : 1 }]}
                    onPress={sending ? undefined : onConfirm}
                  >
                    <Text style={styles.primaryText}>
                      {sending ? "Sending…" : "Yes, it was me — send it"}
                    </Text>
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
              {sent ? null : (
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
  badgeText: { fontSize: 12, fontWeight: "800", letterSpacing: 0.6, textTransform: "uppercase" },

  title: { fontSize: 25, fontWeight: "800", color: "#0F2B2A", letterSpacing: -0.5, lineHeight: 30 },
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
    fontSize: 11, fontWeight: "800", color: "#5C7A78",
    letterSpacing: 0.8, textTransform: "uppercase", marginBottom: 9,
  },
  reasonRow: { flexDirection: "row", alignItems: "flex-start", marginBottom: 9 },
  dot: { width: 6, height: 6, borderRadius: 3, marginTop: 7, marginRight: 10 },
  reasonText: { flex: 1, fontSize: 14.5, color: "#1D3937", lineHeight: 20 },

  ref: { marginTop: 14, fontSize: 12.5, color: "#7D9593" },
  confirmError: { marginTop: 12, fontSize: 14, color: "#B3392E", lineHeight: 19 },

  actions: { marginTop: 20 },
  primary: { borderRadius: 14, paddingVertical: 15, alignItems: "center" },
  primaryText: { color: "#FFFFFF", fontSize: 16, fontWeight: "700" },
  secondary: { paddingVertical: 13, alignItems: "center", marginTop: 4 },
  secondaryText: { color: brand.tealDeep, fontSize: 15.5, fontWeight: "700" },
});
