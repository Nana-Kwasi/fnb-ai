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
import { cardAction, getCards, getNotifications } from "../api";
import { brand, palette } from "../theme";
import NotificationsSheet from "../components/NotificationsSheet";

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
};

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
    <View style={styles.root}>
      <View style={[styles.header, { paddingTop: insets.top + 8 }]}>
        <View style={styles.avatar}>
          <Text style={styles.avatarText}>
            {String(user?.username || "FK").slice(0, 2).toUpperCase()}
          </Text>
        </View>
        <View style={styles.headerText}>
          <Text style={styles.name} numberOfLines={1}>
            {String(user?.username || "").toUpperCase()}
          </Text>
          <Text style={styles.segment}>Personal</Text>
        </View>
        <Pressable onPress={() => setNotesOpen(true)} hitSlop={10} style={styles.bell}>
          <Text style={styles.bellGlyph}>🔔</Text>
          {unread > 0 ? <View style={styles.dot} /> : null}
        </Pressable>
      </View>

      <View style={styles.tabStrip}>
        <View style={styles.tabActive}>
          <Text style={styles.tabActiveText}>Cards</Text>
        </View>
      </View>

      <ScrollView
        contentContainerStyle={[styles.body, { paddingBottom: insets.bottom + 150 }]}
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
    </View>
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

  hint: { fontSize: 12, color: "#7D9593", marginTop: 10, lineHeight: 17 },
});
