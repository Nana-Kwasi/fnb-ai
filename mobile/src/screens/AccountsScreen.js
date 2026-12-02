import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import { getAccounts, getNotifications, saveAccountPrefs } from "../api";
import { brand, palette } from "../theme";
import NotificationsSheet from "../components/NotificationsSheet";

/**
 * What the customer sees first: what they hold, and what it is worth.
 *
 * Grouped by product type because that is how a bank statement is organised and how customers
 * ask about their money ("my cheque account", not "account 1011010235109"). The grouping comes
 * from the server rather than being inferred here, so a bank that adds a product type gets a
 * new section without an app release.
 *
 * A negative balance is shown as `- GHS 9.98` rather than `GHS -9.98`. The minus sign carries
 * the meaning and putting it in front of the currency is where the eye looks for it.
 */

function money(amount, currency) {
  const n = Number(amount || 0);
  const body = `${currency} ${Math.abs(n).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
  return n < 0 ? `- ${body}` : body;
}

function initials(name) {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  return (parts.slice(0, 2).map((p) => p[0]).join("") || "FK").toUpperCase();
}

export default function AccountsScreen({ navigation }) {
  const insets = useSafeAreaInsets();
  const { user, authHeader } = useAuth();

  const [groups, setGroups] = useState([]);
  const [holder, setHolder] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [unread, setUnread] = useState(0);
  const [notesOpen, setNotesOpen] = useState(false);
  const [editing, setEditing] = useState(false);

  const load = useCallback(
    async ({ silent = false } = {}) => {
      if (!authHeader) return;
      if (!silent) setLoading(true);
      setError("");
      try {
        // Both in parallel: the bell's count is part of this screen's first paint, and asking
        // for it after the accounts have landed makes the badge pop in late.
        const [acc, notes] = await Promise.all([
          getAccounts(authHeader, { includeHidden: editing }),
          getNotifications(authHeader, { limit: 1 }).catch(() => ({ unread: 0 })),
        ]);
        setGroups(acc.groups || []);
        setHolder(acc.holder_name || "");
        setUnread(Number(notes.unread || 0));
      } catch (e) {
        setError(e?.message || "Could not load your accounts");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [authHeader, editing],
  );

  useEffect(() => {
    load();
  }, [load]);

  // Balances change while the app is open — a payment made in the sheet, a scheduled transfer
  // running. Refresh whenever this screen comes back into view rather than only on mount.
  useEffect(() => {
    const unsub = navigation?.addListener?.("focus", () => load({ silent: true }));
    return unsub;
  }, [navigation, load]);

  const total = useMemo(
    () =>
      groups
        .flatMap((g) => g.accounts || [])
        .reduce((sum, a) => sum + Number(a.balance || 0), 0),
    [groups],
  );
  const currency = groups[0]?.accounts?.[0]?.currency || "GHS";

  return (
    <View style={styles.root}>
      <View style={[styles.header, { paddingTop: insets.top + 8 }]}>
        <View style={styles.avatar}>
          <Text style={styles.avatarText}>{initials(holder || user?.username)}</Text>
        </View>
        <View style={styles.headerText}>
          <Text style={styles.name} numberOfLines={1}>
            {(holder || user?.username || "").toUpperCase()}
          </Text>
          <Text style={styles.segment}>Personal</Text>
        </View>
        <Pressable
          onPress={() => setNotesOpen(true)}
          hitSlop={10}
          style={styles.bell}
          accessibilityLabel={unread ? `${unread} unread notifications` : "Notifications"}
        >
          <Text style={styles.bellGlyph}>🔔</Text>
          {unread > 0 ? <View style={styles.dot} /> : null}
        </Pressable>
      </View>

      <View style={styles.tabStrip}>
        <View style={styles.tabActive}>
          <Text style={styles.tabActiveText}>Accounts</Text>
        </View>
      </View>

      <ScrollView
        style={styles.body}
        contentContainerStyle={[styles.bodyContent, { paddingBottom: insets.bottom + 150 }]}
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
            <Pressable onPress={() => load()} style={styles.retry}>
              <Text style={styles.retryText}>Try again</Text>
            </Pressable>
          </View>
        ) : groups.length === 0 ? (
          <Text style={styles.empty}>No accounts on this profile yet.</Text>
        ) : (
          groups.map((group) => (
            <View key={group.key} style={styles.card}>
              <Text style={styles.cardTitle}>{(group.label || "").toUpperCase()}</Text>
              {(group.accounts || []).map((a, i) => (
                <View
                  key={a.account_id}
                  style={[styles.row, i > 0 && styles.rowSpaced]}
                >
                  <View style={styles.rowLeft}>
                    <Text style={styles.product} numberOfLines={2}>
                      {a.product_name}
                    </Text>
                    <Text style={styles.number}>{a.account_id}</Text>
                  </View>
                  <View style={styles.rowRight}>
                    <Text
                      style={[styles.balance, Number(a.balance) < 0 && styles.balanceNegative]}
                    >
                      {money(a.balance, a.currency)}
                    </Text>
                    <Text style={styles.balanceLabel}>Available balance</Text>
                  </View>
                </View>
              ))}
            </View>
          ))
        )}

        {!loading && !error && groups.length > 0 ? (
          <>
            <View style={styles.totalRow}>
              <Text style={styles.totalLabel}>Total across listed accounts</Text>
              <Text style={styles.totalValue}>{money(total, currency)}</Text>
            </View>

            <Pressable style={styles.editWrap} onPress={() => setEditing(true)}>
              <View style={styles.editButton}>
                <Text style={styles.editGlyph}>✎</Text>
              </View>
              <Text style={styles.editLabel}>Edit accounts</Text>
            </Pressable>
          </>
        ) : null}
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

      <EditAccountsSheet
        visible={editing}
        authHeader={authHeader}
        onClose={() => {
          setEditing(false);
          load({ silent: true });
        }}
      />
    </View>
  );
}

/**
 * "Edit accounts": rename, reorder, or take one off the list.
 *
 * Hiding does not close or delete anything, and says so — a control that looks like it might
 * remove an account is one nobody dares touch.
 */
function EditAccountsSheet({ visible, authHeader, onClose }) {
  const insets = useSafeAreaInsets();
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (!visible || !authHeader) return;
    let cancelled = false;
    (async () => {
      try {
        const d = await getAccounts(authHeader, { includeHidden: true });
        if (!cancelled) setRows(d.accounts || []);
      } catch (e) {
        if (!cancelled) setErr(e?.message || "Could not load accounts");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [visible, authHeader]);

  const save = async (account, patch) => {
    setBusy(true);
    setErr("");
    try {
      await saveAccountPrefs(authHeader, { account_id: account.account_id, ...patch });
      setRows((prev) =>
        prev.map((r) => (r.account_id === account.account_id ? { ...r, ...patch } : r)),
      );
    } catch (e) {
      setErr(e?.message || "Could not save that change");
    } finally {
      setBusy(false);
    }
  };

  const move = async (index, direction) => {
    const next = index + direction;
    if (next < 0 || next >= rows.length) return;
    const reordered = [...rows];
    [reordered[index], reordered[next]] = [reordered[next], reordered[index]];
    setRows(reordered);
    // Persisted as a position per account rather than a single list, so two devices editing at
    // once cannot swap the whole order out from under each other.
    setBusy(true);
    try {
      await Promise.all(
        reordered.map((r, i) =>
          saveAccountPrefs(authHeader, { account_id: r.account_id, display_order: i }),
        ),
      );
    } catch (e) {
      setErr(e?.message || "Could not save the new order");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal visible={visible} animationType="slide" transparent onRequestClose={onClose}>
      <View style={styles.editRoot}>
        <Pressable style={styles.editBackdrop} onPress={onClose} />
        <View style={[styles.editSheet, { paddingBottom: insets.bottom + 16 }]}>
          <View style={styles.editHandle} />
          <View style={styles.editHeader}>
            <Text style={styles.editTitle}>Edit accounts</Text>
            <Pressable onPress={onClose} hitSlop={10}>
              <Text style={styles.editDone}>Done</Text>
            </Pressable>
          </View>
          {err ? <Text style={styles.editError}>{err}</Text> : null}
          <ScrollView style={{ maxHeight: 420 }}>
            {rows.map((r, i) => (
              <View key={r.account_id} style={styles.editRow}>
                <View style={{ flex: 1 }}>
                  <TextInput
                    style={styles.editInput}
                    defaultValue={r.name || r.product_name}
                    placeholder="Account name"
                    placeholderTextColor="#9BB3B1"
                    onEndEditing={(e) => save(r, { name: e.nativeEvent.text })}
                  />
                  <Text style={styles.editNumber}>{r.account_id}</Text>
                </View>
                <View style={styles.editControls}>
                  <Pressable onPress={() => move(i, -1)} hitSlop={8} style={styles.arrow}>
                    <Text style={styles.arrowText}>↑</Text>
                  </Pressable>
                  <Pressable onPress={() => move(i, 1)} hitSlop={8} style={styles.arrow}>
                    <Text style={styles.arrowText}>↓</Text>
                  </Pressable>
                  <Switch
                    value={!r.is_hidden}
                    onValueChange={(on) => save(r, { is_hidden: !on })}
                    trackColor={{ true: brand.teal, false: "#D4E3E1" }}
                  />
                </View>
              </View>
            ))}
          </ScrollView>
          <Text style={styles.editNote}>
            Turning an account off only takes it off this list. Nothing is closed and no money
            moves. {busy ? "Saving…" : ""}
          </Text>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: palette.bg1 },

  header: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 18,
    paddingBottom: 14,
    backgroundColor: "#04605C",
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
    position: "absolute", top: 4, right: 4, width: 9, height: 9, borderRadius: 5,
    backgroundColor: brand.orange,
  },

  tabStrip: { backgroundColor: "#04605C", paddingHorizontal: 14, paddingBottom: 14 },
  tabActive: {
    alignSelf: "flex-start", backgroundColor: "#FFFFFF",
    paddingHorizontal: 18, paddingVertical: 9, borderRadius: 10,
  },
  tabActiveText: { color: brand.tealDeep, fontSize: 16, fontWeight: "700" },

  body: { flex: 1 },
  bodyContent: { padding: 16 },
  loading: { paddingVertical: 48, alignItems: "center" },
  empty: { textAlign: "center", color: "#6E8886", paddingVertical: 40 },

  errorBox: {
    backgroundColor: "#FFF3EC", borderRadius: 14, padding: 16, borderWidth: 1,
    borderColor: "#F6D3B8",
  },
  errorText: { color: "#A8521A", fontSize: 14 },
  retry: { marginTop: 10, alignSelf: "flex-start" },
  retryText: { color: brand.tealDeep, fontWeight: "700" },

  card: {
    backgroundColor: "#FFFFFF", borderRadius: 18, padding: 20, marginBottom: 16,
    shadowColor: "#0A3E3B", shadowOpacity: 0.06, shadowRadius: 14,
    shadowOffset: { width: 0, height: 5 }, elevation: 2,
  },
  cardTitle: {
    fontSize: 13, fontWeight: "800", letterSpacing: 0.9, color: "#0F2B2A", marginBottom: 16,
  },
  row: { flexDirection: "row", alignItems: "flex-start" },
  rowSpaced: { marginTop: 22 },
  rowLeft: { flex: 1, paddingRight: 12 },
  rowRight: { alignItems: "flex-end" },
  product: { fontSize: 17, fontWeight: "700", color: "#0F2B2A" },
  number: { fontSize: 14, color: "#6E8886", marginTop: 3 },
  balance: { fontSize: 17, fontWeight: "700", color: "#0F2B2A" },
  balanceNegative: { color: "#B3392E" },
  balanceLabel: { fontSize: 13, color: "#6E8886", marginTop: 3 },

  totalRow: {
    flexDirection: "row", justifyContent: "space-between", alignItems: "center",
    paddingHorizontal: 4, marginBottom: 22,
  },
  totalLabel: { fontSize: 13, color: "#6E8886" },
  totalValue: { fontSize: 15, fontWeight: "700", color: "#0F2B2A" },

  editWrap: { alignItems: "center", marginTop: 4 },
  editButton: {
    width: 62, height: 62, borderRadius: 31, backgroundColor: "#111111",
    alignItems: "center", justifyContent: "center",
  },
  editGlyph: { color: "#FFFFFF", fontSize: 22 },
  editLabel: { marginTop: 10, fontSize: 16, fontWeight: "700", color: brand.tealDeep },

  editRoot: { flex: 1, justifyContent: "flex-end" },
  editBackdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.34)" },
  editSheet: {
    backgroundColor: "#FFFFFF", borderTopLeftRadius: 24, borderTopRightRadius: 24,
    paddingHorizontal: 18, paddingTop: 10,
  },
  editHandle: {
    alignSelf: "center", width: 42, height: 5, borderRadius: 3,
    backgroundColor: "rgba(0,125,119,0.25)", marginBottom: 12,
  },
  editHeader: {
    flexDirection: "row", justifyContent: "space-between", alignItems: "center",
    marginBottom: 10,
  },
  editTitle: { fontSize: 18, fontWeight: "800", color: "#0F2B2A" },
  editDone: { fontSize: 16, fontWeight: "700", color: brand.tealDeep },
  editError: { color: "#B3392E", fontSize: 13, marginBottom: 8 },
  editRow: {
    flexDirection: "row", alignItems: "center", paddingVertical: 12,
    borderBottomWidth: 1, borderBottomColor: "#EDF3F2",
  },
  editInput: {
    fontSize: 16, fontWeight: "600", color: "#0F2B2A", paddingVertical: 2,
  },
  editNumber: { fontSize: 12, color: "#8AA3A1", marginTop: 2 },
  editControls: { flexDirection: "row", alignItems: "center", gap: 6 },
  arrow: { paddingHorizontal: 6, paddingVertical: 2 },
  arrowText: { fontSize: 17, color: brand.tealDeep, fontWeight: "700" },
  editNote: { fontSize: 12, color: "#7D9593", marginTop: 14, lineHeight: 17 },
});
