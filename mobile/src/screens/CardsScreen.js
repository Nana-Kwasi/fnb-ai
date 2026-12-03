import React, { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import {
  cardAction,
  getAccounts,
  getCards,
  getNotifications,
  pinComplete,
  pinStart,
  replaceCard,
  requestCard,
  setCardControls,
} from "../api";
import { Switch, TextInput } from "react-native";
import { brand, palette } from "../theme";
import NotificationsSheet from "../components/NotificationsSheet";
import { Screen } from "../components/Glass";
import { TopBar } from "../components/Fintech";

/**
 * The customer's cards, and the two things they ever want to do in a hurry.
 *
 * Blocking is one tap because the moment a customer wants it is the moment they have realised
 * the card is gone. Cancelling asks twice, because it cannot be undone and a mis-tap there
 * costs a replacement card and a week without one.
 *
 * Status comes from the server on every load rather than being held here. A card blocked in the
 * chat, at a branch, or by the fraud desk shows as blocked the next time this screen is opened,
 * which is the whole point of it being a real record rather than a switch in the app.
 */

const STATUS_COPY = {
  ACTIVE: { label: "ACTIVE", tone: "ok", note: null },
  BLOCKED: {
    label: "BLOCKED",
    tone: "warn",
    note: "This card is blocked. Payments and withdrawals will be refused until you unblock it.",
  },
  CANCELLED: {
    label: "CANCELLED",
    tone: "bad",
    note: "Cancelled card",
  },
  ORDERED: {
    label: "ON ITS WAY",
    tone: "warn",
    note: "Your replacement card is being made. Collect it at your branch.",
  },
};

/** PIN reset: a code to the phone on file, then the new PIN twice. */
function PinReset({ card, authHeader }) {
  const [step, setStep] = useState(null);
  const [code, setCode] = useState("");
  const [pin, setPin] = useState("");
  const [pin2, setPin2] = useState("");
  const [msg, setMsg] = useState("");
  const start = async () => {
    setMsg("");
    try {
      const r = await pinStart(authHeader, card.card_id);
      setStep(r);
      setMsg(`We sent a code to your phone${r.test_code ? ` (test code: ${r.test_code})` : ""}.`);
    } catch (e) {
      setMsg(e?.message || "Could not start");
    }
  };
  const finish = async () => {
    if (pin !== pin2) return setMsg("The two PINs don't match");
    try {
      await pinComplete(authHeader, card.card_id, { verification_id: step.verification_id, code, new_pin: pin });
      setStep(null); setCode(""); setPin(""); setPin2("");
      setMsg("Your new PIN is set. Use it at your next card payment or ATM.");
    } catch (e) {
      setMsg(e?.message || "Could not set the PIN");
    }
    return null;
  };
  return (
    <View style={styles.controls}>
      <Text style={styles.controlsTitle}>Card PIN</Text>
      {!step ? (
        <Pressable style={styles.replace} onPress={start}><Text style={[styles.replaceText, { color: brand.tealDeep }]}>Reset my PIN</Text></Pressable>
      ) : (
        <>
          <TextInput style={styles.pinInput} value={code} onChangeText={(t) => setCode(t.replace(/\D/g, "").slice(0, 6))} placeholder="6-digit code" keyboardType="number-pad" placeholderTextColor="#9BB3B1" />
          <TextInput style={styles.pinInput} value={pin} onChangeText={(t) => setPin(t.replace(/\D/g, "").slice(0, 4))} placeholder="New 4-digit PIN" keyboardType="number-pad" secureTextEntry placeholderTextColor="#9BB3B1" />
          <TextInput style={styles.pinInput} value={pin2} onChangeText={(t) => setPin2(t.replace(/\D/g, "").slice(0, 4))} placeholder="Repeat new PIN" keyboardType="number-pad" secureTextEntry placeholderTextColor="#9BB3B1" />
          <Pressable style={styles.replace} onPress={finish} disabled={code.length !== 6 || pin.length !== 4}>
            <Text style={[styles.replaceText, { color: brand.tealDeep }]}>Set new PIN</Text>
          </Pressable>
        </>
      )}
      {msg ? <Text style={styles.controlSub}>{msg}</Text> : null}
    </View>
  );
}

const CARD_PRODUCTS = [["GOLD", "Gold", 35], ["PLATINUM", "Platinum", 60], ["SIGNATURE", "Signature", 80]];

/** Order a new contactless Visa debit card, collected at a branch. */
function OrderCard({ authHeader, onDone }) {
  const [open, setOpen] = useState(false);
  const [product, setProduct] = useState("GOLD");
  const [branch, setBranch] = useState("");
  const [msg, setMsg] = useState("");
  const order = async () => {
    setMsg("");
    try {
      const acc = (await getAccounts(authHeader)).accounts?.find((a) => a.currency === "GHS");
      const r = await requestCard(authHeader, { account_id: acc?.account_id, product, collection_branch: branch || null });
      setMsg(`Ordered — card ending ${r.last4}, ready to collect at ${r.collect_at}. GHS ${r.fee} charged.`);
      setOpen(false);
      onDone?.();
    } catch (e) {
      setMsg(e?.message || "Could not order");
    }
  };
  return (
    <View style={[styles.controls, { marginBottom: 16 }]}>
      <Pressable onPress={() => setOpen(!open)}><Text style={styles.controlsTitle}>＋ Order a new card</Text></Pressable>
      {open ? (
        <>
          <View style={{ flexDirection: "row", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
            {CARD_PRODUCTS.map(([k, label, fee]) => (
              <Pressable key={k} onPress={() => setProduct(k)} style={[styles.prodChip, product === k && styles.prodChipOn]}>
                <Text style={[styles.prodChipText, product === k && { color: "#FFFFFF" }]}>{label} · GHS {fee}</Text>
              </Pressable>
            ))}
          </View>
          <TextInput style={[styles.pinInput, { marginTop: 10 }]} value={branch} onChangeText={setBranch} placeholder="Collect at (branch)" placeholderTextColor="#9BB3B1" />
          <Pressable style={styles.replace} onPress={order}><Text style={[styles.replaceText, { color: brand.tealDeep }]}>Order card</Text></Pressable>
        </>
      ) : null}
      {msg ? <Text style={styles.controlSub}>{msg}</Text> : null}
    </View>
  );
}

const CONTROL_ROWS = [
  ["online", "Online payments", "Shopping on websites and in apps"],
  ["international", "International use", "Payments and ATMs outside Ghana"],
  ["atm", "ATM withdrawals", "Cash from any ATM"],
  ["contactless", "Contactless (tap)", "Tap-to-pay at card machines"],
];

/** Per-card switches and a daily spending limit, saved as soon as they change. */
function CardControls({ card, authHeader, onChanged }) {
  const [c, setC] = useState(card.controls || {});
  const [limit, setLimit] = useState(card.controls?.daily_limit ? String(card.controls.daily_limit) : "");
  const [err, setErr] = useState("");
  const save = async (patch) => {
    setErr("");
    const prev = c;
    setC({ ...c, ...patch });
    try {
      const out = await setCardControls(authHeader, card.card_id, patch);
      setC(out.controls || {});
      onChanged?.();
    } catch (e) {
      setC(prev);
      setErr(e?.message || "Could not save that");
    }
  };
  return (
    <View style={styles.controls}>
      <Text style={styles.controlsTitle}>Card controls</Text>
      {CONTROL_ROWS.map(([key, title, sub]) => (
        <View key={key} style={styles.controlRow}>
          <View style={{ flex: 1 }}>
            <Text style={styles.controlName}>{title}</Text>
            <Text style={styles.controlSub}>{sub}</Text>
          </View>
          <Switch
            value={!!c[key]}
            onValueChange={(v) => save({ [key]: v })}
            trackColor={{ true: brand.teal, false: "#D4E3E1" }}
          />
        </View>
      ))}
      <View style={styles.controlRow}>
        <View style={{ flex: 1 }}>
          <Text style={styles.controlName}>Daily spending limit</Text>
          <Text style={styles.controlSub}>Leave empty for the bank's standard limit</Text>
        </View>
        <TextInput
          style={styles.limitInput}
          value={limit}
          onChangeText={(t) => setLimit(t.replace(/[^0-9.]/g, ""))}
          onEndEditing={() => save({ daily_limit: Number(limit || 0) })}
          keyboardType="decimal-pad"
          placeholder="GHS"
          placeholderTextColor="#9BB3B1"
        />
      </View>
      {err ? <Text style={styles.controlErr}>{err}</Text> : null}
    </View>
  );
}

export default function CardsScreen({ navigation }) {
  const insets = useSafeAreaInsets();
  const { user, authHeader } = useAuth();

  const [cards, setCards] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState("");
  const [unread, setUnread] = useState(0);
  const [notesOpen, setNotesOpen] = useState(false);

  const load = useCallback(
    async ({ silent = false } = {}) => {
      if (!authHeader) return;
      if (!silent) setLoading(true);
      setError("");
      try {
        const [d, notes] = await Promise.all([
          getCards(authHeader),
          getNotifications(authHeader, { limit: 1 }).catch(() => ({ unread: 0 })),
        ]);
        setCards(d.cards || []);
        setUnread(Number(notes.unread || 0));
      } catch (e) {
        setError(e?.message || "Could not load your cards");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [authHeader],
  );

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    const unsub = navigation?.addListener?.("focus", () => load({ silent: true }));
    return unsub;
  }, [navigation, load]);

  const confirmReplace = (card) =>
    Alert.alert(
      "Replace this card?",
      `Your card ending ${card.last4} will be cancelled for good and a new one ordered. Use this if it is lost, stolen or damaged.`,
      [
        { text: "Keep card", style: "cancel" },
        {
          text: "Replace",
          style: "destructive",
          onPress: async () => {
            try {
              const out = await replaceCard(authHeader, card.card_id);
              Alert.alert("Replacement ordered", `Your new card ends ${out.new_card?.last4}. Collect it at your branch.`);
              load({ silent: true });
            } catch (e) {
              Alert.alert("Could not replace", e?.message || "Try again");
            }
          },
        },
      ],
    );

  const run = async (card, action) => {
    setBusyId(card.card_id);
    setError("");
    try {
      const res = await cardAction(authHeader, card.card_id, action);
      setCards((prev) =>
        prev.map((c) => (c.card_id === card.card_id ? { ...c, status: res.status } : c)),
      );
    } catch (e) {
      setError(e?.message || "That did not go through");
    } finally {
      setBusyId(null);
    }
  };

  const confirmCancel = (card) => {
    // Two steps, and the wording says what is lost. "Are you sure?" on its own tells nobody
    // anything they did not already know.
    Alert.alert(
      "Cancel this card?",
      `Your ${card.brand} ${card.card_type.toLowerCase()} ending ${card.last4} will stop working ` +
        "for good and cannot be reinstated. A replacement has to be ordered.\n\n" +
        "If you have just misplaced it, block it instead — that can be undone.",
      [
        { text: "Keep card", style: "cancel" },
        { text: "Cancel card", style: "destructive", onPress: () => run(card, "cancel") },
      ],
    );
  };

  return (
    <Screen>
      <TopBar
        topInset={insets.top}
        name={String(user?.username || "").toUpperCase()}
        subtitle="Your cards"
        unread={unread}
        onBell={() => setNotesOpen(true)}
      />

      <ScrollView
        contentContainerStyle={[styles.body, { paddingBottom: 40 }]}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => {
              setRefreshing(true);
              load({ silent: true });
            }}
            tintColor={brand.tealDeep}
          />
        }
      >
        <OrderCard authHeader={authHeader} onDone={() => load({ silent: true })} />
        {loading ? (
          <View style={styles.loading}>
            <ActivityIndicator color={brand.tealDeep} />
          </View>
        ) : error ? (
          <View style={styles.errorBox}>
            <Text style={styles.errorText}>{error}</Text>
          </View>
        ) : cards.length === 0 ? (
          <Text style={styles.empty}>No cards on this profile.</Text>
        ) : (
          cards.map((card) => {
            const meta = STATUS_COPY[card.status] || STATUS_COPY.ACTIVE;
            const dead = card.status === "CANCELLED";
            const busy = busyId === card.card_id;
            return (
              <View key={card.card_id} style={styles.cardBlock}>
                <View style={[styles.plastic, dead && styles.plasticDead]}>
                  {card.status !== "ACTIVE" ? (
                    <View style={styles.statusChip}>
                      <Text style={styles.statusChipText}>
                        {dead ? "⊘  " : "⏸  "}
                        {meta.label}
                      </Text>
                    </View>
                  ) : null}

                  <Text style={styles.plasticBrandLine}>Aspire {card.card_type}</Text>
                  <Text style={styles.plasticType}>{card.card_type}</Text>

                  <Text style={styles.pan}>••••  ••••  ••••  {card.last4}</Text>
                  <Text style={styles.product}>{card.product_name}</Text>

                  <View style={styles.plasticFooter}>
                    <View>
                      <Text style={styles.validLabel}>Valid thru</Text>
                      <Text style={styles.validValue}>{card.expiry}</Text>
                    </View>
                    <Text style={styles.scheme}>{card.brand}</Text>
                  </View>
                </View>

                {meta.note ? (
                  <View style={[styles.notice, dead ? styles.noticeBad : styles.noticeWarn]}>
                    <Text style={styles.noticeGlyph}>⚠</Text>
                    <Text style={[styles.noticeText, dead && styles.noticeTextBad]}>
                      {meta.note}
                    </Text>
                  </View>
                ) : null}

                {!dead ? (
                  <View style={styles.actions}>
                    {card.status === "ACTIVE" ? (
                      <Pressable
                        style={[styles.action, styles.actionPrimary]}
                        disabled={busy}
                        onPress={() => run(card, "block")}
                      >
                        <Text style={styles.actionPrimaryText}>
                          {busy ? "Blocking…" : "Block card"}
                        </Text>
                      </Pressable>
                    ) : (
                      <Pressable
                        style={[styles.action, styles.actionPrimary]}
                        disabled={busy}
                        onPress={() => run(card, "unblock")}
                      >
                        <Text style={styles.actionPrimaryText}>
                          {busy ? "Unblocking…" : "Unblock card"}
                        </Text>
                      </Pressable>
                    )}
                    <Pressable
                      style={[styles.action, styles.actionGhost]}
                      disabled={busy}
                      onPress={() => confirmCancel(card)}
                    >
                      <Text style={styles.actionGhostText}>Cancel card</Text>
                    </Pressable>
                  </View>
                ) : null}

                {!dead && card.status !== "ORDERED" ? (
                  <>
                    <CardControls card={card} authHeader={authHeader} />
                    <PinReset card={card} authHeader={authHeader} />
                    <Pressable style={styles.replace} onPress={() => confirmReplace(card)}>
                      <Text style={styles.replaceText}>Lost, stolen or damaged? Replace this card</Text>
                    </Pressable>
                  </>
                ) : null}

                <Text style={styles.hint}>
                  {card.status === "ACTIVE"
                    ? "Blocking stops payments straight away and can be undone."
                    : dead
                      ? "A cancelled card cannot be reinstated."
                      : "Unblocking makes the card usable again immediately."}
                </Text>
              </View>
            );
          })
        )}
      </ScrollView>

      <NotificationsSheet
        visible={notesOpen}
        authHeader={authHeader}
        onClose={() => {
          setNotesOpen(false);
          load({ silent: true });
        }}
        onChanged={() => load({ silent: true })}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: palette.bg1 },

  header: {
    flexDirection: "row", alignItems: "center", paddingHorizontal: 18,
    paddingBottom: 14, backgroundColor: "#04605C",
  },
  avatar: {
    width: 46, height: 46, borderRadius: 23, backgroundColor: "#D9DEDE",
    alignItems: "center", justifyContent: "center",
  },
  avatarText: { fontSize: 15, fontWeight: "700", color: "#3D4F4E" },
  headerText: { flex: 1, marginLeft: 12 },
  name: { color: "#FFFFFF", fontSize: 19, fontWeight: "800", letterSpacing: 0.2 },
  segment: { color: "rgba(255,255,255,0.78)", fontSize: 13, marginTop: 1 },
  bell: { padding: 6 },
  bellGlyph: { fontSize: 20 },
  dot: {
    position: "absolute", top: 4, right: 4, width: 9, height: 9,
    borderRadius: 5, backgroundColor: brand.orange,
  },

  tabStrip: { backgroundColor: "#04605C", paddingHorizontal: 14, paddingBottom: 14 },
  tabActive: {
    alignSelf: "flex-start", backgroundColor: "#FFFFFF",
    paddingHorizontal: 18, paddingVertical: 9, borderRadius: 10,
  },
  tabActiveText: { color: brand.tealDeep, fontSize: 16, fontWeight: "700" },

  body: { padding: 16 },
  loading: { paddingVertical: 48, alignItems: "center" },
  empty: { textAlign: "center", color: "#6E8886", paddingVertical: 40 },
  errorBox: {
    backgroundColor: "#FFF3EC", borderRadius: 14, padding: 16,
    borderWidth: 1, borderColor: "#F6D3B8",
  },
  errorText: { color: "#A8521A", fontSize: 14 },

  cardBlock: { marginBottom: 26 },
  plastic: {
    backgroundColor: "#111A19", borderRadius: 18, padding: 20, minHeight: 200,
    justifyContent: "space-between", overflow: "hidden",
    shadowColor: "#0A3E3B", shadowOpacity: 0.22, shadowRadius: 16,
    shadowOffset: { width: 0, height: 8 }, elevation: 5,
  },
  plasticDead: { opacity: 0.72 },
  statusChip: {
    position: "absolute", top: 0, alignSelf: "center", left: "22%",
    backgroundColor: "#FFFFFF", paddingHorizontal: 16, paddingVertical: 7,
    borderBottomLeftRadius: 10, borderBottomRightRadius: 10,
  },
  statusChipText: { fontSize: 12, fontWeight: "800", color: "#111A19", letterSpacing: 0.6 },
  plasticBrandLine: { color: brand.teal, fontSize: 15, fontWeight: "700" },
  plasticType: { position: "absolute", right: 20, top: 20, color: "#FFFFFF", fontSize: 14 },
  pan: { color: "#FFFFFF", fontSize: 20, letterSpacing: 1.5, marginTop: 34 },
  product: { color: "#FFFFFF", fontSize: 15, fontWeight: "700", marginTop: 8, letterSpacing: 0.4 },
  plasticFooter: {
    flexDirection: "row", alignItems: "flex-end", justifyContent: "space-between", marginTop: 18,
  },
  validLabel: { color: "rgba(255,255,255,0.7)", fontSize: 12 },
  validValue: { color: "#FFFFFF", fontSize: 16, fontWeight: "700", marginTop: 2 },
  scheme: { color: "#FFFFFF", fontSize: 20, fontWeight: "800", fontStyle: "italic" },

  notice: {
    flexDirection: "row", alignItems: "center", borderRadius: 12,
    paddingHorizontal: 14, paddingVertical: 14, marginTop: 14,
  },
  noticeWarn: { backgroundColor: "#FFF1E2" },
  noticeBad: { backgroundColor: "#FDE3D5" },
  noticeGlyph: { fontSize: 16, color: "#D2691E", marginRight: 10 },
  noticeText: { flex: 1, fontSize: 14, color: "#8A4B14", lineHeight: 19 },
  noticeTextBad: { fontSize: 17, fontWeight: "700", color: "#0F2B2A" },

  actions: { flexDirection: "row", gap: 10, marginTop: 14 },
  action: { flex: 1, borderRadius: 26, paddingVertical: 14, alignItems: "center" },
  actionPrimary: { backgroundColor: "#111111" },
  actionPrimaryText: { color: "#FFFFFF", fontSize: 15, fontWeight: "700" },
  actionGhost: { borderWidth: 1, borderColor: "#D4E3E1", backgroundColor: "#FFFFFF" },
  actionGhostText: { color: "#B3392E", fontSize: 15, fontWeight: "700" },

  controls: {
    marginTop: 14, backgroundColor: "rgba(255,255,255,0.9)", borderRadius: 20, padding: 14,
    borderWidth: 1, borderColor: "rgba(11,31,30,0.06)",
  },
  controlsTitle: { fontSize: 15, fontWeight: "800", color: "#0B1F1E", marginBottom: 4 },
  controlRow: { flexDirection: "row", alignItems: "center", paddingVertical: 10, gap: 10 },
  controlName: { fontSize: 15, fontWeight: "600", color: "#0B1F1E" },
  controlSub: { fontSize: 12.5, color: "#5C7472", marginTop: 2 },
  controlErr: { color: "#B3392E", fontSize: 13, marginTop: 4 },
  limitInput: {
    width: 100, textAlign: "right", fontSize: 15, fontWeight: "700", color: "#0B1F1E",
    paddingVertical: 8, paddingHorizontal: 10, borderRadius: 10, backgroundColor: "#F4FAF9",
  },
  replace: { marginTop: 12, alignItems: "center", paddingVertical: 10 },
  pinInput: {
    marginTop: 8, fontSize: 15, color: "#0B1F1E", paddingVertical: 11, paddingHorizontal: 12,
    borderRadius: 12, backgroundColor: "#F4FAF9",
  },
  prodChip: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 12, backgroundColor: "#F1F7F6" },
  prodChipOn: { backgroundColor: brand.tealDeep },
  prodChipText: { fontSize: 14, fontWeight: "600", color: "#0B1F1E" },
  replaceText: { fontSize: 14, fontWeight: "700", color: "#B3392E" },
  hint: { fontSize: 12, color: "#7D9593", marginTop: 10, lineHeight: 17 },
});
