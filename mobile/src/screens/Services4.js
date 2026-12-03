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
import QRCode from "react-native-qrcode-svg";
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
  getVouchers,
  getWallets,
  linkWallet,
  momoTopUp,
  orderChequebook,
  qrPay,
  qrReport,
  qrRequest,
  qrResolve,
  stopCheque,
  unlinkWallet,
  verifyDocument,
} from "../api";
import { Screen } from "../components/Glass";
import { GlowButton, IconTile, fx } from "../components/Fintech";
import { ListPickerSheet, SelectRow, money } from "../components/Pickers";
import { ReceiptSheet } from "../components/Banking";
import { brand } from "../theme";

// ── Shared bits (same look as Services.js) ──────────────────────────────────────────────────

export function Sheet({ visible, title, onClose, children, footer }) {
  const insets = useSafeAreaInsets();
  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <Screen>
        <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
          <View style={[s.head, { paddingTop: insets.top + 6 }]}>
            <Pressable onPress={onClose} hitSlop={12} accessibilityLabel="Back">
              <Ionicons name="arrow-back" size={24} color={fx.ink} />
            </Pressable>
            <Text style={s.headTitle}>{title}</Text>
            <View style={{ width: 24 }} />
          </View>
          <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 30 }} keyboardShouldPersistTaps="handled">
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
        <TextInput style={s.input} value={amount} keyboardType="decimal-pad" onChangeText={(t) => setAmount(t.replace(/[^0-9.]/g, ""))} placeholder="GHS" placeholderTextColor="#9BB3B1" />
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
      const r = await linkWallet(authHeader, { phone });
      setLinking(r);
      setOk(`We sent a code to ${phone}${r.test_code ? ` (test code: ${r.test_code})` : ""}.`);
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
          <TextInput style={[s.input, { marginTop: 12 }]} value={amount} keyboardType="decimal-pad" onChangeText={(t) => setAmount(t.replace(/[^0-9.]/g, ""))} placeholder="Amount (GHS)" placeholderTextColor="#9BB3B1" />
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
            <TextInput style={s.input} value={phone} keyboardType="phone-pad" onChangeText={setPhone} placeholder="MTN, Telecel or AT number" placeholderTextColor="#9BB3B1" />
            <GlowButton label="Send code to this number" style={{ marginTop: 12 }} disabled={phone.replace(/\D/g, "").length < 10} onPress={start} />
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
        <TextInput style={s.input} value={number} keyboardType="number-pad" onChangeText={setNumber} placeholder="Cheque number" placeholderTextColor="#9BB3B1" />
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
      setMade(await createVoucher(authHeader, { from_account_id: from, amount, recipient_phone: phone || null }));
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
          <TextInput style={s.input} value={phone} keyboardType="phone-pad" onChangeText={setPhone} placeholder="Their phone number" placeholderTextColor="#9BB3B1" />
          <GlowButton label={`Create voucher · ${money(amount, "GHS")}`} style={{ marginTop: 12 }} disabled={!from} busy={busy} onPress={make} />
        </Card>
      )}
      {list.length ? (
        <Card>
          <Text style={s.cardTitle}>Your vouchers</Text>
          {list.map((v) => (
            <View key={v.voucher_id} style={s.kv}>
              <Text style={s.k}>•••• {v.number_ending} · {money(v.amount, "GHS")} · {v.status.toLowerCase()}</Text>
              {v.status === "ACTIVE" ? (
                <Pressable onPress={() => cancelVoucher(authHeader, v.voucher_id).then(() => { load(); reload(); })}><Text style={s.unlink}>Cancel</Text></Pressable>
              ) : null}
            </View>
          ))}
        </Card>
      ) : null}
      <Err text={err} />
    </Sheet>
  );
}

// ── Verify a bank document ──────────────────────────────────────────────────────────────────

export function VerifySheet({ visible, onClose, initialCode }) {
  const [code, setCode] = useState("");
  const [r, setR] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (visible) { setR(null); setErr(""); setCode(initialCode || ""); if (initialCode) check(initialCode); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, initialCode]);
  const check = async (c) => {
    setErr("");
    try { setR(await verifyDocument((c || code).trim())); } catch (e) { setErr(e?.message || "Could not check"); }
  };
  return (
    <Sheet visible={visible} title="Verify a document" onClose={onClose}>
      <Card>
        <Text style={s.label}>Verification code on the statement or letter</Text>
        <TextInput style={s.input} value={code} autoCapitalize="characters" onChangeText={setCode} placeholder="FNB-XXXXXXXX-XXXX" placeholderTextColor="#9BB3B1" />
        <GlowButton label="Check" style={{ marginTop: 12 }} disabled={code.trim().length < 8} onPress={() => check()} />
      </Card>
      {r ? (
        <Card style={{ borderColor: r.genuine ? brand.teal : "#B3392E", borderWidth: 1.5 }}>
          <Text style={[s.cardTitle, { color: r.genuine ? brand.tealDeep : "#B3392E" }]}>
            {r.genuine ? "Genuine First National Bank document" : "Not genuine"}
          </Text>
          {r.genuine ? (
            <>
              <Text style={s.small}>{r.kind} · {r.holder} · account ending {r.account_ending}</Text>
              <Text style={s.small}>Period {r.period} · issued {r.issued}</Text>
              <Text style={s.note}>Check these match the paper exactly.</Text>
            </>
          ) : <Text style={s.small}>{r.message}</Text>}
        </Card>
      ) : null}
      <Err text={err} />
    </Sheet>
  );
}

// ── QR: scan to pay ─────────────────────────────────────────────────────────────────────────

export function QrScanSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reload] = useAccounts(authHeader, visible);
  const [permission, setPermission] = useState(null);
  const [payload, setPayload] = useState(null);
  const [res, setRes] = useState(null);
  const [from, setFrom] = useState(null);
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [receipt, setReceipt] = useState(null);
  const [verifyCode, setVerifyCode] = useState(null);
  const scanned = useRef(false);
  const Camera = useRef(null);
  if (!Camera.current) {
    try {
      Camera.current = require("expo-camera");
    } catch {
      Camera.current = {};
    }
  }
  useEffect(() => {
    if (!visible) return;
    setPayload(null); setRes(null); setErr(""); setAmount(""); scanned.current = false;
    Camera.current.Camera?.requestCameraPermissionsAsync?.().then((p) => setPermission(p?.granted)).catch(() => setPermission(false));
  }, [visible]);

  const onScan = async ({ data }) => {
    if (scanned.current) return;
    scanned.current = true;
    const text = String(data || "");
    if (text.startsWith("FNB-VERIFY:")) {
      setVerifyCode(text.slice(11));
      return;
    }
    setPayload(text);
    try { setRes(await qrResolve(authHeader, text)); } catch (e) { setErr(e?.message || "Could not check this code"); }
  };
  const pay = async () => {
    setBusy(true); setErr("");
    try {
      const r = await qrPay(authHeader, { payload, from_account_id: from, amount: res.amount ? null : Number(amount) });
      setReceipt(r.transaction_id); reload();
    } catch (e) { setErr(e?.message || "Payment failed"); } finally { setBusy(false); }
  };
  const CameraView = Camera.current.CameraView;

  return (
    <Sheet visible={visible} title="Scan to pay" onClose={onClose}>
      {!payload ? (
        permission === false ? (
          <Text style={s.err}>Camera access is off. Turn it on in your phone's Settings to scan.</Text>
        ) : CameraView ? (
          <View style={s.scanner}>
            <CameraView style={StyleSheet.absoluteFill} facing="back" barcodeScannerSettings={{ barcodeTypes: ["qr"] }} onBarcodeScanned={onScan} />
            <View style={s.scanFrame} />
          </View>
        ) : <ActivityIndicator color={brand.tealDeep} />
      ) : !res ? (
        <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 30 }} />
      ) : res.verified ? (
        <>
          <Card style={{ alignItems: "center" }}>
            <View style={s.okBadge}><Ionicons name="shield-checkmark" size={26} color="#FFFFFF" /></View>
            <Text style={[s.cardTitle, { marginTop: 10 }]}>Verified First National Bank code</Text>
            <Text style={s.big}>{res.payee}</Text>
            <Text style={s.small}>{res.bank} · account ending {res.account_ending}</Text>
            {res.note ? <Text style={s.small}>“{res.note}”</Text> : null}
            {res.amount ? <Text style={[s.big, { marginTop: 8 }]}>{money(res.amount, "GHS")}</Text> : null}
          </Card>
          {res.own_code ? <Text style={s.err}>This is your own code.</Text> : (
            <Card>
              <AccountPick label="Pay from" accounts={accounts} value={from} onChange={setFrom} filter={cedi} />
              {!res.amount ? (
                <TextInput style={[s.input, { marginTop: 12 }]} value={amount} keyboardType="decimal-pad" onChangeText={(t) => setAmount(t.replace(/[^0-9.]/g, ""))} placeholder="Amount (GHS)" placeholderTextColor="#9BB3B1" />
              ) : null}
              <GlowButton label={`Pay ${res.payee}`} style={{ marginTop: 12 }} disabled={!from || (!res.amount && !(Number(amount) > 0))} busy={busy} onPress={pay} />
              <Text style={s.note}>Check the name matches who you mean to pay. We show the bank's record, not what the code says.</Text>
            </Card>
          )}
        </>
      ) : (
        <Card style={{ borderColor: "#B3392E", borderWidth: 1.5 }}>
          <View style={[s.okBadge, { backgroundColor: "#B3392E" }]}><Ionicons name="warning" size={26} color="#FFFFFF" /></View>
          <Text style={[s.cardTitle, { color: "#B3392E", marginTop: 10 }]}>
            {res.kind === "link" ? "This QR code is a web link" : "Not a verified First National Bank code"}
          </Text>
          <Text style={s.small}>{res.warning}</Text>
          <Text style={s.note}>We have not opened it. First National Bank will never ask you to log in through a QR code.</Text>
          <View style={[s.chips, { marginTop: 8 }]}>
            <Chip label="Report this code" onPress={() => qrReport(authHeader, payload, res.kind).then(() => setErr("Reported. Thank you."))} />
            <Chip label="Scan again" onPress={() => { setPayload(null); setRes(null); scanned.current = false; }} />
          </View>
        </Card>
      )}
      <Err text={err} />
      <ReceiptSheet visible={!!receipt} authHeader={authHeader} transactionId={receipt} onClose={() => { setReceipt(null); onClose(); }} />
      <VerifySheet visible={!!verifyCode} initialCode={verifyCode} onClose={() => { setVerifyCode(null); scanned.current = false; }} />
    </Sheet>
  );
}

// ── QR: my code (get paid) ──────────────────────────────────────────────────────────────────

export function MyQrSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts] = useAccounts(authHeader, visible);
  const [account, setAccount] = useState(null);
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const [code, setCode] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (visible) { setCode(null); setErr(""); }
  }, [visible]);
  const make = async () => {
    setErr("");
    try {
      setCode(await qrRequest(authHeader, { account_id: account, amount: amount ? Number(amount) : null, note: note || null }));
    } catch (e) { setErr(e?.message || "Could not create a code"); }
  };
  return (
    <Sheet visible={visible} title="Get paid by QR" onClose={onClose}>
      {code ? (
        <Card style={{ alignItems: "center" }}>
          <View style={s.qrWrap}><QRCode value={code.payload} size={220} color="#0B1F1E" backgroundColor="#FFFFFF" /></View>
          {code.amount ? <Text style={[s.big, { marginTop: 12 }]}>{money(code.amount, "GHS")}</Text> : null}
          <Text style={[s.note, { textAlign: "center" }]}>
            {code.amount
              ? `Pays once, until ${new Date(code.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.`
              : "Reusable code for your account."} Signed by First National Bank — the payer's app checks it before paying.
          </Text>
          <Chip label="Make another" onPress={() => setCode(null)} />
        </Card>
      ) : (
        <Card>
          <AccountPick label="Into" accounts={accounts} value={account} onChange={setAccount} filter={cedi} />
          <Text style={[s.label, { marginTop: 12 }]}>Amount (optional — with an amount the code pays once and expires in 15 minutes)</Text>
          <TextInput style={s.input} value={amount} keyboardType="decimal-pad" onChangeText={(t) => setAmount(t.replace(/[^0-9.]/g, ""))} placeholder="GHS" placeholderTextColor="#9BB3B1" />
          <TextInput style={[s.input, { marginTop: 10 }]} value={note} onChangeText={setNote} placeholder="What it's for (optional)" placeholderTextColor="#9BB3B1" />
          <GlowButton label="Show my code" style={{ marginTop: 12 }} disabled={!account} onPress={make} />
        </Card>
      )}
      <Err text={err} />
    </Sheet>
  );
}

const s = StyleSheet.create({
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 10 },
  headTitle: { flex: 1, textAlign: "center", fontSize: 20, fontWeight: "700", color: fx.ink },
  card: {
    backgroundColor: "rgba(255,255,255,0.9)", borderRadius: 22, padding: 16, marginBottom: 14, borderWidth: 1, borderColor: "#FFFFFF",
    shadowColor: brand.tealDeep, shadowOpacity: 0.07, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 2,
  },
  cardTitle: { fontSize: 15, fontWeight: "800", color: fx.ink, marginBottom: 8 },
  label: { fontSize: 14, fontWeight: "600", color: fx.inkSoft, marginBottom: 6 },
  input: { fontSize: 16, color: fx.ink, paddingVertical: 13, paddingHorizontal: 14, borderRadius: 14, backgroundColor: "#F4FAF9", borderWidth: 1, borderColor: "rgba(11,31,30,0.06)" },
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
});
