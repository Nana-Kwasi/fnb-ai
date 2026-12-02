import React, { useEffect, useState } from "react";
import {
  View,
  Text,
  FlatList,
  Pressable,
  StyleSheet,
  ActivityIndicator,
  RefreshControl,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import { getMyAccounts, getTransactions } from "../api";
import { GlassCard, Pill, Screen, SectionLabel } from "../components/Glass";
import { palette, radius, SCROLL_BOTTOM_INSET, spacing, type } from "../theme";

const money = (v, ccy) =>
  `${ccy || ""} ${Number(v || 0).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`.trim();

function AccountCard({ account, onPress }) {
  return (
    <Pressable onPress={() => onPress(account.account_id)} style={({ pressed }) => ({
      opacity: pressed ? 0.85 : 1,
      transform: [{ scale: pressed ? 0.99 : 1 }],
      marginBottom: spacing.sm,
    })}>
      <GlassCard>
        <View style={styles.accTop}>
          <View style={styles.accIcon}>
            <Ionicons name="wallet" size={17} color={palette.accent} />
          </View>
          <View style={{ flex: 1 }}>
            <Text style={styles.accName} numberOfLines={1}>
              {account.name || account.account_id}
            </Text>
            <Text style={styles.accId} numberOfLines={1}>
              {account.account_id}
            </Text>
          </View>
          <Ionicons name="chevron-forward" size={17} color={palette.textFaint} />
        </View>
        {/* The balance is the reason this screen exists — it gets the display size, and the
            metadata around it stays quiet. */}
        <Text style={styles.balance}>{money(account.balance, account.currency)}</Text>
        {account.daily_limit != null && (
          <Pill tone="neutral" style={{ marginTop: spacing.xs }}>
            Daily limit {money(account.daily_limit, account.currency)}
          </Pill>
        )}
      </GlassCard>
    </Pressable>
  );
}

function TxRow({ tx }) {
  const amt = Number(tx.amount || 0);
  const credit = amt > 0;
  return (
    <GlassCard style={{ marginBottom: spacing.xs }} padded={false}>
      <View style={styles.txRow}>
        <View style={[styles.txIcon, { backgroundColor: credit ? "rgba(52,211,153,0.14)" : "rgba(255,255,255,0.07)" }]}>
          <Ionicons
            name={credit ? "arrow-down" : "arrow-up"}
            size={15}
            color={credit ? palette.success : palette.textDim}
          />
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.txMerchant} numberOfLines={1}>{tx.merchant || "—"}</Text>
          <Text style={styles.txMeta}>
            {tx.at ? new Date(tx.at).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : ""}
          </Text>
        </View>
        <Text style={[styles.txAmount, { color: credit ? palette.success : palette.text }]}>
          {credit ? "+" : ""}{money(amt, tx.currency)}
        </Text>
      </View>
    </GlassCard>
  );
}

export default function HomeScreen() {
  const { authHeader, isLoggedIn } = useAuth();
  const insets = useSafeAreaInsets();
  const [accounts, setAccounts] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [transactions, setTransactions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const loadAccounts = async (isRefresh = false) => {
    if (!authHeader) return;
    isRefresh ? setRefreshing(true) : setLoading(true);
    setError("");
    try {
      const list = await getMyAccounts(authHeader);
      setAccounts(list || []);
    } catch (e) {
      setError(e.message || "Failed to load accounts");
    } finally {
      isRefresh ? setRefreshing(false) : setLoading(false);
    }
  };

  const loadTransactions = async (accountId) => {
    setError("");
    try {
      const list = await getTransactions(accountId);
      setTransactions(Array.isArray(list) ? list : []);
    } catch (e) {
      setError(e.message || "Failed to load transactions");
      setTransactions([]);
    }
  };

  useEffect(() => {
    if (isLoggedIn && authHeader) loadAccounts();
  }, [isLoggedIn, authHeader]);

  useEffect(() => {
    if (selectedId) loadTransactions(selectedId);
  }, [selectedId]);

  // Header is transparent, so screens pad for the status bar themselves.
  const top = { paddingTop: insets.top + 56 };
  // Every list clears the floating tab bar. Without this the last row is unreachable.
  const listPad = { paddingBottom: SCROLL_BOTTOM_INSET };

  if (!isLoggedIn) {
    return (
      <Screen>
        <View style={[styles.container, top]}>
          <Text style={styles.hint}>Sign in to see your accounts.</Text>
        </View>
      </Screen>
    );
  }

  if (selectedId) {
    const account = accounts.find((a) => a.account_id === selectedId);
    const total = transactions.reduce((s, t) => s + Number(t.amount || 0), 0);
    return (
      <Screen>
        <View style={[styles.container, top]}>
          <Pressable onPress={() => setSelectedId(null)} style={styles.back} hitSlop={10}>
            <Ionicons name="chevron-back" size={18} color={palette.accent} />
            <Text style={styles.backText}>Accounts</Text>
          </Pressable>
          <Text style={styles.title} numberOfLines={1}>{account?.name || selectedId}</Text>
          {account && (
            <Text style={styles.subBalance}>{money(account.balance, account.currency)}</Text>
          )}
          {error ? <Text style={styles.error}>{error}</Text> : null}
          <SectionLabel style={{ marginTop: spacing.md }}>
            Activity {transactions.length ? `· net ${total > 0 ? "+" : ""}${total.toFixed(2)}` : ""}
          </SectionLabel>
          <FlatList
            data={transactions}
            keyExtractor={(item, i) => String(item.transaction_id ?? i) + i}
            renderItem={({ item }) => <TxRow tx={item} />}
            contentContainerStyle={
              transactions.length === 0
                ? { flexGrow: 1, justifyContent: "center", ...listPad }
                : listPad
            }
            showsVerticalScrollIndicator={false}
            ListEmptyComponent={<Text style={styles.empty}>No transactions yet</Text>}
          />
        </View>
      </Screen>
    );
  }

  const totalBalance = accounts.reduce((s, a) => s + Number(a.balance || 0), 0);
  const ccy = accounts[0]?.currency;

  return (
    <Screen>
      <View style={[styles.container, top]}>
        <Text style={styles.eyebrow}>Total balance</Text>
        <Text style={styles.display}>{money(totalBalance, ccy)}</Text>
        {error ? <Text style={styles.error}>{error}</Text> : null}

        <SectionLabel style={{ marginTop: spacing.lg }}>
          {accounts.length === 1 ? "Your account" : `Your accounts · ${accounts.length}`}
        </SectionLabel>

        {loading && accounts.length === 0 ? (
          <ActivityIndicator style={{ marginTop: 28 }} color={palette.accent} />
        ) : (
          <FlatList
            data={accounts}
            keyExtractor={(item) => item.account_id}
            renderItem={({ item }) => <AccountCard account={item} onPress={setSelectedId} />}
            contentContainerStyle={
              accounts.length === 0
                ? { flexGrow: 1, justifyContent: "center", ...listPad }
                : listPad
            }
            showsVerticalScrollIndicator={false}
            refreshControl={
              <RefreshControl
                refreshing={refreshing}
                onRefresh={() => loadAccounts(true)}
                tintColor={palette.accent}
              />
            }
            ListEmptyComponent={<Text style={styles.empty}>No accounts yet</Text>}
          />
        )}
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, paddingHorizontal: spacing.md },
  eyebrow: { ...type.micro, color: palette.textFaint },
  display: { ...type.display, color: palette.text, marginTop: 2 },
  title: { ...type.title, color: palette.text },
  subBalance: { ...type.heading, color: palette.accent, marginTop: 2 },
  hint: { ...type.body, color: palette.textDim },
  error: { ...type.caption, color: palette.warning, marginTop: spacing.sm },
  empty: { ...type.body, color: palette.textFaint, textAlign: "center" },
  back: { flexDirection: "row", alignItems: "center", marginBottom: spacing.sm },
  backText: { ...type.body, color: palette.accent },
  accTop: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
  accIcon: {
    width: 34,
    height: 34,
    borderRadius: radius.sm,
    backgroundColor: "rgba(34,211,238,0.14)",
    alignItems: "center",
    justifyContent: "center",
  },
  accName: { ...type.heading, color: palette.text },
  accId: { ...type.caption, color: palette.textFaint, marginTop: 1 },
  balance: { ...type.title, color: palette.text, marginTop: spacing.sm },
  txRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    paddingVertical: 12,
    paddingHorizontal: spacing.md,
  },
  txIcon: {
    width: 30,
    height: 30,
    borderRadius: radius.pill,
    alignItems: "center",
    justifyContent: "center",
  },
  txMerchant: { ...type.body, color: palette.text },
  txMeta: { ...type.caption, color: palette.textFaint, marginTop: 1 },
  txAmount: { ...type.label, marginLeft: spacing.xs },
});
