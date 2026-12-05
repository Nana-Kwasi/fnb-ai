/**
 * Phase 4 services: standing orders, MoMo wallets & top-up, cheques, cash vouchers, document
 * verification, and QR payments (scan to pay, and your own code to get paid).
 *
 * QR safety, in the app: the scanner only understands First National Bank's signed codes. It
 * never opens a link — a QR that holds a web address is shown as a phishing warning — and the
 * name it shows is the bank's record of the payee, not text from the code.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import {
  cancelVoucher,
  confirmWallet,
  createStandingOrder,
  createVoucher,
  getAccounts,
  getCheques,
  getRecipients,
  getScheduledPayments,
  getVoucher,
  getVouchers,
  downloadRangeStatement,
  downloadVerifiedDocument,
  getWallets,
  linkWallet,
  momoTopUp,
  orderChequebook,
  stopCheque,
  unlinkWallet,
  verifyDocument,
} from "../api";
import { GlassIconButton, Screen } from "../components/Glass";
import { GlowButton, IconTile, fx } from "../components/Fintech";
import { ListPickerSheet, SelectRow, money } from "../components/Pickers";
import { brand } from "../theme";
import GlassModal from "../components/GlassModal";
import CalendarPicker, { iso, pretty } from "../components/CalendarPicker";
import { Share } from "react-native";
import { checkPhone, digits, formatAmount, formatPhone, localPhone } from "../validate";

// ── Shared bits (same look as Services.js) ──────────────────────────────────────────────────

export function Sheet({ visible, title, onClose, children, footer, art }) {
  const insets = useSafeAreaInsets();
  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <Screen art={art}>
        <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
          <View style={[s.head, { paddingTop: insets.top + 6 }]}>
            <GlassIconButton icon="arrow-back" onPress={onClose} label="Back" />
            <Text style={s.headTitle}>{title}</Text>
            <View style={{ width: 42 }} />
          </View>
          <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 30 }} keyboardShouldPersistTaps="handled"
            keyboardDismissMode="on-drag">
            {children}
          </ScrollView>
          {footer ? <View style={{ padding: 16, paddingBottom: insets.bottom + 12 }}>{footer}</View> : null}
        </KeyboardAvoidingView>
      </Screen>
    </Modal>
  );
}
const Card = ({ children, style }) => <View style={[s.card, style]}>{children}</View>;
const Err = ({ text }) => (text ? <Text style={s.err}>{text}</Text> : null);
const Ok = ({ text }) => (text ? <Text style={s.ok}>{text}</Text> : null);
function Chip({ label, on, onPress }) {
  return (
    <Pressable onPress={onPress} style={[s.chip, on && s.chipOn]}>
      <Text style={[s.chipText, on && s.chipTextOn]}>{label}</Text>
    </Pressable>
  );
}
function useAccounts(authHeader, visible) {
  const [accounts, setAccounts] = useState([]);
  const reload = useCallback(() => {
    if (authHeader) getAccounts(authHeader).then((d) => setAccounts(d.accounts || [])).catch(() => {});
  }, [authHeader]);
  useEffect(() => {
    if (visible) reload();
  }, [visible, reload]);
  return [accounts, reload];
}
function AccountPick({ label, accounts, value, onChange, filter }) {
  const [open, setOpen] = useState(false);
  const list = filter ? accounts.filter(filter) : accounts;
  const cur = accounts.find((a) => a.account_id === value);
  useEffect(() => {
    if (!value && list[0]) onChange(list[0].account_id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list.length]);
  return (
    <>
      <SelectRow label={label} value={cur ? `${cur.name || cur.product_name} · ${money(cur.balance, cur.currency)}` : null}
        placeholder="Select account" onPress={() => setOpen(true)} />
      <ListPickerSheet visible={open} title={label} selectedKey={value} onPick={(o) => onChange(o.key)} onClose={() => setOpen(false)}
        options={list.map((a) => ({ key: a.account_id, label: a.name || a.product_name, sub: a.account_id, right: money(a.balance, a.currency) }))} />
    </>
  );
}
const cedi = (a) => a.currency === "GHS";
const tomorrow = () => {
  const d = new Date(Date.now() + 86400000);
  return d.toISOString().slice(0, 10);
};

// ── Standing orders ─────────────────────────────────────────────────────────────────────────

export function StandingOrdersSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts] = useAccounts(authHeader, visible);
  const [recipients, setRecipients] = useState([]);
  const [list, setList] = useState([]);
  const [from, setFrom] = useState(null);
  const [to, setTo] = useState(null);
  const [pickTo, setPickTo] = useState(false);
  const [amount, setAmount] = useState("");
  const [freq, setFreq] = useState("MONTHLY");
  const [start, setStart] = useState(tomorrow());
  const [count, setCount] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const load = useCallback(() => {
    getRecipients(authHeader).then((d) => setRecipients(d.recipients || [])).catch(() => {});
    getScheduledPayments(authHeader).then((d) => setList((d.scheduled || d.payments || []).filter((p) => p.frequency))).catch(() => {});
  }, [authHeader]);
  useEffect(() => {
    if (visible) load();
  }, [visible, load]);
  const target = recipients.find((r) => r.recipient_id === to);
  const save = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await createStandingOrder(authHeader, {
        from_account_id: from, recipient_id: to, amount: Number(amount), frequency: freq,
        start_on: start, occurrences: count ? Number(count) : null,
      });
      setOk(`Standing order set: first payment ${r.first_run}.`);
      setAmount(""); load();
    } catch (e) {
      setErr(e?.message || "Could not set it up");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Sheet visible={visible} title="Standing orders" onClose={onClose}
      footer={<GlowButton label="Set up standing order" disabled={!from || !to || !(Number(amount) > 0)} busy={busy} onPress={save} />}>
      <Card>
        <AccountPick label="From" accounts={accounts} value={from} onChange={setFrom} />
        <View style={{ height: 10 }} />
        <SelectRow label="To" value={target ? target.nickname || target.name : null} placeholder="Choose a recipient" onPress={() => setPickTo(true)} />
        <Text style={[s.label, { marginTop: 12 }]}>Amount each time</Text>
        <TextInput style={s.input} value={amount} keyboardType="decimal-pad" onChangeText={(t) => setAmount(formatAmount(t))} placeholder="GHS" placeholderTextColor="#9BB3B1" />
        <Text style={[s.label, { marginTop: 12 }]}>How often</Text>
        <View style={s.chips}>{["WEEKLY", "FORTNIGHTLY", "MONTHLY"].map((f) => <Chip key={f} label={f[0] + f.slice(1).toLowerCase()} on={freq === f} onPress={() => setFreq(f)} />)}</View>
        <Text style={[s.label, { marginTop: 12 }]}>First payment (YYYY-MM-DD)</Text>
        <TextInput style={s.input} value={start} onChangeText={setStart} autoCapitalize="none" />
        <Text style={[s.label, { marginTop: 12 }]}>Number of payments (empty = until you cancel)</Text>
        <TextInput style={s.input} value={count} keyboardType="number-pad" onChangeText={(t) => setCount(t.replace(/\D/g, ""))} placeholder="e.g. 12" placeholderTextColor="#9BB3B1" />
      </Card>
      {list.length ? (
        <Card>
          <Text style={s.cardTitle}>Your standing orders</Text>
          {list.map((p) => (
            <View key={p.scheduled_id} style={s.kv}>
              <Text style={s.k}>{p.to_name || "Recipient"} · {String(p.frequency).toLowerCase()}</Text>
              <Text style={s.v}>{money(p.amount, p.currency)} · next {String(p.run_on || "").slice(0, 10)}</Text>
            </View>
          ))}
          <Text style={s.note}>Cancel one from Pay → Scheduled.</Text>
        </Card>
      ) : null}
      <Ok text={ok} /><Err text={err} />
      <ListPickerSheet visible={pickTo} title="Pay to" selectedKey={to} onPick={(o) => setTo(o.key)} onClose={() => setPickTo(false)}
        options={recipients.map((r) => ({ key: r.recipient_id, label: r.nickname || r.name, sub: `${r.bank_name} · ${r.account_number}` }))} />
    </Sheet>
  );
}

// ── MoMo wallets ────────────────────────────────────────────────────────────────────────────

export function MomoSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reloadAccounts] = useAccounts(authHeader, visible);
  const [wallets, setWallets] = useState([]);
  const [phone, setPhone] = useState("");
  const [linking, setLinking] = useState(null);
  const [code, setCode] = useState("");
  const [wallet, setWallet] = useState(null);
  const [to, setTo] = useState(null);
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const load = useCallback(() => getWallets(authHeader).then((d) => setWallets(d.wallets || [])).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (visible) { load(); setOk(""); setErr(""); }
  }, [visible, load]);
  const start = async () => {
    setErr(""); setOk("");
    try {
      const r = await linkWallet(authHeader, { phone: localPhone(phone) });
      setLinking(r);
      setOk(`We sent a 6-digit code by SMS to ${phone}. Enter it below.`);
    } catch (e) {
      setErr(e?.message || "Could not start linking");
    }
  };
  const confirm = async () => {
    setErr("");
    try {
      const w = await confirmWallet(authHeader, { verification_id: linking.verification_id, code });
      setOk(`${w.network} ${w.phone} linked.`);
      setLinking(null); setCode(""); setPhone(""); load();
    } catch (e) {
      setErr(e?.message || "That code didn't work");
    }
  };
  const topUp = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await momoTopUp(authHeader, { wallet_id: wallet, to_account_id: to, amount: Number(amount) });
      setOk(`GHS ${Number(amount).toLocaleString()} added. ${r.note}`);
      setAmount(""); reloadAccounts();
    } catch (e) {
      setErr(e?.message || "Top-up failed");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Sheet visible={visible} title="Mobile money" onClose={onClose}>
      <Card>
        <Text style={s.cardTitle}>Your linked wallets</Text>
        {wallets.length === 0 ? <Text style={s.muted}>None yet — link one below.</Text> : wallets.map((w) => (
          <Pressable key={w.wallet_id} onPress={() => setWallet(w.wallet_id)} style={[s.opt, wallet === w.wallet_id && s.optOn]}>
            <IconTile icon="phone-portrait-outline" size={36} />
            <Text style={[s.optTitle, { marginLeft: 10 }]}>{w.network} · {w.phone}</Text>
            <Pressable onPress={() => unlinkWallet(authHeader, w.wallet_id).then(load)} hitSlop={8}>
              <Text style={s.unlink}>Unlink</Text>
            </Pressable>
          </Pressable>
        ))}
      </Card>
      {wallet ? (
        <Card>
          <Text style={s.cardTitle}>Add money from your wallet</Text>
          <AccountPick label="Into" accounts={accounts} value={to} onChange={setTo} filter={cedi} />
          <TextInput style={[s.input, { marginTop: 12 }]} value={amount} keyboardType="decimal-pad" onChangeText={(t) => setAmount(formatAmount(t))} placeholder="Amount (GHS)" placeholderTextColor="#9BB3B1" />
          <GlowButton label="Add money" style={{ marginTop: 12 }} disabled={!(Number(amount) > 0) || !to} busy={busy} onPress={topUp} />
          <Text style={s.note}>You approve it with your MoMo PIN on your phone. Only wallets you've verified can be linked.</Text>
        </Card>
      ) : null}
      <Card>
        <Text style={s.cardTitle}>Link a wallet</Text>
        {linking ? (
          <>
            <TextInput style={s.input} value={code} keyboardType="number-pad" onChangeText={(t) => setCode(t.replace(/\D/g, "").slice(0, 6))} placeholder="6-digit code" placeholderTextColor="#9BB3B1" />
            <GlowButton label="Confirm" style={{ marginTop: 12 }} disabled={code.length !== 6} onPress={confirm} />
          </>
        ) : (
          <>
            <TextInput style={s.input} value={phone} keyboardType="phone-pad" onChangeText={(t) => setPhone(formatPhone(t))} placeholder="MTN, Telecel or AT number" placeholderTextColor="#9BB3B1" />
            <GlowButton label="Send code to this number" style={{ marginTop: 12 }} disabled={!!checkPhone(phone)} onPress={start} />
            {phone && checkPhone(phone) ? <Text style={s.err}>{checkPhone(phone)}</Text> : null}
          </>
        )}
      </Card>
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Cheques ─────────────────────────────────────────────────────────────────────────────────

export function ChequesSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reload] = useAccounts(authHeader, visible);
  const [account, setAccount] = useState(null);
  const [leaves, setLeaves] = useState(25);
  const [branch, setBranch] = useState("");
  const [number, setNumber] = useState("");
  const [reason, setReason] = useState("");
  const [list, setList] = useState([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const load = useCallback(() => getCheques(authHeader).then((d) => setList(d.requests || [])).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (visible) load();
  }, [visible, load]);
  const order = async () => {
    setErr(""); setOk("");
    try {
      const r = await orderChequebook(authHeader, { account_id: account, leaves, collection_branch: branch || null });
      setOk(`Chequebook ordered — collect at ${r.collect_at} in 5 working days.`); load();
    } catch (e) { setErr(e?.message || "Could not order"); }
  };
  const stop = async () => {
    setErr(""); setOk("");
    try {
      await stopCheque(authHeader, { account_id: account, cheque_number: number, reason });
      setOk(`Cheque ${number} stopped. GHS 30 fee charged.`); setNumber(""); setReason(""); load(); reload();
    } catch (e) { setErr(e?.message || "Could not stop it"); }
  };
  return (
    <Sheet visible={visible} title="Cheques" onClose={onClose}>
      <Card><AccountPick label="Account" accounts={accounts} value={account} onChange={setAccount} filter={cedi} /></Card>
      <Card>
        <Text style={s.cardTitle}>Order a chequebook</Text>
        <View style={s.chips}>{[25, 50].map((n) => <Chip key={n} label={`${n} leaves`} on={leaves === n} onPress={() => setLeaves(n)} />)}</View>
        <TextInput style={[s.input, { marginTop: 10 }]} value={branch} onChangeText={setBranch} placeholder="Collect at (branch)" placeholderTextColor="#9BB3B1" />
        <GlowButton label="Order chequebook" style={{ marginTop: 12 }} disabled={!account} onPress={order} />
      </Card>
      <Card>
        <Text style={s.cardTitle}>Stop a cheque · GHS 30</Text>
        <TextInput style={s.input} value={number} keyboardType="number-pad" maxLength={10} onChangeText={(t) => setNumber(digits(t, 10))} placeholder="Cheque number" placeholderTextColor="#9BB3B1" />
        <TextInput style={[s.input, { marginTop: 10 }]} value={reason} onChangeText={setReason} placeholder="Reason (lost, stolen, wrong amount…)" placeholderTextColor="#9BB3B1" />
        <GlowButton label="Stop this cheque" style={{ marginTop: 12 }} disabled={!account || number.length < 4} onPress={stop} />
      </Card>
      {list.length ? (
        <Card>
          <Text style={s.cardTitle}>Requests</Text>
          {list.map((r) => (
            <View key={r.request_id} style={s.kv}>
              <Text style={s.k}>{r.kind === "BOOK" ? `Chequebook · ${r.detail?.leaves} leaves` : `Stop cheque ${r.detail?.cheque_number}`}</Text>
              <Text style={s.v}>{r.status.toLowerCase()}</Text>
            </View>
          ))}
        </Card>
      ) : null}
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Cash vouchers ───────────────────────────────────────────────────────────────────────────

export function VouchersSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reload] = useAccounts(authHeader, visible);
  const [from, setFrom] = useState(null);
  const [amount, setAmount] = useState(100);
  const [phone, setPhone] = useState("");
  const [made, setMade] = useState(null);
  const [detailId, setDetailId] = useState(null);
  const [list, setList] = useState([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const load = useCallback(() => getVouchers(authHeader).then((d) => setList(d.vouchers || [])).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (visible) { load(); setMade(null); setErr(""); }
  }, [visible, load]);
  const make = async () => {
    setBusy(true); setErr("");
    try {
      if (phone && checkPhone(phone)) throw new Error(checkPhone(phone));
      setMade(await createVoucher(authHeader, { from_account_id: from, amount, recipient_phone: phone ? localPhone(phone) : null }));
      load(); reload();
    } catch (e) { setErr(e?.message || "Could not create it"); } finally { setBusy(false); }
  };
  return (
    <Sheet visible={visible} title="Cash without a card" onClose={onClose}>
      {made ? (
        <Card style={{ alignItems: "center" }}>
          <Text style={s.label}>Voucher number</Text>
          <Text style={s.big}>{made.number.replace(/(\d{3})(\d{3})(\d{4})/, "$1 $2 $3")}</Text>
          <Text style={[s.label, { marginTop: 12 }]}>PIN (only you can see this)</Text>
          <Text style={s.big}>{made.pin}</Text>
          <Text style={[s.note, { textAlign: "center" }]}>
            {money(made.amount, "GHS")} at any First National Bank ATM or CashPlus agent, until {new Date(made.expires_at).toLocaleString()}.
            Send the number and the PIN separately. Never share them with anyone who calls you.
          </Text>
        </Card>
      ) : (
        <Card>
          <AccountPick label="From" accounts={accounts} value={from} onChange={setFrom} filter={cedi} />
          <Text style={[s.label, { marginTop: 12 }]}>Amount</Text>
          <View style={s.chips}>{[50, 100, 200, 500, 1000].map((a) => <Chip key={a} label={`GH₵${a}`} on={amount === a} onPress={() => setAmount(a)} />)}</View>
          <Text style={[s.label, { marginTop: 12 }]}>Who's collecting? (optional — we text them the number)</Text>
          <TextInput style={s.input} value={phone} keyboardType="phone-pad" onChangeText={(t) => setPhone(formatPhone(t))} placeholder="Their phone number" placeholderTextColor="#9BB3B1" />
          <GlowButton label={`Create voucher · ${money(amount, "GHS")}`} style={{ marginTop: 12 }} disabled={!from} busy={busy} onPress={make} />
        </Card>
      )}
      {list.length ? (
        <Card>
          <Text style={s.cardTitle}>Your vouchers</Text>
          {list.map((v) => (
            <Pressable key={v.voucher_id} onPress={() => setDetailId(v.voucher_id)}
              style={({ pressed }) => [s.vRow, pressed && { backgroundColor: "rgba(0,169,172,0.06)" }]}>
              <View style={s.vIcon}><Ionicons name="cash-outline" size={18} color={brand.tealDeep} /></View>
              <View style={{ flex: 1 }}>
                <Text style={s.vTitle}>{money(v.amount, "GHS")}</Text>
                <Text style={s.vSub}>•••• {v.number_ending} · {new Date(v.created_at).toLocaleDateString([], { day: "2-digit", month: "short" })}</Text>
              </View>
              <View style={[s.badge, s[`b_${v.status}`]]}><Text style={[s.badgeText, s[`bt_${v.status}`]]}>{v.status.toLowerCase()}</Text></View>
              <Ionicons name="chevron-forward" size={16} color={fx.inkSoft} style={{ marginLeft: 6 }} />
            </Pressable>
          ))}
        </Card>
      ) : null}
      <VoucherDetail id={detailId} authHeader={authHeader} onClose={() => setDetailId(null)}
        onCancelled={() => { setDetailId(null); load(); reload(); }} />
      <Err text={err} />
    </Sheet>
  );
}

// ── Verify a bank document ──────────────────────────────────────────────────────────────────

export function VerifySheet({ visible, onClose, initialCode }) {
  const { authHeader } = useAuth();
  const [code, setCode] = useState("");
  const [r, setR] = useState(null);
  const [checked, setChecked] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [viewing, setViewing] = useState(false);
  useEffect(() => {
    if (visible) {
      setR(null); setErr(""); setChecked("");
      setCode(initialCode || "");
      if (initialCode) check(initialCode);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, initialCode]);
  const clean = (c) => String(c || "").trim().toUpperCase();
  const check = async (c) => {
    const k = clean(c ?? code);
    setBusy(true); setErr("");
    const started = Date.now();
    try {
      const res = await verifyDocument(k);
      const wait = 700 - (Date.now() - started);
      if (wait > 0) await new Promise((x) => setTimeout(x, wait));
      setR(res);
      setChecked(k);
    } catch (e) {
      setErr(e?.message || "Could not check");
    } finally {
      setBusy(false);
    }
  };
  const done = r && checked === clean(code);
  return (
    <Sheet visible={visible} title="Verify a document" onClose={onClose}>
      <Card>
        <Text style={s.label}>Verification code on the statement or letter</Text>
        <TextInput style={s.input} value={code} autoCapitalize="characters" autoCorrect={false} maxLength={20}
          onChangeText={(t) => setCode(t.toUpperCase().replace(/[^A-Z0-9-]/g, ""))} placeholder="FNB-XXXXXXXX-XXXX" placeholderTextColor="#9BB3B1" />
        {done ? (
          <>
            <View style={[s.verifiedBtn, !r.genuine && { backgroundColor: "rgba(179,57,46,0.1)" }]}>
              <Ionicons name={r.genuine ? "checkmark-circle" : "close-circle"} size={20} color={r.genuine ? "#6E8A88" : "#B3392E"} />
              <Text style={[s.verifiedText, !r.genuine && { color: "#B3392E" }]}>{r.genuine ? "Verified" : "Not genuine"}</Text>
            </View>
            <Pressable onPress={() => check()} disabled={busy} style={s.recheck}>
              {busy ? <ActivityIndicator size="small" color={brand.tealDeep} /> : <Ionicons name="refresh" size={16} color={brand.tealDeep} />}
              <Text style={s.recheckText}>{busy ? "Checking with the bank…" : "Check again"}</Text>
            </Pressable>
          </>
        ) : (
          <GlowButton label="Check" style={{ marginTop: 12 }} disabled={clean(code).length < 8} busy={busy} onPress={() => check()} />
        )}
      </Card>
      {done ? (
        <Pressable disabled={!r.genuine} onPress={() => setViewing(true)}
          style={({ pressed }) => [pressed && r.genuine && { opacity: 0.85 }]}>
          <Card style={{ borderColor: r.genuine ? brand.teal : "#B3392E", borderWidth: 1.5 }}>
            <View style={{ flexDirection: "row", alignItems: "center", gap: 10 }}>
              <View style={[s.vIcon, !r.genuine && { backgroundColor: "rgba(179,57,46,0.1)" }]}>
                <Ionicons name={r.genuine ? "shield-checkmark" : "warning"} size={18} color={r.genuine ? brand.tealDeep : "#B3392E"} />
              </View>
              <Text style={[s.cardTitle, { flex: 1, marginBottom: 0, color: r.genuine ? brand.tealDeep : "#B3392E" }]}>
                {r.genuine ? "Genuine First National Bank document" : "Not genuine"}
              </Text>
            </View>
            {r.genuine ? (
              <>
                <View style={s.vBox}>
                  {[["Document", r.kind.charAt(0).toUpperCase() + r.kind.slice(1)], ["Account holder", r.holder],
                    ["Account ending", r.account_ending], ["Period", r.period], ["Issued", r.issued]].map(([k, v], i) => (
                    <View key={k} style={[s.vKv, i > 0 && s.vLine]}>
                      <Text style={s.k}>{k}</Text>
                      <Text style={[s.v, { maxWidth: "62%", textAlign: "right" }]}>{v}</Text>
                    </View>
                  ))}
                </View>
                {r.has_copy ? (
                  <View style={s.viewRow}>
                    <Ionicons name="document-text-outline" size={18} color={brand.tealDeep} />
                    <Text style={s.viewText}>Tap to view the bank's copy and compare it with yours</Text>
                    <Ionicons name="chevron-forward" size={16} color={brand.tealDeep} />
                  </View>
                ) : (
                  <Text style={s.note}>Compare these details with the paper. A copy of this document isn't stored for viewing.</Text>
                )}
              </>
            ) : <Text style={[s.small, { textAlign: "left", marginTop: 8 }]}>{r.message}</Text>}
          </Card>
        </Pressable>
      ) : null}
      <Err text={err} />
      <DocumentViewer visible={viewing && !!r?.has_copy} code={checked} authHeader={authHeader} onClose={() => setViewing(false)} />
    </Sheet>
  );
}

/** The bank's copy of a verified document, shown full-height in a glass panel. */
function DocumentViewer({ visible, code, authHeader, onClose }) {
  const [uri, setUri] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!visible) return;
    setUri(null); setErr("");
    downloadVerifiedDocument(authHeader, code).then(setUri).catch((e) => setErr(e?.message || "Couldn't open it"));
  }, [visible, code, authHeader]);
  const WebView = (() => {
    try {
      return require("react-native-webview").WebView;
    } catch {
      return null;
    }
  })();
  return (
    <GlassModal visible={visible} title="Bank's copy" subtitle={`Verification code ${code}`} onClose={onClose} maxHeight="94%"
      footer={uri ? <GlowButton tone="light" icon="share-outline" label="Save or share" onPress={() => Share.share({ url: uri }).catch(() => {})} /> : null}>
      <View style={s.docFrame}>
        {err ? <Text style={[s.err, { padding: 16 }]}>{err}</Text> : !uri || !WebView ? (
          <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 60 }} />
        ) : (
          <WebView source={{ uri }} originWhitelist={["*"]} allowFileAccess allowingReadAccessToURL={uri}
            style={{ flex: 1, backgroundColor: "#FFFFFF" }} />
        )}
      </View>
      <Text style={s.note}>This is the exact document the bank issued. Every figure on the copy you were given must match it.</Text>
    </GlassModal>
  );
}

function VoucherDetail({ id, authHeader, onClose, onCancelled }) {
  const [v, setV] = useState(null);
  const [err, setErr] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setV(null); setErr(""); setConfirm(false);
    if (id) getVoucher(authHeader, id).then(setV).catch((e) => setErr(e?.message || "Couldn't load it"));
  }, [id, authHeader]);
  const left = v ? Math.max(0, new Date(v.expires_at).getTime() - Date.now()) : 0;
  const hrs = Math.floor(left / 3600000);
  const mins = Math.floor((left % 3600000) / 60000);
  const cancel = async () => {
    setBusy(true);
    try { await cancelVoucher(authHeader, id); onCancelled(); } catch (e) { setErr(e?.message || "Couldn't cancel it"); } finally { setBusy(false); }
  };
  return (
    <GlassModal visible={!!id} title="Cash voucher" subtitle={v ? `From account ••${v.from_account_ending}` : undefined} onClose={onClose}>
      {!v ? (err ? <Text style={s.err}>{err}</Text> : <ActivityIndicator color={brand.tealDeep} style={{ marginVertical: 30 }} />) : (
        <>
          <View style={s.vHero}>
            <Text style={s.vAmount}>{money(v.amount, "GHS")}</Text>
            <View style={[s.badge, s[`b_${v.status}`], { alignSelf: "center", marginTop: 8 }]}>
              <Text style={[s.badgeText, s[`bt_${v.status}`]]}>{v.status.toLowerCase()}</Text>
            </View>
          </View>
          <View style={s.vBox}>
            {[["Voucher number", v.number.replace(/(\d{3})(\d{3})(\d{4})/, "$1 $2 $3")],
              ["Sent to", v.recipient_phone || "Not sent by SMS"],
              ["Created", new Date(v.created_at).toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })],
              [v.status === "ACTIVE" ? "Expires in" : "Expired", v.status === "ACTIVE" ? `${hrs} h ${mins} min` : new Date(v.expires_at).toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })],
              ["PIN", "Shown only once, when you created it"],
            ].map(([k, val], i) => (
              <View key={k} style={[s.vKv, i > 0 && s.vLine]}>
                <Text style={s.k}>{k}</Text>
                <Text style={[s.v, { maxWidth: "60%", textAlign: "right" }]}>{val}</Text>
              </View>
            ))}
          </View>
          {v.status === "ACTIVE" ? (
            <>
              <GlowButton tone="light" icon="share-outline" label="Share voucher number" style={{ marginTop: 14 }}
                onPress={() => Share.share({ message: `First National Bank cash voucher ${v.number} for GHS ${v.amount}. Collect at an FNB ATM or CashPlus agent. I'll send the PIN separately.` }).catch(() => {})} />
              {confirm ? (
                <View style={s.confirmBox}>
                  <Text style={s.small}>Cancel this voucher? The GHS {v.amount} goes straight back to your account.</Text>
                  <View style={{ flexDirection: "row", gap: 10, marginTop: 10 }}>
                    <GlowButton tone="light" label="Keep it" style={{ flex: 1 }} onPress={() => setConfirm(false)} />
                    <GlowButton tone="orange" label="Cancel voucher" style={{ flex: 1 }} busy={busy} onPress={cancel} />
                  </View>
                </View>
              ) : (
                <Pressable onPress={() => setConfirm(true)} style={{ alignItems: "center", paddingVertical: 14 }}>
                  <Text style={s.unlink}>Cancel voucher</Text>
                </Pressable>
              )}
            </>
          ) : null}
          <Text style={s.note}>Never share the PIN with anyone who calls you. First National Bank will never ask for it.</Text>
          {err ? <Text style={s.err}>{err}</Text> : null}
        </>
      )}
    </GlassModal>
  );
}

// ── Statements for any dates ────────────────────────────────────────────────────────────────

const daysAgo = (n) => {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return iso(d);
};
const monthStart = (back) => {
  const d = new Date();
  return iso(new Date(d.getFullYear(), d.getMonth() - back, 1));
};
const monthEnd = (back) => {
  const d = new Date();
  return iso(new Date(d.getFullYear(), d.getMonth() - back + 1, 0));
};

export function StatementSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts] = useAccounts(authHeader, visible);
  const [account, setAccount] = useState(null);
  const today = iso(new Date());
  const earliest = daysAgo(365 * 7);
  const [from, setFrom] = useState(monthStart(0));
  const [to, setTo] = useState(today);
  const [preset, setPreset] = useState("this");
  const [editing, setEditing] = useState(null); // "from" | "to"
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (visible) { setErr(""); setEditing(null); }
  }, [visible]);

  const presets = [
    ["this", "This month", () => [monthStart(0), today]],
    ["last", "Last month", () => [monthStart(1), monthEnd(1)]],
    ["3m", "3 months", () => [daysAgo(90), today]],
    ["6m", "6 months", () => [daysAgo(182), today]],
    ["12m", "12 months", () => [daysAgo(365), today]],
  ];
  const span = (new Date(to) - new Date(from)) / 86400000;
  const problem = !account ? "Choose an account" : from > to ? "The start date must be before the end date"
    : span > 366 ? "A statement can cover up to 12 months" : "";

  const download = async () => {
    if (problem) return setErr(problem);
    setBusy(true); setErr("");
    try {
      const uri = await downloadRangeStatement(authHeader, account, from, to);
      await Share.share({ url: uri, title: "First National Bank statement" });
    } catch (e) {
      setErr(e?.message || "Couldn't create the statement");
    } finally {
      setBusy(false);
    }
    return null;
  };
  const acc = accounts.find((a) => a.account_id === account);

  return (
    <GlassModal visible={visible} title="Statement" subtitle="Choose the account and the dates" onClose={onClose}
      footer={<GlowButton label="Download PDF statement" icon="download-outline" busy={busy} onPress={download} />}>
      <AccountPick label="Account" accounts={accounts} value={account} onChange={setAccount} />
      <Text style={[s.label, { marginTop: 14 }]}>Period</Text>
      <View style={s.chips}>
        {presets.map(([k, label, fn]) => (
          <Chip key={k} label={label} on={preset === k} onPress={() => { const [f, t] = fn(); setFrom(f); setTo(t); setPreset(k); setEditing(null); }} />
        ))}
      </View>
      <View style={s.dateRow}>
        {[["from", "From", from], ["to", "To", to]].map(([k, label, val]) => (
          <Pressable key={k} onPress={() => setEditing(editing === k ? null : k)} style={[s.dateBox, editing === k && s.dateOn]}>
            <Text style={s.dateLabel}>{label}</Text>
            <View style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
              <Ionicons name="calendar-outline" size={16} color={brand.tealDeep} />
              <Text style={s.dateVal}>{pretty(val)}</Text>
            </View>
          </Pressable>
        ))}
      </View>
      {editing ? (
        <View style={{ marginTop: 10 }}>
          <CalendarPicker
            value={editing === "from" ? from : to}
            min={editing === "from" ? earliest : from}
            max={editing === "from" ? to : today}
            rangeStart={from} rangeEnd={to}
            onChange={(d) => { if (editing === "from") setFrom(d); else setTo(d); setPreset(null); setEditing(editing === "from" ? "to" : null); }}
          />
        </View>
      ) : null}
      <View style={s.stmtInfo}>
        <Ionicons name="document-text-outline" size={18} color={brand.tealDeep} />
        <Text style={s.small}>
          {acc ? `${acc.name || acc.product_name} · ` : ""}{pretty(from)} – {pretty(to)} · {Math.round(span) + 1} days.
          Free, with a verification code anyone can check.
        </Text>
      </View>
      {err ? <Text style={s.err}>{err}</Text> : null}
    </GlassModal>
  );
}

const s = StyleSheet.create({
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 10 },
  headTitle: { flex: 1, textAlign: "center", fontSize: 20, fontWeight: "700", color: fx.ink },
  card: {
    backgroundColor: "rgba(255,255,255,0.62)", borderRadius: 24, padding: 18, marginBottom: 14, borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: brand.tealDeep, shadowOpacity: 0.07, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 2,
  },
  cardTitle: { fontSize: 15, fontWeight: "700", color: fx.ink, marginBottom: 8 },
  label: { fontSize: 14, fontWeight: "600", color: fx.inkSoft, marginBottom: 6 },
  input: { fontSize: 16, color: fx.ink, paddingVertical: 13, paddingHorizontal: 14, borderRadius: 14, backgroundColor: "rgba(255,255,255,0.8)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)" },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 12, backgroundColor: "#F1F7F6", borderWidth: 1, borderColor: "rgba(11,31,30,0.06)", marginTop: 4 },
  chipOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  chipText: { fontSize: 14, fontWeight: "600", color: fx.ink },
  chipTextOn: { color: "#FFFFFF" },
  opt: { flexDirection: "row", alignItems: "center", paddingVertical: 10, paddingHorizontal: 10, borderRadius: 14, marginTop: 8, backgroundColor: "#F7FBFA", borderWidth: 1.5, borderColor: "transparent" },
  optOn: { borderColor: brand.teal, backgroundColor: "#E6F6F4" },
  optTitle: { flex: 1, fontSize: 15, fontWeight: "600", color: fx.ink },
  unlink: { fontSize: 13, fontWeight: "700", color: "#B3392E" },
  muted: { color: fx.inkSoft, fontSize: 14, marginTop: 4 },
  note: { fontSize: 12.5, color: fx.inkSoft, lineHeight: 18, marginTop: 8 },
  err: { color: "#B3392E", fontSize: 14, marginTop: 8 },
  ok: { color: brand.tealDeep, fontSize: 14, fontWeight: "600", marginTop: 8 },
  small: { fontSize: 13, color: fx.inkSoft, marginTop: 3, textAlign: "center" },
  big: { fontSize: 26, fontWeight: "800", color: fx.ink, letterSpacing: -0.5, marginTop: 2 },
  kv: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingVertical: 8 },
  k: { fontSize: 14, color: fx.inkSoft, flex: 1 },
  v: { fontSize: 14, fontWeight: "700", color: fx.ink },
  scanner: { height: 360, borderRadius: 24, overflow: "hidden", backgroundColor: "#000", alignItems: "center", justifyContent: "center" },
  scanFrame: { width: 220, height: 220, borderRadius: 24, borderWidth: 3, borderColor: "#FFFFFF" },
  okBadge: { width: 52, height: 52, borderRadius: 26, backgroundColor: brand.teal, alignItems: "center", justifyContent: "center" },
  qrWrap: { padding: 14, backgroundColor: "#FFFFFF", borderRadius: 20 },
  vRow: { flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 10, paddingHorizontal: 4, borderRadius: 14 },
  vIcon: { width: 36, height: 36, borderRadius: 12, backgroundColor: "rgba(0,169,172,0.1)", alignItems: "center", justifyContent: "center" },
  vTitle: { fontSize: 15, fontWeight: "700", color: fx.ink },
  vSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  badge: { paddingHorizontal: 9, paddingVertical: 4, borderRadius: 10, backgroundColor: "rgba(0,0,0,0.06)" },
  badgeText: { fontSize: 11.5, fontWeight: "700", color: fx.inkSoft, textTransform: "capitalize" },
  b_ACTIVE: { backgroundColor: "rgba(0,169,172,0.14)" }, bt_ACTIVE: { color: brand.tealDeep },
  b_REDEEMED: { backgroundColor: "rgba(14,159,110,0.14)" }, bt_REDEEMED: { color: "#0E7A55" },
  b_CANCELLED: { backgroundColor: "rgba(179,57,46,0.1)" }, bt_CANCELLED: { color: "#B3392E" },
  b_EXPIRED: { backgroundColor: "rgba(250,157,30,0.16)" }, bt_EXPIRED: { color: "#A45D07" },
  vHero: { alignItems: "center", paddingVertical: 8 },
  vAmount: { fontSize: 32, fontWeight: "800", color: fx.ink, letterSpacing: -0.8 },
  vBox: { marginTop: 14, borderRadius: 18, backgroundColor: "rgba(255,255,255,0.75)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)", paddingHorizontal: 14 },
  vKv: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingVertical: 12 },
  vLine: { borderTopWidth: 1, borderTopColor: "rgba(0,125,119,0.08)" },
  confirmBox: { marginTop: 12, padding: 12, borderRadius: 16, backgroundColor: "rgba(255,244,232,0.9)" },
  dateRow: { flexDirection: "row", gap: 10, marginTop: 14 },
  dateBox: { flex: 1, padding: 12, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.8)", borderWidth: 1.5, borderColor: "rgba(0,125,119,0.12)" },
  dateOn: { borderColor: brand.teal },
  dateLabel: { fontSize: 12, fontWeight: "600", color: fx.inkSoft, marginBottom: 4 },
  dateVal: { fontSize: 15, fontWeight: "700", color: fx.ink },
  verifiedBtn: {
    marginTop: 12, height: 54, borderRadius: 18, flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(110,138,136,0.14)",
  },
  verifiedText: { fontSize: 16, fontWeight: "700", color: "#6E8A88" },
  recheck: { flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 6, paddingTop: 12 },
  recheckText: { fontSize: 14, fontWeight: "600", color: brand.tealDeep },
  viewRow: { flexDirection: "row", alignItems: "center", gap: 8, marginTop: 12, padding: 12, borderRadius: 14, backgroundColor: "rgba(230,246,245,0.9)" },
  viewText: { flex: 1, fontSize: 13.5, fontWeight: "600", color: brand.tealDeep },
  docFrame: { height: 520, borderRadius: 18, overflow: "hidden", backgroundColor: "#FFFFFF", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)" },
  stmtInfo: { flexDirection: "row", gap: 8, marginTop: 14, padding: 12, borderRadius: 16, backgroundColor: "rgba(230,246,245,0.8)" },
});
