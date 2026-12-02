import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { getNotifications, markNotificationsRead } from "../api";
import { brand, palette } from "../theme";

/**
 * What the bell opens.
 *
 * Grouped by day, because "Today" and "Yesterday" are how people locate a payment they half
 * remember, and an absolute timestamp on every row is noise until you need one.
 *
 * Every row here was written by the code that actually moved the money — there is no separate
 * notification service that could drift out of step with the ledger. If a payment is listed
 * here it happened, and if it happened it is listed.
 */

const ICONS = {
  transaction: "↔",
  card: "▭",
  scheduled: "◷",
};

function dayLabel(iso) {
  const d = new Date(iso);
  const now = new Date();
  const startOf = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(d)) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return d.toLocaleDateString(undefined, { weekday: "long" });
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

export default function NotificationsSheet({ visible, authHeader, onClose, onChanged }) {
  const insets = useSafeAreaInsets();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(
    async ({ silent = false } = {}) => {
      if (!authHeader) return;
      if (!silent) setLoading(true);
      setError("");
      try {
        const d = await getNotifications(authHeader, { limit: 100 });
        setItems(d.notifications || []);
      } catch (e) {
        setError(e?.message || "Could not load notifications");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [authHeader],
  );

  useEffect(() => {
    if (visible) load();
  }, [visible, load]);

  const unread = useMemo(() => items.filter((n) => !n.read).length, [items]);

  const markAll = async () => {
    try {
      await markNotificationsRead(authHeader);
      setItems((prev) => prev.map((n) => ({ ...n, read: true })));
      onChanged?.();
    } catch (e) {
      setError(e?.message || "Could not mark them read");
    }
  };

  const openOne = async (n) => {
    if (n.read) return;
    // Optimistic: the tick is the whole feedback, and waiting on a round trip to show it makes
    // the row feel unresponsive. A failure re-marks it on the next load.
    setItems((prev) =>
      prev.map((x) => (x.notification_id === n.notification_id ? { ...x, read: true } : x)),
    );
    try {
      await markNotificationsRead(authHeader, n.notification_id);
      onChanged?.();
    } catch {
      /* left for the next load to correct */
    }
  };

  // Grouped in render order rather than sorted into a map, so the server's ordering is kept.
  const sections = useMemo(() => {
    const out = [];
    let current = null;
    for (const n of items) {
      const label = dayLabel(n.created_at);
      if (!current || current.label !== label) {
        current = { label, rows: [] };
        out.push(current);
      }
      current.rows.push(n);
    }
    return out;
  }, [items]);

  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose} statusBarTranslucent>
      <View style={[styles.root, { paddingTop: insets.top }]}>
        <View style={styles.header}>
          <Pressable onPress={onClose} hitSlop={12} style={styles.back}>
            <Text style={styles.backGlyph}>←</Text>
          </Pressable>
          <View style={{ flex: 1 }} />
          <Pressable onPress={markAll} hitSlop={10} disabled={!unread} style={styles.headerAction}>
            <Text style={[styles.headerActionText, !unread && styles.headerActionOff]}>
              Mark all read
            </Text>
          </Pressable>
        </View>

        <Text style={styles.title}>Notifications</Text>

        <ScrollView
          contentContainerStyle={[styles.body, { paddingBottom: insets.bottom + 28 }]}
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
            <Text style={styles.error}>{error}</Text>
          ) : items.length === 0 ? (
            <Text style={styles.empty}>Nothing yet. Payments and card changes show up here.</Text>
          ) : (
            <View style={styles.card}>
              {sections.map((section) =>
                section.rows.map((n, i) => (
                  <Pressable
                    key={n.notification_id}
                    onPress={() => openOne(n)}
                    style={[styles.row, i > 0 || section !== sections[0] ? styles.rowDivided : null]}
                  >
                    <View style={styles.iconWrap}>
                      <Text style={styles.icon}>{ICONS[n.kind] || "•"}</Text>
                    </View>
                    <View style={styles.rowBody}>
                      <Text style={styles.rowTitle}>{n.title}</Text>
                      {n.body ? (
                        <Text style={styles.rowText} numberOfLines={2}>
                          {n.body}
                        </Text>
                      ) : null}
                      <Text style={styles.rowCategory}>{n.category || "Transactions"}</Text>
                    </View>
                    <View style={styles.rowRight}>
                      <Text style={styles.when}>{dayLabel(n.created_at)}</Text>
                      {!n.read ? <View style={styles.unreadDot} /> : null}
                    </View>
                  </Pressable>
                )),
              )}
            </View>
          )}
        </ScrollView>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: palette.bg1 },
  header: {
    flexDirection: "row", alignItems: "center", paddingHorizontal: 14, paddingVertical: 8,
  },
  back: { padding: 8 },
  backGlyph: { fontSize: 24, color: "#0F2B2A" },
  headerAction: { paddingHorizontal: 10, paddingVertical: 6 },
  headerActionText: { color: brand.tealDeep, fontWeight: "700", fontSize: 14 },
  headerActionOff: { color: "#A9BFBD" },

  title: {
    fontSize: 38, fontWeight: "800", color: "#0F2B2A", paddingHorizontal: 20,
    paddingTop: 4, paddingBottom: 18, letterSpacing: -0.8,
  },

  body: { paddingHorizontal: 16 },
  loading: { paddingVertical: 48, alignItems: "center" },
  empty: { textAlign: "center", color: "#6E8886", paddingVertical: 48, paddingHorizontal: 30, lineHeight: 21 },
  error: { color: "#B3392E", paddingVertical: 24, textAlign: "center" },

  card: {
    backgroundColor: "#FFFFFF", borderRadius: 18, paddingHorizontal: 16,
    shadowColor: "#0A3E3B", shadowOpacity: 0.05, shadowRadius: 12,
    shadowOffset: { width: 0, height: 4 }, elevation: 2,
  },
  row: { flexDirection: "row", paddingVertical: 16, alignItems: "flex-start" },
  rowDivided: { borderTopWidth: 1, borderTopColor: "#EFF5F4" },
  iconWrap: {
    width: 26, height: 26, borderRadius: 13, borderWidth: 1.5, borderColor: brand.tealDeep,
    alignItems: "center", justifyContent: "center", marginTop: 2,
  },
  icon: { color: brand.tealDeep, fontSize: 13, fontWeight: "700" },
  rowBody: { flex: 1, paddingHorizontal: 12 },
  rowTitle: { fontSize: 16, fontWeight: "700", color: "#0F2B2A" },
  rowText: { fontSize: 14, color: "#37504E", marginTop: 3, lineHeight: 19 },
  rowCategory: { fontSize: 13, color: "#7D9593", marginTop: 5 },
  rowRight: { alignItems: "flex-end", minWidth: 68 },
  when: { fontSize: 13, color: "#37504E", fontWeight: "600" },
  unreadDot: {
    width: 9, height: 9, borderRadius: 5, backgroundColor: brand.teal, marginTop: 7,
  },
});
