/**
 * Shared banking pieces: a transaction row, the receipt sheet, and transaction search.
 */
import React, { useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  ScrollView,
  Share,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { getReceipt, searchTransactions } from "../api";
import { brand } from "../theme";
import { IconTile, fx } from "./Fintech";
import { GlassSheetBg } from "./Glass";
import { money } from "./Pickers";

function iconFor(t) {
  const type = String(t?.type || "").toLowerCase();
  if (type.includes("charge")) return "pricetag-outline";
  if (type.includes("transfer")) return "swap-horizontal-outline";
  if (Number(t?.amount) > 0) return "arrow-down-outline";
  return "arrow-up-outline";
}

export function dateLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? String(iso).slice(0, 10)
    : d.toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric" });
}

/** One transaction line: icon tile, payee and date, signed amount. */
export function TxRow({ t, onPress, hidden }) {
  const amt = Number(t.amount || 0);
  return (
    <Pressable onPress={onPress} style={({ pressed }) => [s.row, pressed && { opacity: 0.75 }]}>
      <IconTile icon={iconFor(t)} size={40} />
      <View style={{ flex: 1, marginLeft: 12 }}>
        <Text style={s.rowTitle} numberOfLines={1}>{t.merchant || t.type || "Transaction"}</Text>
        <Text style={s.rowSub}>{dateLabel(t.at)}{t.status ? ` · ${String(t.status).toLowerCase()}` : ""}</Text>
      </View>
      <Text style={[s.rowAmt, amt < 0 ? s.out : s.in]}>
        {hidden ? "••••" : `${amt < 0 ? "−" : "+"} ${money(Math.abs(amt), t.currency)}`}
      </Text>
    </Pressable>
  );
}

/** Receipt for one transaction, shareable as text. */
export function ReceiptSheet({ visible, authHeader, transactionId, onClose }) {
  const insets = useSafeAreaInsets();
  const [r, setR] = useState(null);
  const [err, setErr] = useState("");
  const [reporting, setReporting] = useState(false);
  // Required lazily: Services imports this file, so a top-level import would be circular.
  const { HelpSheet } = require("../screens/Services");

  useEffect(() => {
    if (!visible || !transactionId) return;
    let cancelled = false;
    setR(null);
    setErr("");
    getReceipt(authHeader, transactionId)
      .then((d) => !cancelled && setR(d))
      .catch((e) => !cancelled && setErr(e?.message || "Could not load the receipt"));
    return () => {
      cancelled = true;
    };
  }, [visible, transactionId, authHeader]);

  const share = () => {
    if (!r) return;
    const lines = [
      "First National Bank — payment receipt",
      `Date: ${dateLabel(r.date)}`,
      `To: ${r.to || "—"}`,
      `Amount: ${money(r.amount, r.currency)}`,
      ...(r.fee ? [`Fee: ${money(r.fee, r.currency)}`] : []),
      `From account: ${r.from_account}`,
      `Reference: ${r.transaction_id}`,
      `Status: ${r.status || "COMPLETED"}`,
    ];
    Share.share({ message: lines.join("\n") }).catch(() => {});
  };

  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <View style={s.sheetRoot}>
        <Pressable style={s.backdrop} onPress={onClose} />
        <View style={[s.sheet, { paddingBottom: insets.bottom + 18 }]}>
          <GlassSheetBg />
          <View style={s.handle} />
          {!r && !err ? <ActivityIndicator color={brand.tealDeep} style={{ marginVertical: 40 }} /> : null}
          {err ? <Text style={s.err}>{err}</Text> : null}
          {r ? (
            <>
              <View style={s.check}>
                <Ionicons name="checkmark" size={30} color="#FFFFFF" />
              </View>
              <Text style={s.amount}>{money(r.amount, r.currency)}</Text>
              <Text style={s.to}>to {r.to || "—"}</Text>
              <View style={s.card}>
                {[
                  ["Date", dateLabel(r.date)],
                  ["Status", String(r.status || "COMPLETED").toLowerCase()],
                  ["From account", r.from_account],
                  ["Fee", r.fee ? money(r.fee, r.currency) : "Free"],
                  ["Reference", r.transaction_id],
                ].map(([k, v], i) => (
                  <View key={k} style={[s.kv, i > 0 && s.kvLine]}>
                    <Text style={s.k}>{k}</Text>
                    <Text style={s.v} numberOfLines={1}>{v}</Text>
                  </View>
                ))}
              </View>
              <Pressable style={s.share} onPress={share}>
                <Ionicons name="share-outline" size={18} color="#FFFFFF" />
                <Text style={s.shareText}>Share receipt</Text>
              </Pressable>
              <Pressable style={s.report} onPress={() => setReporting(true)}>
                <Text style={s.reportText}>Report a problem with this</Text>
              </Pressable>
            </>
          ) : null}
          <Pressable onPress={onClose} style={s.close}>
            <Text style={s.closeText}>Close</Text>
          </Pressable>
        </View>
      </View>
      <HelpSheet visible={reporting} transactionId={transactionId} onClose={() => setReporting(false)} />
    </Modal>
  );
}

/** Full-screen search across every account. */
export function TransactionSearchSheet({ visible, authHeader, onClose, onOpenReceipt, initialQuery = "" }) {
  const insets = useSafeAreaInsets();
  const [q, setQ] = useState("");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const timer = useRef(null);

  const run = (text) => {
    setLoading(true);
    searchTransactions(authHeader, { q: text, limit: 60 })
      .then(setRows)
      .catch(() => setRows([]))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (visible) {
      setQ(initialQuery);
      run(initialQuery);
    } else setQ("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible]);

  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <View style={[s.searchRoot, { paddingTop: insets.top + 8 }]}>
        <View style={s.searchBar}>
          <Ionicons name="search" size={18} color={fx.inkSoft} />
          <TextInput
            style={s.searchInput}
            value={q}
            autoFocus
            placeholder="Search payee, reference or amount"
            placeholderTextColor="#9BB3B1"
            onChangeText={(t) => {
              setQ(t);
              clearTimeout(timer.current);
              timer.current = setTimeout(() => run(t.trim()), 300);
            }}
            returnKeyType="search"
          />
          <Pressable onPress={onClose} hitSlop={10}>
            <Text style={s.cancel}>Cancel</Text>
          </Pressable>
        </View>
        <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: insets.bottom + 30 }}
          keyboardShouldPersistTaps="handled">
          {loading ? <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 30 }} /> : null}
          {!loading && rows.length === 0 ? (
            <Text style={s.empty}>{q ? "Nothing matches that search." : "No transactions yet."}</Text>
          ) : null}
          {rows.map((t, i) => (
            <TxRow key={`${t.transaction_id}-${i}`} t={t} onPress={() => onOpenReceipt?.(t.transaction_id)} />
          ))}
        </ScrollView>
      </View>
    </Modal>
  );
}

const s = StyleSheet.create({
  row: { flexDirection: "row", alignItems: "center", paddingVertical: 10 },
  rowTitle: { fontSize: 15, fontWeight: "700", color: fx.ink },
  rowSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  rowAmt: { fontSize: 15, fontWeight: "800" },
  out: { color: fx.ink },
  in: { color: "#0E8A5F" },

  sheetRoot: { flex: 1, justifyContent: "flex-end" },
  backdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.34)" },
  sheet: {
    backgroundColor: "transparent", borderTopLeftRadius: 28, borderTopRightRadius: 28,
    paddingHorizontal: 20, paddingTop: 10, alignItems: "stretch",
  },
  handle: {
    alignSelf: "center", width: 42, height: 5, borderRadius: 3,
    backgroundColor: "rgba(0,125,119,0.25)", marginBottom: 16,
  },
  check: {
    alignSelf: "center", width: 58, height: 58, borderRadius: 29, backgroundColor: brand.teal,
    alignItems: "center", justifyContent: "center",
  },
  amount: { textAlign: "center", fontSize: 32, fontWeight: "800", color: fx.ink, marginTop: 12, letterSpacing: -0.8 },
  to: { textAlign: "center", fontSize: 15, color: fx.inkSoft, marginTop: 4 },
  card: {
    marginTop: 18, backgroundColor: "rgba(255,255,255,0.8)", borderRadius: 20, paddingHorizontal: 16,
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
  },
  kv: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 13 },
  kvLine: { borderTopWidth: 1, borderTopColor: "#EEF4F3" },
  k: { fontSize: 14, color: fx.inkSoft },
  v: { fontSize: 14, fontWeight: "700", color: fx.ink, maxWidth: "62%" },
  share: {
    marginTop: 18, height: 54, borderRadius: 18, backgroundColor: brand.tealDeep,
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
  },
  shareText: { color: "#FFFFFF", fontSize: 16, fontWeight: "700" },
  close: { alignItems: "center", paddingVertical: 14 },
  report: { alignItems: "center", paddingTop: 14 },
  reportText: { fontSize: 14, fontWeight: "700", color: "#B3392E" },
  closeText: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
  err: { color: "#B3392E", textAlign: "center", marginVertical: 30 },

  searchRoot: { flex: 1, backgroundColor: "#F5FBFA" },
  searchBar: {
    flexDirection: "row", alignItems: "center", gap: 8, marginHorizontal: 16, paddingHorizontal: 14,
    height: 48, borderRadius: 16, backgroundColor: "#FFFFFF", borderWidth: 1,
    borderColor: "rgba(11,31,30,0.08)",
  },
  searchInput: { flex: 1, fontSize: 16, color: fx.ink },
  cancel: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
  empty: { textAlign: "center", color: fx.inkSoft, marginTop: 30 },
});
