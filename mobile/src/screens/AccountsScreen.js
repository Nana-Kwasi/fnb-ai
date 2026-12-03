import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  RefreshControl,
  ScrollView,
  Share,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from "react-native";
import * as SecureStore from "expo-secure-store";
import { Ionicons } from "@expo/vector-icons";
import { ReceiptSheet, TransactionSearchSheet, TxRow, dateLabel } from "../components/Banking";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import {
  downloadOfficialStatement,
  downloadStatement,
  getAccounts,
  getDashboard,
  getNotifications,
  getSpending,
  saveAccountPrefs,
} from "../api";
import { brand, palette } from "../theme";
import NotificationsSheet from "../components/NotificationsSheet";
import { GlassIconButton, GlassPane, GlassSheetBg, Screen } from "../components/Glass";
import { fx } from "../components/Fintech";
import FnbLogo from "../components/FnbLogo";
import { TAB_CLEARANCE } from "../components/FnbTabBar";
import { LinearGradient } from "expo-linear-gradient";
import careOpener from "../careOpener";
import ServicesHub from "./Services";

const HIDE_KEY = "fnb_hide_balances";
const mask = (hidden, text) => (hidden ? "GHS ••••••" : text);

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/** An icon per product group, so a row reads before its text does. */
function groupIcon(key) {
  const k = String(key || "").toLowerCase();
  if (k.includes("sav")) return "trending-up-outline";
  if (k.includes("loan") || k.includes("credit")) return "card-outline";
  if (k.includes("invest") || k.includes("fixed")) return "bar-chart-outline";
  return "wallet-outline";
}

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
  const [dash, setDash] = useState(null);
  const [spend, setSpend] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [receiptTx, setReceiptTx] = useState(null);
  const [accountOpen, setAccountOpen] = useState(null);
  const [services, setServices] = useState(null); // null = closed, "" = hub, or a service key

  // Hide/show balances, remembered on this device.
  useEffect(() => {
    SecureStore.getItemAsync(HIDE_KEY).then((v) => setHidden(v === "1")).catch(() => {});
  }, []);
  const toggleHidden = () => {
    const next = !hidden;
    setHidden(next);
    SecureStore.setItemAsync(HIDE_KEY, next ? "1" : "0").catch(() => {});
  };

  const load = useCallback(
    async ({ silent = false } = {}) => {
      if (!authHeader) return;
      if (!silent) setLoading(true);
      setError("");
      try {
        // Both in parallel: the bell's count is part of this screen's first paint, and asking
        // for it after the accounts have landed makes the badge pop in late.
        const [acc, notes, d, sp] = await Promise.all([
          getAccounts(authHeader, { includeHidden: editing }),
          getNotifications(authHeader, { limit: 1 }).catch(() => ({ unread: 0 })),
          getDashboard(authHeader).catch(() => null),
          getSpending(authHeader).catch(() => null),
        ]);
        setDash(d);
        setSpend(sp);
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

  const displayName = holder || user?.username || "";

  const go = (start) => navigation?.navigate?.("Pay", { start });
  const firstName = String(displayName).split(" ")[0];

  return (
    <Screen>
      <View style={[styles.header, { paddingTop: insets.top + 8 }]}>
        <FnbLogo size={40} />
        <View style={{ flex: 1, marginLeft: 12 }}>
          <Text style={styles.hello}>{greeting()},</Text>
          <Text style={styles.helloName} numberOfLines={1}>{firstName || "Welcome"}</Text>
        </View>
        <GlassIconButton icon="search-outline" onPress={() => setSearchOpen(true)} label="Search transactions" />
        <View style={{ width: 10 }} />
        <GlassIconButton icon="notifications-outline" onPress={() => setNotesOpen(true)}
          label={unread ? `${unread} unread notifications` : "Notifications"}>
          {unread > 0 ? <View style={styles.bellDot} /> : null}
        </GlassIconButton>
      </View>

      <ScrollView
        style={styles.body}
        contentContainerStyle={[styles.bodyContent, { paddingBottom: TAB_CLEARANCE }]}
        showsVerticalScrollIndicator={false}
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
        {/* Balance: the one coloured card, frosted with soft light. */}
        <View style={styles.hero}>
          <LinearGradient colors={["#13BDB9", "#00A9AC", "#007A7D"]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={StyleSheet.absoluteFill} />
          <View pointerEvents="none" style={styles.heroGlow} />
          <View pointerEvents="none" style={styles.heroGlow2} />
          <View pointerEvents="none" style={styles.heroEdge} />
          <View style={styles.heroTop}>
            <Text style={styles.heroLabel}>Total balance</Text>
            <Pressable onPress={toggleHidden} hitSlop={12} style={styles.eye}
              accessibilityLabel={hidden ? "Show balances" : "Hide balances"}>
              <Ionicons name={hidden ? "eye-off-outline" : "eye-outline"} size={17} color="#FFFFFF" />
            </Pressable>
          </View>
          <Text style={styles.heroAmount} adjustsFontSizeToFit numberOfLines={1}>
            {loading ? "—" : mask(hidden, money(total, currency))}
          </Text>
          <Text style={styles.heroSub}>
            {groups.flatMap((g) => g.accounts || []).length} account{groups.flatMap((g) => g.accounts || []).length === 1 ? "" : "s"} · First National Bank Ghana
          </Text>
          <View style={styles.heroBtns}>
            <Pressable style={({ pressed }) => [styles.heroBtn, pressed && styles.pressed]} onPress={() => go("transfer")}>
              <Ionicons name="arrow-up" size={17} color={brand.tealDeep} />
              <Text style={styles.heroBtnText}>Send</Text>
            </Pressable>
            <Pressable style={({ pressed }) => [styles.heroBtnGlass, pressed && styles.pressed]} onPress={() => go("receive")}>
              <Ionicons name="arrow-down" size={17} color="#FFFFFF" />
              <Text style={styles.heroBtnGlassText}>Receive</Text>
            </Pressable>
          </View>
        </View>

        <GlassPane style={styles.quickPane} padded={false}>
          <View style={styles.quickRow}>
            {[
              ["scan-outline", "Scan", () => go("scan")],
              ["phone-portrait-outline", "Airtime", () => setServices("airtime")],
              ["wallet-outline", "MoMo", () => setServices("momo")],
              ["grid-outline", "More", () => setServices("")],
            ].map(([icon, label, onPress]) => (
              <Pressable key={label} onPress={onPress} style={({ pressed }) => [styles.quick, pressed && styles.pressed]}>
                <View style={styles.quickIcon}><Ionicons name={icon} size={22} color={brand.tealDeep} /></View>
                <Text style={styles.quickText}>{label}</Text>
              </Pressable>
            ))}
          </View>
        </GlassPane>

        {dash?.pending?.length ? (
          <GlassPane tint="rgba(255,244,232,0.85)">
            <Text style={[styles.sectionTitle, { color: "#9A5A12" }]}>Waiting on you</Text>
            {dash.pending.map((p) => (
              <View key={p.transaction_id} style={styles.pendingRow}>
                <Ionicons name={p.status === "COOLING" ? "time-outline" : "shield-checkmark-outline"} size={20} color={brand.orangeDeep} />
                <Text style={styles.pendingText}>
                  {money(p.amount, p.currency)} to {p.recipient || "a recipient"} —{" "}
                  {p.status === "COOLING" ? `safety pause, sends ${dateLabel(p.send_at)}` : "approve it with the code we sent you"}
                </Text>
              </View>
            ))}
          </GlassPane>
        ) : null}

        <View style={styles.sectionHead}>
          <Text style={styles.sectionTitle}>Accounts</Text>
          {!loading && !error && groups.length > 0 ? (
            <Pressable onPress={() => setEditing(true)} hitSlop={8}><Text style={styles.link}>Edit</Text></Pressable>
          ) : null}
        </View>
        {loading ? (
          <View style={styles.loading}><ActivityIndicator color={brand.tealDeep} /></View>
        ) : error ? (
          <GlassPane tint="rgba(255,243,236,0.9)">
            <Text style={styles.errorText}>{error}</Text>
            <Pressable onPress={() => load()} style={styles.retry}><Text style={styles.retryText}>Try again</Text></Pressable>
          </GlassPane>
        ) : groups.length === 0 ? (
          <Text style={styles.empty}>No accounts on this profile yet.</Text>
        ) : (
          <GlassPane padded={false}>
            {groups.flatMap((group) => (group.accounts || []).map((a) => ({ a, group }))).map(({ a, group }, i) => (
              <Pressable key={a.account_id} onPress={() => setAccountOpen(a)}
                style={({ pressed }) => [styles.accRow, i > 0 && styles.accLine, pressed && { backgroundColor: "rgba(0,169,172,0.05)" }]}>
                <View style={styles.accIcon}><Ionicons name={groupIcon(group.key)} size={20} color={brand.tealDeep} /></View>
                <View style={styles.rowLeft}>
                  <Text style={styles.product} numberOfLines={1}>{a.name || a.product_name}</Text>
                  <Text style={styles.number}>{group.label} · ••{String(a.account_id).slice(-4)}</Text>
                </View>
                <View style={styles.rowRight}>
                  <Text style={[styles.balance, Number(a.balance) < 0 && styles.balanceNegative]}>
                    {hidden ? "••••" : money(a.balance, a.currency)}
                  </Text>
                  <Text style={styles.balanceLabel}>Available</Text>
                </View>
              </Pressable>
            ))}
          </GlassPane>
        )}

        {spend ? (
          <Pressable onPress={() => setServices("insights")}>
            <GlassPane>
              <View style={styles.cardHead}>
                <Text style={styles.sectionTitle}>This month</Text>
                <Text style={styles.link}>Insights</Text>
              </View>
              <View style={styles.monthRow}>
                <View style={styles.monthCell}>
                  <View style={[styles.monthDot, { backgroundColor: brand.orange }]} />
                  <View>
                    <Text style={styles.monthLabel}>Spent</Text>
                    <Text style={styles.monthValue}>{hidden ? "••••" : money(spend.spent, "GHS")}</Text>
                  </View>
                </View>
                <View style={styles.monthCell}>
                  <View style={[styles.monthDot, { backgroundColor: brand.teal }]} />
                  <View>
                    <Text style={styles.monthLabel}>Received</Text>
                    <Text style={styles.monthValue}>{hidden ? "••••" : money(spend.received, "GHS")}</Text>
                  </View>
                </View>
              </View>
              {Number(spend.spent) + Number(spend.received) > 0 ? (
                <View style={styles.bar}>
                  <View style={{ flex: Number(spend.spent) || 0.001, backgroundColor: brand.orange }} />
                  <View style={{ flex: Number(spend.received) || 0.001, backgroundColor: brand.teal }} />
                </View>
              ) : null}
            </GlassPane>
          </Pressable>
        ) : null}

        <GlassPane>
          <View style={styles.cardHead}>
            <Text style={styles.sectionTitle}>Recent activity</Text>
            <Pressable onPress={() => setSearchOpen(true)} hitSlop={8}><Text style={styles.link}>See all</Text></Pressable>
          </View>
          {(dash?.recent || []).length === 0 ? (
            <Text style={styles.muted}>Nothing yet.</Text>
          ) : (
            dash.recent.slice(0, 5).map((t, i) => (
              <TxRow key={`${t.transaction_id}-${i}`} t={t} hidden={hidden} onPress={() => setReceiptTx(t.transaction_id)} />
            ))
          )}
        </GlassPane>

        {dash?.upcoming?.length ? (
          <GlassPane>
            <Text style={styles.sectionTitle}>Upcoming payments</Text>
            {dash.upcoming.map((u) => (
              <View key={u.scheduled_id} style={styles.upRow}>
                <View style={styles.accIcon}><Ionicons name="calendar-outline" size={19} color={brand.tealDeep} /></View>
                <Text style={styles.upText}>{dateLabel(u.run_on)}</Text>
                <Text style={styles.balance}>{hidden ? "••••" : money(u.amount, u.currency)}</Text>
              </View>
            ))}
          </GlassPane>
        ) : null}

        <Pressable style={styles.trust} onPress={() => careOpener.open?.()}>
          <Ionicons name="shield-checkmark" size={16} color={brand.tealDeep} />
          <Text style={styles.trustText}>Every payment is checked by our fraud models. Need help? Talk to us any time.</Text>
        </Pressable>
      </ScrollView>

      <ServicesHub
        visible={services !== null}
        initial={services || null}
        onClose={() => {
          setServices(null);
          load({ silent: true });
        }}
      />
      <TransactionSearchSheet
        visible={searchOpen}
        authHeader={authHeader}
        onClose={() => setSearchOpen(false)}
        onOpenReceipt={(id) => setReceiptTx(id)}
      />
      <ReceiptSheet
        visible={!!receiptTx}
        authHeader={authHeader}
        transactionId={receiptTx}
        onClose={() => setReceiptTx(null)}
      />
      <AccountSheet
        account={accountOpen}
        holder={displayName}
        authHeader={authHeader}
        hidden={hidden}
        onClose={() => setAccountOpen(null)}
      />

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
    </Screen>
  );
}

function lastMonths(n) {
  const out = [];
  const d = new Date();
  d.setDate(1);
  for (let i = 0; i < n; i += 1) {
    out.push({
      key: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`,
      label: d.toLocaleDateString([], { month: "long", year: "numeric" }),
    });
    d.setMonth(d.getMonth() - 1);
  }
  return out;
}

/** One account: details to share, and PDF statements for the last six months. */
function AccountSheet({ account, holder, authHeader, hidden, onClose }) {
  const insets = useSafeAreaInsets();
  const [busy, setBusy] = useState(null);
  const [err, setErr] = useState("");
  if (!account) return null;

  const shareDetails = () => {
    Share.share({
      message: [
        "My First National Bank account details",
        `Name: ${holder}`,
        `Account number: ${account.account_id}`,
        `Account: ${account.name || account.product_name}`,
        "Bank: First National Bank Ghana",
      ].join("\n"),
    }).catch(() => {});
  };

  // For embassies, landlords and lenders: stamped, with a code anyone can verify.
  const official = async () => {
    setBusy("official");
    setErr("");
    try {
      const uri = await downloadOfficialStatement(authHeader, account.account_id, 3);
      await Share.share({ url: uri, title: "Official statement" });
    } catch (e) {
      setErr(e?.message || "Could not create the statement");
    } finally {
      setBusy(null);
    }
  };

  const statement = async (month) => {
    setBusy(month);
    setErr("");
    try {
      const uri = await downloadStatement(authHeader, account.account_id, month);
      await Share.share({ url: uri, title: `Statement ${month}` });
    } catch (e) {
      setErr(e?.message || "Could not get that statement");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Modal visible={!!account} transparent animationType="slide" onRequestClose={onClose}>
      <View style={styles.editRoot}>
        <Pressable style={styles.editBackdrop} onPress={onClose} />
        <View style={[styles.editSheet, { paddingBottom: insets.bottom + 16 }]}>
          <GlassSheetBg />
          <View style={styles.editHandle} />
          <Text style={styles.editTitle}>{account.name || account.product_name}</Text>
          <Text style={styles.sheetBalance}>{hidden ? "GHS ••••••" : money(account.balance, account.currency)}</Text>
          <View style={styles.detailBox}>
            {[["Account number", account.account_id], ["Account type", account.product_name],
              ["Currency", account.currency], ["Account holder", holder]].map(([k, v]) => (
              <View key={k} style={styles.detailRow}>
                <Text style={styles.detailK}>{k}</Text>
                <Text style={styles.detailV} numberOfLines={1}>{v || "—"}</Text>
              </View>
            ))}
          </View>
          <Pressable style={styles.sheetBtn} onPress={shareDetails}>
            <Ionicons name="share-social-outline" size={18} color={brand.tealDeep} />
            <Text style={styles.sheetBtnText}>Share account details</Text>
          </Pressable>
          <Pressable style={styles.sheetBtn} onPress={official} disabled={busy === "official"}>
            <Ionicons name="ribbon-outline" size={18} color={brand.tealDeep} />
            <Text style={styles.sheetBtnText}>
              {busy === "official" ? "Preparing…" : "Official stamped statement · GHS 50"}
            </Text>
          </Pressable>
          <Text style={[styles.cardTitle, { marginTop: 16 }]}>Statements (PDF, free)</Text>
          {err ? <Text style={styles.editError}>{err}</Text> : null}
          <ScrollView style={{ maxHeight: 220 }}>
            {lastMonths(6).map((mth) => (
              <Pressable key={mth.key} style={styles.stmtRow} onPress={() => statement(mth.key)}>
                <Ionicons name="document-text-outline" size={20} color={brand.tealDeep} />
                <Text style={styles.stmtText}>{mth.label}</Text>
                {busy === mth.key ? (
                  <ActivityIndicator color={brand.tealDeep} />
                ) : (
                  <Ionicons name="download-outline" size={20} color={fx.inkSoft} />
                )}
              </Pressable>
            ))}
          </ScrollView>
        </View>
      </View>
    </Modal>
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
          <GlassSheetBg />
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
  body: { flex: 1 },
  bodyContent: { paddingHorizontal: 16, paddingTop: 4 },
  pressed: { opacity: 0.85, transform: [{ scale: 0.98 }] },
  loading: { paddingVertical: 40, alignItems: "center" },
  empty: { textAlign: "center", color: fx.inkSoft, paddingVertical: 30 },

  header: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 14 },
  hello: { fontSize: 13, color: fx.inkSoft },
  helloName: { fontSize: 21, fontWeight: "800", color: fx.ink, letterSpacing: -0.5 },
  bellDot: {
    position: "absolute", top: 9, right: 10, width: 9, height: 9, borderRadius: 5,
    backgroundColor: brand.orange, borderWidth: 1.5, borderColor: "#FFFFFF",
  },

  hero: {
    borderRadius: 28, overflow: "hidden", padding: 22, marginBottom: 14,
    shadowColor: "#00585A", shadowOpacity: 0.3, shadowRadius: 24, shadowOffset: { width: 0, height: 14 }, elevation: 10,
  },
  heroGlow: {
    position: "absolute", width: 260, height: 260, borderRadius: 130, top: -120, right: -80,
    backgroundColor: "rgba(255,255,255,0.14)",
  },
  heroGlow2: {
    position: "absolute", width: 180, height: 180, borderRadius: 90, bottom: -90, left: -40,
    backgroundColor: "rgba(250,157,30,0.22)",
  },
  heroEdge: { ...StyleSheet.absoluteFillObject, borderRadius: 28, borderWidth: 1, borderColor: "rgba(255,255,255,0.28)" },
  heroTop: { flexDirection: "row", alignItems: "center", justifyContent: "space-between" },
  heroLabel: { color: "rgba(255,255,255,0.85)", fontSize: 14, fontWeight: "600" },
  eye: {
    width: 32, height: 32, borderRadius: 16, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.2)", borderWidth: 1, borderColor: "rgba(255,255,255,0.3)",
  },
  heroAmount: { color: "#FFFFFF", fontSize: 38, fontWeight: "800", letterSpacing: -1.2, marginTop: 8 },
  heroSub: { color: "rgba(255,255,255,0.8)", fontSize: 13, marginTop: 4 },
  heroBtns: { flexDirection: "row", gap: 10, marginTop: 20 },
  heroBtn: {
    flex: 1, height: 48, borderRadius: 16, backgroundColor: "#FFFFFF", flexDirection: "row",
    alignItems: "center", justifyContent: "center", gap: 6,
  },
  heroBtnText: { color: brand.tealDeep, fontSize: 15, fontWeight: "800" },
  heroBtnGlass: {
    flex: 1, height: 48, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.18)", borderWidth: 1,
    borderColor: "rgba(255,255,255,0.45)", flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 6,
  },
  heroBtnGlassText: { color: "#FFFFFF", fontSize: 15, fontWeight: "800" },

  quickPane: { borderRadius: 24 },
  quickRow: { flexDirection: "row", justifyContent: "space-around", paddingVertical: 14 },
  quick: { alignItems: "center", width: "24%" },
  quickIcon: {
    width: 50, height: 50, borderRadius: 17, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(0,169,172,0.1)", borderWidth: 1, borderColor: "rgba(255,255,255,0.9)",
  },
  quickText: { marginTop: 7, fontSize: 12.5, fontWeight: "700", color: fx.ink },

  sectionHead: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginTop: 6, marginBottom: 10, paddingHorizontal: 4 },
  sectionTitle: { fontSize: 15, fontWeight: "800", color: fx.ink, letterSpacing: -0.2, marginBottom: 6 },
  cardHead: { flexDirection: "row", justifyContent: "space-between", alignItems: "baseline", marginBottom: 6 },
  link: { fontSize: 14, fontWeight: "700", color: brand.tealDeep },
  muted: { color: fx.inkSoft, fontSize: 14, paddingVertical: 8 },

  accRow: { flexDirection: "row", alignItems: "center", paddingHorizontal: 16, paddingVertical: 15 },
  accLine: { borderTopWidth: 1, borderTopColor: "rgba(0,125,119,0.08)" },
  accIcon: {
    width: 42, height: 42, borderRadius: 14, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(0,169,172,0.1)",
  },
  monthRow: { flexDirection: "row", marginTop: 6 },
  monthCell: { flex: 1, flexDirection: "row", gap: 10, alignItems: "flex-start" },
  monthDot: { width: 10, height: 10, borderRadius: 5, marginTop: 5 },
  monthLabel: { fontSize: 13, color: fx.inkSoft },
  monthValue: { fontSize: 18, fontWeight: "800", color: fx.ink, marginTop: 2, letterSpacing: -0.4 },
  bar: { flexDirection: "row", height: 8, borderRadius: 4, overflow: "hidden", marginTop: 14 },
  pendingRow: { flexDirection: "row", gap: 10, alignItems: "flex-start", marginTop: 6 },
  pendingText: { flex: 1, fontSize: 14, color: "#7A4314", lineHeight: 20 },
  upRow: { flexDirection: "row", alignItems: "center", paddingVertical: 8 },
  upText: { flex: 1, marginLeft: 12, fontSize: 15, fontWeight: "600", color: fx.ink },
  trust: { flexDirection: "row", gap: 8, paddingHorizontal: 8, paddingVertical: 6, alignItems: "flex-start" },
  trustText: { flex: 1, fontSize: 12.5, color: fx.inkSoft, lineHeight: 18 },

  sheetBalance: { fontSize: 28, fontWeight: "800", color: fx.ink, marginTop: 4, letterSpacing: -0.6 },
  detailBox: { marginTop: 14, borderRadius: 18, backgroundColor: "rgba(255,255,255,0.75)", paddingHorizontal: 14, borderWidth: 1, borderColor: "rgba(255,255,255,0.95)" },
  detailRow: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 11 },
  detailK: { fontSize: 14, color: fx.inkSoft },
  detailV: { fontSize: 14, fontWeight: "700", color: fx.ink, maxWidth: "60%" },
  sheetBtn: {
    marginTop: 12, flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center",
    height: 50, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.8)", borderWidth: 1, borderColor: "rgba(0,125,119,0.18)",
  },
  sheetBtnText: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
  stmtRow: {
    flexDirection: "row", alignItems: "center", gap: 12, paddingVertical: 13,
    borderBottomWidth: 1, borderBottomColor: "rgba(0,125,119,0.08)",
  },
  stmtText: { flex: 1, fontSize: 15, fontWeight: "600", color: fx.ink },

  cardTitle: { fontSize: 14, fontWeight: "800", color: fx.inkSoft, marginBottom: 10 },
  errorText: { color: "#A8521A", fontSize: 14 },
  retry: { marginTop: 10, alignSelf: "flex-start" },
  retryText: { color: brand.tealDeep, fontWeight: "700" },

  rowLeft: { flex: 1, paddingHorizontal: 12 },
  rowRight: { alignItems: "flex-end" },
  product: { fontSize: 15.5, fontWeight: "700", color: fx.ink },
  number: { fontSize: 12.5, color: fx.inkSoft, marginTop: 3 },
  balance: { fontSize: 15.5, fontWeight: "800", color: fx.ink },
  balanceNegative: { color: "#B3392E" },
  balanceLabel: { fontSize: 11.5, color: fx.inkSoft, marginTop: 3 },

  editPill: {
    alignSelf: "center", marginTop: 6, paddingHorizontal: 18, paddingVertical: 10,
    borderRadius: 14, backgroundColor: "rgba(255,255,255,0.9)", borderWidth: 1,
    borderColor: "rgba(11,31,30,0.08)",
  },
  editPillText: { fontSize: 14, fontWeight: "700", color: brand.tealDeep },

  features: {
    backgroundColor: "rgba(255,255,255,0.6)", borderRadius: 24, paddingHorizontal: 18,
    paddingVertical: 8, borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
  },

  editRoot: { flex: 1, justifyContent: "flex-end" },
  editBackdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.34)" },
  editSheet: {
    borderTopLeftRadius: 28, borderTopRightRadius: 28,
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
