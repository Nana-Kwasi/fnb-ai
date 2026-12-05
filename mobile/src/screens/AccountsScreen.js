import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Dimensions,
  Image,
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
import { Ionicons, MaterialCommunityIcons } from "@expo/vector-icons";
import { ReceiptSheet, TransactionSearchSheet, TxRow, dateLabel } from "../components/Banking";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import {
  downloadStatement,
  getAccounts,
  getDashboard,
  getFxRates,
  getNotifications,
  getSpending,
  saveAccountPrefs,
} from "../api";
import { brand, palette } from "../theme";
import { usePullRefresh } from "../components/PullRefresh";
import NotificationsSheet from "../components/NotificationsSheet";
import { GlassIconButton, GlassPane, GlassSheetBg, Screen } from "../components/Glass";
import { fx } from "../components/Fintech";
import FnbLogo from "../components/FnbLogo";
import ActionTile from "../components/ActionTile";
import { TAB_CLEARANCE } from "../components/FnbTabBar";
import { LinearGradient } from "expo-linear-gradient";
import careOpener from "../careOpener";
import ServicesHub from "./Services";

const HIDE_KEY = "fnb_hide_balances";
const HERO_H = 236;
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
  const [rates, setRates] = useState({});
  const [showAll, setShowAll] = useState(false);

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
        const [acc, notes, d, sp, fxr] = await Promise.all([
          getAccounts(authHeader, { includeHidden: editing }),
          getNotifications(authHeader, { limit: 1 }).catch(() => ({ unread: 0 })),
          getDashboard(authHeader).catch(() => null),
          getSpending(authHeader).catch(() => null),
          getFxRates(authHeader).catch(() => null),
        ]);
        if (fxr?.rates) setRates(Object.fromEntries(fxr.rates.map((r) => [r.currency, r.bank_buys])));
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

  // Everything in cedis: foreign balances at the rate the bank would buy them today.
  const allAccounts = useMemo(() => groups.flatMap((g) => (g.accounts || []).map((a) => ({ ...a, _group: g.key }))), [groups]);
  const total = useMemo(
    () => allAccounts.reduce((sum, a) => sum + Number(a.balance || 0) * (a.currency === "GHS" ? 1 : rates[a.currency] || 0), 0),
    [allAccounts, rates],
  );
  const currency = "GHS";

  const displayName = holder || user?.username || "";

  const refresh = usePullRefresh(() => load({ silent: true }));
  const go = (start) => navigation?.navigate?.("Pay", { start, from: "Home" });
  const firstName = String(displayName).split(" ")[0];
  const cedis = (n) => `GH\u20B5 ${Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const amountOf = (a) => (a.currency === "GHS" ? cedis(a.balance) : money(a.balance, a.currency));
  const primaryId = allAccounts.find((a) => a.currency === "GHS")?.account_id;
  const kindOf = (a) => {
    const k = `${a._group || ""} ${a.account_type || ""}`.toLowerCase();
    if (a.currency !== "GHS") return { title: String(a.account_type).toLowerCase() === "fea" ? "Foreign Exchange Account" : "Foreign Currency Account", icon: ["ion", "globe-outline"], sub: `${a.currency} account` };
    if (k.includes("sav")) return { title: "Savings Account", icon: ["mci", "piggy-bank-outline"] };
    if (k.includes("invest") || k.includes("fixed")) return { title: "Investment Account", icon: ["ion", "trending-up-outline"] };
    return { title: "Current Account", icon: ["ion", "wallet-outline"] };
  };
  const shown = showAll ? allAccounts : allAccounts.slice(0, 3);
  const { width: winW } = Dimensions.get("window");
  // Four and a bit tiles on screen, so it reads as a row you can scroll.
  const tileW = (winW - 32 - 4 * 10) / 4.4;

  const SectionHead = ({ title, action, onPress }) => (
    <View style={styles.secHead}>
      <View style={styles.secBar} />
      <Text style={styles.secTitle}>{title}</Text>
      {action ? (
        <Pressable onPress={onPress} hitSlop={8} style={styles.secLink}>
          <Text style={styles.secLinkText}>{action}</Text>
          <Ionicons name="arrow-forward" size={17} color={brand.tealDeep} />
        </Pressable>
      ) : null}
    </View>
  );

  return (
    <Screen art="soft">
      <View style={[styles.header, { paddingTop: insets.top + 6 }]}>
        <FnbLogo size={44} />
        <View style={styles.brandBlock}>
          <Text style={styles.brandFnb}>FNB</Text>
          <Text style={styles.brandSub}>First National Bank</Text>
        </View>
        <View style={styles.headDivider} />
        <View style={{ flex: 1 }}>
          <Text style={styles.hello}>{greeting()},</Text>
          <Text style={styles.helloName} numberOfLines={1}>{firstName || "Welcome"} {"\u{1F44B}"}</Text>
        </View>
        <GlassIconButton icon="search-outline" size={46} onPress={() => setSearchOpen(true)} label="Search transactions" />
        <View style={{ width: 10 }} />
        <GlassIconButton icon="notifications-outline" size={46} onPress={() => setNotesOpen(true)}
          label={unread ? `${unread} unread notifications` : "Notifications"}>
          {unread > 0 ? <View style={styles.bellDot} /> : null}
        </GlassIconButton>
      </View>

      <ScrollView
        style={styles.body}
        contentContainerStyle={[styles.bodyContent, { paddingBottom: TAB_CLEARANCE }]}
        showsVerticalScrollIndicator={false}
        {...refresh.props}
      >
        {refresh.indicator}
        {/* Balance */}
        <View style={styles.hero}>
          <Image source={require("../../assets/balance-card.png")} resizeMode="cover"
            style={[styles.heroImage, { width: HERO_H * 2.54 }]} />
          <View pointerEvents="none" style={styles.heroEdge} />
          <View style={styles.heroTop}>
            <Text style={styles.heroLabel}>Total Balance</Text>
            <Pressable onPress={toggleHidden} hitSlop={12} accessibilityLabel={hidden ? "Show balances" : "Hide balances"}>
              <Ionicons name={hidden ? "eye-off-outline" : "eye-outline"} size={20} color="#FFFFFF" />
            </Pressable>
          </View>
          <Text style={styles.heroAmount} adjustsFontSizeToFit numberOfLines={1}>
            {loading ? "\u2014" : hidden ? "GH\u20B5 \u2022\u2022\u2022\u2022\u2022\u2022" : cedis(total)}
          </Text>
          <Pressable style={styles.heroAcross} onPress={() => setShowAll(true)}>
            <Text style={styles.heroSub}>Across {allAccounts.length} account{allAccounts.length === 1 ? "" : "s"}</Text>
            <Ionicons name="chevron-down" size={16} color={brand.orange} />
          </Pressable>
          <View style={styles.heroRule} />
          <View style={styles.heroBtns}>
            <Pressable style={({ pressed }) => [styles.heroBtn, pressed && styles.pressed]} onPress={() => go("transfer")}>
              <Ionicons name="paper-plane-outline" size={19} color={brand.tealDeep} />
              <Text style={styles.heroBtnText}>Send Money</Text>
            </Pressable>
            <Pressable style={({ pressed }) => [styles.heroBtnGlass, pressed && styles.pressed]} onPress={() => go("receive")}>
              <Ionicons name="arrow-down" size={19} color="#FFFFFF" />
              <Text style={styles.heroBtnGlassText}>Receive</Text>
            </Pressable>
          </View>
        </View>

        {dash?.pending?.length ? (
          <GlassPane tint="rgba(255,244,232,0.85)">
            <Text style={[styles.cardTitle, { color: "#9A5A12" }]}>Waiting on you</Text>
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

        <SectionHead title="Quick Actions" action="See all" onPress={() => setServices("")} />
        <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.quickStrip}
          contentContainerStyle={styles.quickRow} decelerationRate="fast" snapToInterval={tileW + 10}>
          {[
            ["scan-outline", "Scan", () => go("scan")],
            ["document-text-outline", "Statement", () => setServices("statement")],
            ["phone-portrait-outline", "Airtime/Data", () => setServices("airtime")],
            ["wallet-outline", "MoMo", () => setServices("momo")],
            ["repeat-outline", "Standing", () => setServices("standing")],
            ["cash-outline", "Cardless", () => setServices("vouchers")],
            ["globe-outline", "Forex", () => setServices("forex")],
            ["trending-up-outline", "Invest", () => setServices("invest")],
            ["briefcase-outline", "Loans", () => setServices("loans")],
            ["pie-chart-outline", "Insights", () => setServices("insights")],
            ["reader-outline", "Cheques", () => setServices("cheques")],
            ["location-outline", "Branches", () => setServices("finder")],
          ].map(([icon, label, onPress], i) => (
            <ActionTile key={label} icon={icon} label={label} onPress={onPress} width={tileW} tone={i % 2 ? "amber" : "teal"} />
          ))}
        </ScrollView>

        <SectionHead title="My Accounts" action={allAccounts.length > 3 ? (showAll ? "Show less" : "View all") : null}
          onPress={() => setShowAll(!showAll)} />
        {loading ? (
          <View style={styles.loading}><ActivityIndicator color={brand.tealDeep} /></View>
        ) : error ? (
          <GlassPane tint="rgba(255,243,236,0.9)">
            <Text style={styles.errorText}>{error}</Text>
            <Pressable onPress={() => load()} style={styles.retry}><Text style={styles.retryText}>Try again</Text></Pressable>
          </GlassPane>
        ) : allAccounts.length === 0 ? (
          <Text style={styles.empty}>No accounts on this profile yet.</Text>
        ) : (
          <GlassPane padded={false} tint="rgba(255,255,255,0.72)">
            {shown.map((a, i) => {
              const k = kindOf(a);
              const Icon = k.icon[0] === "mci" ? MaterialCommunityIcons : Ionicons;
              return (
                <Pressable key={a.account_id} onPress={() => setAccountOpen(a)}
                  style={({ pressed }) => [styles.accRow, i > 0 && styles.accLine, pressed && { backgroundColor: "rgba(0,169,172,0.05)" }]}>
                  <View style={styles.accIcon}><Icon name={k.icon[1]} size={24} color={brand.tealDeep} /></View>
                  <View style={styles.rowLeft}>
                    <Text style={styles.product} numberOfLines={1}>{k.title}</Text>
                    <Text style={styles.number} numberOfLines={1}>
                      {k.sub || `\u2022\u2022${String(a.account_id).slice(-4)}`}
                      {a.account_id === primaryId ? <Text style={styles.primary}>{"  \u00B7  "}Primary</Text> : null}
                    </Text>
                  </View>
                  <View style={styles.rowRight}>
                    <Text style={[styles.balance, Number(a.balance) < 0 && styles.balanceNegative]}>{hidden ? "\u2022\u2022\u2022\u2022" : amountOf(a)}</Text>
                    <Text style={styles.balanceLabel}>Available</Text>
                  </View>
                  <Ionicons name="chevron-forward" size={20} color={fx.inkSoft} style={{ marginLeft: 6 }} />
                </Pressable>
              );
            })}
          </GlassPane>
        )}

        {/* Promotion */}
        <Pressable onPress={() => setServices("")}
          style={({ pressed }) => [styles.promo, { width: winW - 32, height: (winW - 32) * (435 / 1300) }, pressed && { opacity: 0.95 }]}>
          <Image source={require("../../assets/promo-bank-smarter.png")} resizeMode="cover"
            style={{ width: winW - 32, height: (winW - 32) * (435 / 1300) }} />
          <View style={styles.promoBtn}>
            <Text style={styles.promoBtnText}>Discover More</Text>
            <Ionicons name="arrow-forward" size={15} color={brand.tealDeep} />
          </View>
        </Pressable>

        {/* Recent activity is hidden on Home for now; History in Transfer has the full list. */}
        {false && <GlassPane>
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
        </GlassPane>}

        {dash?.upcoming?.length ? (
          <GlassPane>
            <Text style={styles.sectionTitle}>Upcoming payments</Text>
            {dash.upcoming.map((u) => (
              <View key={u.scheduled_id} style={styles.upRow}>
                <View style={styles.upIcon}><Ionicons name="calendar-outline" size={19} color={brand.tealDeep} /></View>
                <Text style={styles.upText}>{dateLabel(u.run_on)}</Text>
                <Text style={styles.balance}>{hidden ? "\u2022\u2022\u2022\u2022" : money(u.amount, u.currency)}</Text>
              </View>
            ))}
          </GlassPane>
        ) : null}
        {!loading && !error && allAccounts.length > 0 ? (
          <Pressable style={styles.editLink} onPress={() => setEditing(true)}>
            <Ionicons name="options-outline" size={16} color={brand.tealDeep} />
            <Text style={styles.secLinkText}>Edit accounts</Text>
          </Pressable>
        ) : null}
      </ScrollView>

      <ServicesHub
        visible={services !== null}
        initial={services || null}
        onOpen={(key) => setServices(key)}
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

  header: { flexDirection: "row", alignItems: "center", paddingHorizontal: 16, paddingBottom: 14 },
  brandBlock: { marginLeft: 8 },
  brandFnb: { fontSize: 22, fontWeight: "800", color: "#10272A", letterSpacing: -0.3, lineHeight: 24 },
  brandSub: { fontSize: 8.5, fontWeight: "600", color: "#10272A" },
  headDivider: { width: 1, height: 38, backgroundColor: "rgba(16,39,42,0.18)", marginHorizontal: 12 },
  hello: { fontSize: 13, color: fx.inkSoft },
  helloName: { fontSize: 21, fontWeight: "700", color: fx.ink },
  bellDot: {
    position: "absolute", top: 10, right: 11, width: 10, height: 10, borderRadius: 5,
    backgroundColor: brand.orange, borderWidth: 1.5, borderColor: "#FFFFFF",
  },

  hero: {
    height: HERO_H, borderRadius: 28, overflow: "hidden", paddingHorizontal: 22, paddingTop: 22, marginBottom: 18,
    backgroundColor: "#008A8C",
    shadowColor: "#00585A", shadowOpacity: 0.3, shadowRadius: 22, shadowOffset: { width: 0, height: 12 }, elevation: 10,
  },
  heroImage: { position: "absolute", top: 0, right: 0, bottom: 0, height: "100%" },
  heroEdge: { ...StyleSheet.absoluteFillObject, borderRadius: 28, borderWidth: 1, borderColor: "rgba(255,255,255,0.3)" },
  heroTop: { flexDirection: "row", alignItems: "center", gap: 10 },
  heroLabel: { color: "#FFFFFF", fontSize: 16, fontWeight: "600" },
  heroAmount: { color: "#FFFFFF", fontSize: 38, fontWeight: "800", letterSpacing: -0.8, marginTop: 6 },
  heroAcross: { flexDirection: "row", alignItems: "center", gap: 6, marginTop: 2, alignSelf: "flex-start" },
  heroSub: { color: "rgba(255,255,255,0.92)", fontSize: 14.5, fontWeight: "500" },
  heroRule: { height: 1, backgroundColor: "rgba(255,255,255,0.25)", marginTop: 14, marginRight: 40 },
  heroBtns: { flexDirection: "row", gap: 12, marginTop: 14 },
  heroBtn: {
    flex: 1, height: 50, borderRadius: 25, backgroundColor: "#FFFFFF", flexDirection: "row",
    alignItems: "center", justifyContent: "center", gap: 8,
  },
  heroBtnText: { color: brand.tealDeep, fontSize: 16, fontWeight: "700" },
  heroBtnGlass: {
    flex: 1, height: 50, borderRadius: 25, backgroundColor: "rgba(255,255,255,0.16)", borderWidth: 1,
    borderColor: "rgba(255,255,255,0.5)", flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
  },
  heroBtnGlassText: { color: "#FFFFFF", fontSize: 16, fontWeight: "700" },

  secHead: { flexDirection: "row", alignItems: "center", marginTop: 6, marginBottom: 12 },
  secBar: { width: 4, height: 20, borderRadius: 2, backgroundColor: brand.teal, marginRight: 10 },
  secTitle: { flex: 1, fontSize: 19, fontWeight: "700", color: "#10272A" },
  secLink: { flexDirection: "row", alignItems: "center", gap: 6 },
  secLinkText: { fontSize: 14.5, fontWeight: "600", color: brand.tealDeep },

  quickStrip: { marginHorizontal: -16, marginBottom: 20 },
  quickRow: { paddingHorizontal: 16, paddingVertical: 4, gap: 10 },
  qShadow: {
    borderRadius: 24, backgroundColor: "#FFFFFF",
    shadowColor: "#00585A", shadowOpacity: 0.14, shadowRadius: 12, shadowOffset: { width: 0, height: 6 }, elevation: 4,
  },
  qTile: {
    height: 100, borderRadius: 24, alignItems: "center", justifyContent: "center", overflow: "hidden",
    borderWidth: 1.2, borderColor: "rgba(255,255,255,1)",
  },
  qGloss: {
    position: "absolute", top: 0, left: 0, right: 0, height: "45%", borderTopLeftRadius: 24, borderTopRightRadius: 24,
    backgroundColor: "rgba(255,255,255,0.65)",
  },
  qSheen: {
    position: "absolute", right: -18, bottom: -16, width: 92, height: 34, borderRadius: 30,
    transform: [{ rotate: "-14deg" }],
  },
  qText: { marginTop: 9, fontSize: 13, fontWeight: "600", color: "#10272A", paddingHorizontal: 4 },
  qUnderline: { position: "absolute", bottom: 0, width: "62%", height: 4, borderTopLeftRadius: 3, borderTopRightRadius: 3, backgroundColor: brand.teal },

  promo: {
    borderRadius: 24, overflow: "hidden", marginBottom: 20, marginTop: 2, backgroundColor: "#FFFFFF",
    shadowColor: "#00585A", shadowOpacity: 0.1, shadowRadius: 14, shadowOffset: { width: 0, height: 6 },
  },
  promoBtn: {
    position: "absolute", left: "44%", top: "66%", flexDirection: "row", alignItems: "center", gap: 6,
    paddingHorizontal: 12, paddingVertical: 5, borderRadius: 16, borderWidth: 1.4, borderColor: brand.tealDeep,
    backgroundColor: "rgba(255,255,255,0.6)",
  },
  promoBtnText: { fontSize: 11.5, fontWeight: "700", color: "#10272A" },
  primary: { color: brand.tealDeep, fontWeight: "600" },
  editLink: { flexDirection: "row", alignItems: "center", gap: 6, alignSelf: "center", paddingVertical: 10 },

  sectionHead: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginTop: 6, marginBottom: 10, paddingHorizontal: 4 },
  sectionTitle: { fontSize: 15, fontWeight: "700", color: fx.ink, marginBottom: 6 },
  cardHead: { flexDirection: "row", justifyContent: "space-between", alignItems: "baseline", marginBottom: 6 },
  link: { fontSize: 14, fontWeight: "700", color: brand.tealDeep },
  muted: { color: fx.inkSoft, fontSize: 14, paddingVertical: 8 },

  accRow: { flexDirection: "row", alignItems: "center", paddingHorizontal: 16, paddingVertical: 15 },
  accLine: { borderTopWidth: 1, borderTopColor: "rgba(0,125,119,0.08)" },
  accIcon: {
    width: 50, height: 50, borderRadius: 25, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(0,169,172,0.12)",
  },
  monthRow: { flexDirection: "row", marginTop: 6 },
  monthCell: { flex: 1, flexDirection: "row", gap: 10, alignItems: "flex-start" },
  monthDot: { width: 10, height: 10, borderRadius: 5, marginTop: 5 },
  monthLabel: { fontSize: 13, color: fx.inkSoft },
  monthValue: { fontSize: 18, fontWeight: "700", color: fx.ink, marginTop: 2 },
  bar: { flexDirection: "row", height: 8, borderRadius: 4, overflow: "hidden", marginTop: 14 },
  pendingRow: { flexDirection: "row", gap: 10, alignItems: "flex-start", marginTop: 6 },
  pendingText: { flex: 1, fontSize: 14, color: "#7A4314", lineHeight: 20 },
  upIcon: {
    width: 42, height: 42, borderRadius: 14, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(0,169,172,0.1)",
  },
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

  cardTitle: { fontSize: 14, fontWeight: "700", color: fx.inkSoft, marginBottom: 10 },
  errorText: { color: "#A8521A", fontSize: 14 },
  retry: { marginTop: 10, alignSelf: "flex-start" },
  retryText: { color: brand.tealDeep, fontWeight: "700" },

  rowLeft: { flex: 1, paddingHorizontal: 12 },
  rowRight: { alignItems: "flex-end" },
  product: { fontSize: 15.5, fontWeight: "700", color: fx.ink },
  number: { fontSize: 12.5, color: fx.inkSoft, marginTop: 3 },
  balance: { fontSize: 15.5, fontWeight: "700", color: fx.ink },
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
  editTitle: { fontSize: 18, fontWeight: "700", color: "#0F2B2A" },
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
