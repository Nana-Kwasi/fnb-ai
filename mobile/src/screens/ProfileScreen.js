import React, { useState, useEffect } from "react";
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  ScrollView,
  Alert,
} from "react-native";
import { useAuth } from "../context/AuthContext";
import { getMyAccounts, deposit, updateLimit } from "../api";
import { Screen } from "../components/Glass";
import { SCROLL_BOTTOM_INSET } from "../theme";

export default function ProfileScreen() {
  const { user, authHeader, setUser } = useAuth();
  const [accounts, setAccounts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [depositAcc, setDepositAcc] = useState("");
  const [depositAmount, setDepositAmount] = useState("");
  const [limitAcc, setLimitAcc] = useState("");
  const [limitValue, setLimitValue] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [msg, setMsg] = useState("");

  const load = async () => {
    if (!authHeader) return;
    setLoading(true);
    try {
      const list = await getMyAccounts(authHeader);
      setAccounts(list || []);
      if (list?.length && !depositAcc) setDepositAcc(list[0].account_id);
      if (list?.length && !limitAcc) setLimitAcc(list[0].account_id);
    } catch (_) {}
    setLoading(false);
  };

  useEffect(() => {
    load();
  }, [authHeader]);

  const doDeposit = async () => {
    const acc = depositAcc || accounts[0]?.account_id;
    const amt = parseFloat(depositAmount);
    if (!acc || !(amt > 0)) {
      setMsg("Select account and enter amount");
      return;
    }
    setSubmitting(true);
    setMsg("");
    try {
      await deposit(authHeader, { account_id: acc, amount: amt });
      setMsg("Deposit successful");
      setDepositAmount("");
      load();
    } catch (e) {
      setMsg(e.message || "Deposit failed");
    } finally {
      setSubmitting(false);
    }
  };

  const doSetLimit = async () => {
    const acc = limitAcc || accounts[0]?.account_id;
    const val = limitValue === "" || limitValue === "none" ? null : parseFloat(limitValue);
    if (!acc) {
      setMsg("Select account");
      return;
    }
    setSubmitting(true);
    setMsg("");
    try {
      await updateLimit(authHeader, { account_id: acc, daily_transfer_limit: val });
      setMsg("Limit updated");
      load();
    } catch (e) {
      setMsg(e.message || "Update failed");
    } finally {
      setSubmitting(false);
    }
  };

  const logout = () => {
    Alert.alert("Sign out", "Sign out of this account?", [
      { text: "Cancel", style: "cancel" },
      { text: "Sign out", style: "destructive", onPress: () => setUser(null, null) },
    ]);
  };

  if (loading && accounts.length === 0) {
    return (
      <View style={styles.centered}>
        <ActivityIndicator size="large" color="#00A9A0" />
      </View>
    );
  }

  return (
    <Screen>
      <ScrollView contentContainerStyle={[styles.scroll, { paddingBottom: SCROLL_BOTTOM_INSET }]} showsVerticalScrollIndicator={false}>
        <View style={styles.header}>
          <View style={styles.avatar}>
            <Text style={styles.avatarText}>{(user?.username || "?").charAt(0).toUpperCase()}</Text>
          </View>
          <Text style={styles.name}>{user?.username}</Text>
          <Text style={styles.subtitle}>Account holder</Text>
        </View>

        <View style={styles.card}>
          <Text style={styles.cardTitle}>Deposit</Text>
          <Text style={styles.cardDesc}>Add funds to your account</Text>
          <Text style={styles.label}>Account</Text>
          <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.chipRow}>
            {accounts.map((a) => (
              <TouchableOpacity
                key={a.account_id}
                style={[styles.chip, depositAcc === a.account_id && styles.chipActive]}
                onPress={() => setDepositAcc(a.account_id)}
              >
                <Text style={styles.chipText} numberOfLines={1}>{a.name || a.account_id}</Text>
              </TouchableOpacity>
            ))}
          </ScrollView>
          <Text style={styles.label}>Amount</Text>
          <TextInput
            style={styles.input}
            value={depositAmount}
            onChangeText={setDepositAmount}
            placeholder="0.00"
            placeholderTextColor="#8AA5A3"
            keyboardType="decimal-pad"
          />
          <TouchableOpacity style={[styles.primaryBtn, submitting && styles.btnDisabled]} onPress={doDeposit} disabled={submitting}>
            {submitting ? <ActivityIndicator color="#fff" size="small" /> : <Text style={styles.primaryBtnText}>Deposit</Text>}
          </TouchableOpacity>
        </View>

        <View style={styles.card}>
          <Text style={styles.cardTitle}>Daily transfer limit</Text>
          <Text style={styles.cardDesc}>Set a daily cap for transfers</Text>
          <Text style={styles.label}>Account</Text>
          <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.chipRow}>
            {accounts.map((a) => (
              <TouchableOpacity
                key={a.account_id}
                style={[styles.chip, limitAcc === a.account_id && styles.chipActive]}
                onPress={() => setLimitAcc(a.account_id)}
              >
                <Text style={styles.chipText} numberOfLines={1}>{a.name || a.account_id}</Text>
              </TouchableOpacity>
            ))}
          </ScrollView>
          <Text style={styles.label}>Limit amount (leave empty for no limit)</Text>
          <TextInput
            style={styles.input}
            value={limitValue}
            onChangeText={setLimitValue}
            placeholder="e.g. 5000"
            placeholderTextColor="#8AA5A3"
            keyboardType="decimal-pad"
          />
          <TouchableOpacity style={[styles.secondaryBtn, submitting && styles.btnDisabled]} onPress={doSetLimit} disabled={submitting}>
            <Text style={styles.secondaryBtnText}>Update limit</Text>
          </TouchableOpacity>
        </View>

        {msg ? <Text style={styles.msg}>{msg}</Text> : null}

        <TouchableOpacity style={styles.logoutBtn} onPress={logout} activeOpacity={0.8}>
          <Text style={styles.logoutText}>Sign out</Text>
        </TouchableOpacity>
        <View style={styles.bottomPad} />
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  scroll: { padding: 20, paddingTop: 16, paddingBottom: 32 },
  centered: { flex: 1, justifyContent: "center", alignItems: "center", backgroundColor: "transparent" },
  header: {
    alignItems: "center",
    paddingVertical: 24,
    marginBottom: 8,
  },
  avatar: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: "#007D77",
    justifyContent: "center",
    alignItems: "center",
    marginBottom: 12,
  },
  avatarText: { fontSize: 28, fontWeight: "700", color: "#0F2B2A" },
  name: { fontSize: 20, fontWeight: "700", color: "#0F2B2A", marginBottom: 2 },
  subtitle: { fontSize: 13, color: "#8AA5A3" },
  card: {
    backgroundColor: "rgba(15,43,42,0.05)",
    borderRadius: 16,
    padding: 20,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.18)",
  },
  cardTitle: { fontSize: 17, fontWeight: "700", color: "#0F2B2A", marginBottom: 4 },
  cardDesc: { fontSize: 13, color: "#4A6B69", marginBottom: 16 },
  label: { fontSize: 12, color: "#4A6B69", marginBottom: 6, textTransform: "uppercase" },
  chipRow: { marginBottom: 12 },
  chip: {
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 16,
    backgroundColor: "transparent",
    marginRight: 10,
  },
  chipActive: { backgroundColor: "#007D77", borderWidth: 1.5, borderColor: "#00A9A0" },
  chipText: { color: "#0F2B2A", fontSize: 14 },
  input: {
    backgroundColor: "transparent",
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.18)",
    borderRadius: 16,
    padding: 14,
    color: "#0F2B2A",
    fontSize: 16,
    marginBottom: 14,
  },
  primaryBtn: {
    backgroundColor: "#0E9F6E",
    padding: 14,
    borderRadius: 16,
    alignItems: "center",
  },
  secondaryBtn: {
    backgroundColor: "transparent",
    padding: 14,
    borderRadius: 16,
    alignItems: "center",
    borderWidth: 1.5,
    borderColor: "#8AA5A3",
  },
  btnDisabled: { opacity: 0.6 },
  primaryBtnText: { color: "#fff", fontWeight: "700", fontSize: 16 },
  secondaryBtnText: { color: "#0F2B2A", fontWeight: "600", fontSize: 15 },
  msg: { fontSize: 14, color: "#0E9F6E", marginBottom: 16, textAlign: "center" },
  logoutBtn: {
    marginTop: 8,
    padding: 16,
    alignItems: "center",
    borderRadius: 16,
    backgroundColor: "rgba(248,113,113,0.12)",
    borderWidth: 1,
    borderColor: "#E02424",
  },
  logoutText: { color: "#E02424", fontSize: 16, fontWeight: "600" },
  bottomPad: { height: 24 },
});
