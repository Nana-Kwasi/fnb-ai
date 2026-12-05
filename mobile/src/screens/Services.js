/**
 * Services: airtime & data, foreign currency, save & invest, loans, letters, and the branch /
 * ATM finder. Opened from Home ("More"); each service is a full-screen sheet.
 */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Dimensions,
  KeyboardAvoidingView,
  Linking,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  Share,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import * as SecureStore from "expo-secure-store";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import { useApiKey } from "../context/ApiKeyContext";
import {
  applyLoan,
  buyPrepaid,
  convertFx,
  createServiceRequest,
  downloadLetter,
  getInsurance,
  getRewards,
  getServiceRequests,
  getSpending,
  findLocations,
  getAccounts,
  getFxRates,
  getInvestmentProducts,
  getInvestments,
  getLetters,
  getLoanApplications,
  getLoanProducts,
  getPrepaidCatalogue,
  getPrepaidRecent,
  foreignComplete,
  foreignOptions,
  foreignStart,
  openInvestment,
  quoteFx,
  quoteLoan,
  requestLetter,
  withdrawInvestment,
} from "../api";
import { GlassIconButton, GlassPane, GlassSheetBg, Screen } from "../components/Glass";
import { BlurView } from "expo-blur";
import { LinearGradient } from "expo-linear-gradient";
import FnbLogo from "../components/FnbLogo";
import ActionTile from "../components/ActionTile";
import { Badge, GlowButton, Headline, IconTile, Lede, fx } from "../components/Fintech";
import { ListPickerSheet, SelectRow, money } from "../components/Pickers";
import { ReceiptSheet } from "../components/Banking";
import { brand } from "../theme";
import { checkPhone, digits, formatAmount, formatPhone, localPhone } from "../validate";
import careOpener from "../careOpener";
import { AirtimeFlow, CashFlow, WalletsFlow } from "./Flows";
import {
  ChequesSheet,
  MomoSheet,
  StandingOrdersSheet,
  StatementSheet,
  VerifySheet,
  VouchersSheet,
} from "./Services4";

// ── Shared shell and bits ───────────────────────────────────────────────────────────────────

function Sheet({ visible, title, onClose, children, footer }) {
  const insets = useSafeAreaInsets();
  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <Screen>
        <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : undefined}>
          <View style={[s.head, { paddingTop: insets.top + 6 }]}>
            <GlassIconButton icon="arrow-back" onPress={onClose} label="Back" />
            <Text style={s.headTitle}>{title}</Text>
            <View style={{ width: 42 }} />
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
    if (!authHeader) return;
    getAccounts(authHeader).then((d) => setAccounts(d.accounts || [])).catch(() => {});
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
  return (
    <>
      <SelectRow label={label} value={cur ? `${cur.name || cur.product_name} · ${money(cur.balance, cur.currency)}` : null}
        placeholder="Select account" onPress={() => setOpen(true)} />
      <ListPickerSheet
        visible={open}
        title={label}
        options={list.map((a) => ({ key: a.account_id, label: a.name || a.product_name, sub: a.account_id,
          right: money(a.balance, a.currency) }))}
        selectedKey={value}
        onPick={(o) => onChange(o.key)}
        onClose={() => setOpen(false)}
      />
    </>
  );
}

// ── Airtime & data ──────────────────────────────────────────────────────────────────────────

const PREFIX = { MTN: ["024", "054", "055", "059", "025", "053"], TELECEL: ["020", "050"], AT: ["026", "056", "027", "057"] };
const netOf = (p) => Object.keys(PREFIX).find((k) => PREFIX[k].includes(String(p).replace(/\D/g, "").slice(0, 3)));

function AirtimeSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts] = useAccounts(authHeader, visible);
  const [cat, setCat] = useState(null);
  const [recent, setRecent] = useState([]);
  const [phone, setPhone] = useState("");
  const [net, setNet] = useState(null);
  const [kind, setKind] = useState("airtime");
  const [amount, setAmount] = useState("10");
  const [bundle, setBundle] = useState(null);
  const [from, setFrom] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [receipt, setReceipt] = useState(null);

  useEffect(() => {
    if (!visible) return;
    setErr("");
    getPrepaidCatalogue(authHeader).then(setCat).catch(() => {});
    getPrepaidRecent(authHeader).then((d) => setRecent(d.recent || [])).catch(() => {});
  }, [visible, authHeader]);
  useEffect(() => {
    if (!from && accounts[0]) setFrom(accounts.find((a) => a.currency === "GHS")?.account_id || accounts[0].account_id);
  }, [accounts, from]);
  useEffect(() => {
    const n = netOf(phone);
    if (n) setNet(n);
  }, [phone]);

  const bundles = (cat?.bundles || {})[net] || [];
  const price = kind === "data" ? bundles.find((b) => b.code === bundle)?.price || 0 : Number(amount || 0);
  const ready = !checkPhone(phone) && net && from && price > 0 && price <= 2000;

  const buy = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await buyPrepaid(authHeader, {
        from_account_id: from, phone: localPhone(phone), network: net, kind,
        amount: kind === "airtime" ? Number(amount) : null, bundle_code: kind === "data" ? bundle : null,
      });
      setReceipt(r.transaction_id);
    } catch (e) {
      setErr(e?.message || "That didn't go through");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet visible={visible} title="Airtime/Bundle" onClose={onClose}
      footer={<GlowButton label={price ? `Buy for ${money(price, "GHS")} · free` : "Buy"} disabled={!ready} busy={busy} onPress={buy} />}>
      <Card>
        <Text style={s.label}>Phone number</Text>
        <TextInput style={s.input} value={phone} onChangeText={(t) => setPhone(formatPhone(t))} keyboardType="phone-pad"
          placeholder="0244 123 456" placeholderTextColor="#9BB3B1" />
        {recent.length ? (
          <View style={s.chips}>
            {recent.map((r) => <Chip key={r.phone} label={r.phone} on={localPhone(phone) === localPhone(r.phone)} onPress={() => setPhone(formatPhone(r.phone))} />)}
          </View>
        ) : null}
        <Text style={[s.label, { marginTop: 14 }]}>Network</Text>
        <View style={s.chips}>
          {(cat?.networks || []).map((n) => <Chip key={n.key} label={n.name} on={net === n.key} onPress={() => setNet(n.key)} />)}
        </View>
      </Card>
      <Card>
        <View style={s.chips}>
          <Chip label="Airtime" on={kind === "airtime"} onPress={() => setKind("airtime")} />
          <Chip label="Data bundle" on={kind === "data"} onPress={() => setKind("data")} />
        </View>
        {kind === "airtime" ? (
          <>
            <View style={[s.chips, { marginTop: 12 }]}>
              {(cat?.airtime_amounts || [5, 10, 20, 50, 100]).map((a) => (
                <Chip key={a} label={`GH₵${a}`} on={Number(amount) === a} onPress={() => setAmount(String(a))} />
              ))}
            </View>
            <TextInput style={[s.input, { marginTop: 10 }]} value={amount} keyboardType="decimal-pad"
              onChangeText={(t) => setAmount(formatAmount(t))} placeholder="Other amount" placeholderTextColor="#9BB3B1" />
          </>
        ) : !net ? (
          <Text style={s.muted}>Enter a number or pick a network to see bundles.</Text>
        ) : (
          bundles.map((b) => (
            <Pressable key={b.code} onPress={() => setBundle(b.code)} style={[s.opt, bundle === b.code && s.optOn]}>
              <Text style={s.optTitle}>{b.label}</Text>
              <Text style={s.optRight}>{money(b.price, "GHS")}</Text>
            </Pressable>
          ))
        )}
      </Card>
      <Card><AccountPick label="Pay from" accounts={accounts} value={from} onChange={setFrom} filter={(a) => a.currency === "GHS"} /></Card>
      <Text style={s.note}>{cat?.note}</Text>
      <Err text={err} />
      <ReceiptSheet visible={!!receipt} authHeader={authHeader} transactionId={receipt}
        onClose={() => { setReceipt(null); onClose(); }} />
    </Sheet>
  );
}

// ── Foreign currency ────────────────────────────────────────────────────────────────────────

function Pick({ label, value, options, onChange, placeholder = "Choose" }) {
  const [open, setOpen] = useState(false);
  const cur = options.find((o) => o.key === value);
  return (
    <View style={{ marginTop: 12 }}>
      <Text style={s.label}>{label}</Text>
      <Pressable style={s.pickBox} onPress={() => setOpen(true)}>
        <Text style={[s.pickText, !cur && { color: "#9BB3B1" }]} numberOfLines={1}>{cur ? cur.label : placeholder}</Text>
        <Ionicons name="chevron-down" size={18} color={fx.inkSoft} />
      </Pressable>
      <ListPickerSheet visible={open} title={label} selectedKey={value} options={options}
        onPick={(o) => onChange(o.key)} onClose={() => setOpen(false)} />
    </View>
  );
}

const fxKind = (a) => (a.currency === "GHS" ? "local" : String(a.account_type || "").toLowerCase() === "fea" ? "fea" : "fca");

/** Open an FCA or FEA — the bank-standard form for an existing, verified customer. */
function OpenForeign({ authHeader, onDone, onCancel }) {
  const [o, setO] = useState(null);
  const [kind, setKind] = useState(null);
  const [ccy, setCcy] = useState(null);
  const [purpose, setPurpose] = useState(null);
  const [source, setSource] = useState(null);
  const [monthly, setMonthly] = useState(null);
  const [agree, setAgree] = useState(false);
  const [ver, setVer] = useState(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [done, setDone] = useState(null);
  useEffect(() => {
    foreignOptions(authHeader).then(setO).catch((e) => setErr(e?.message || "Couldn't load the form"));
  }, [authHeader]);
  if (!o) return <Card><ActivityIndicator color={brand.tealDeep} />{err ? <Err text={err} /> : null}</Card>;
  const held = (c, k) => o.held.some((h) => h.currency === c && h.type === k);
  const ready = kind && ccy && purpose && source && monthly && agree;
  const start = async () => {
    setBusy(true); setErr("");
    try {
      setVer(await foreignStart(authHeader, { account_type: kind, currency: ccy, purpose, source_of_funds: source, expected_monthly: monthly, declaration: agree }));
    } catch (e) { setErr(e?.message || "Couldn't start"); } finally { setBusy(false); }
  };
  const finish = async () => {
    setBusy(true); setErr("");
    try {
      setDone(await foreignComplete(authHeader, { verification_id: ver.verification_id, code }));
    } catch (e) { setErr(e?.message || "That code didn't work"); } finally { setBusy(false); }
  };
  if (done) {
    return (
      <Card style={{ alignItems: "center" }}>
        <View style={s.okBadge}><Ionicons name="checkmark" size={28} color="#FFFFFF" /></View>
        <Text style={[s.cardTitle, { marginTop: 10 }]}>{done.name} is open</Text>
        <Text style={s.small}>Account number {done.account_id}</Text>
        <Text style={[s.note, { textAlign: "center" }]}>
          {done.type === "FCA"
            ? "Give the sender abroad your account number. Only money from abroad can be paid into this account."
            : "Buy currency into it below from your cedi account, or pay in foreign cash at a branch."}
        </Text>
        <GlowButton label="Done" style={{ marginTop: 14, alignSelf: "stretch" }} onPress={() => onDone(done)} />
      </Card>
    );
  }
  if (ver) {
    return (
      <Card>
        <Text style={s.cardTitle}>Confirm it's you</Text>
        <Text style={s.small}>Enter the 6-digit code we sent to the phone number we hold for you.</Text>
        <TextInput style={[s.input, { marginTop: 12 }]} value={code} keyboardType="number-pad" maxLength={6}
          textContentType="oneTimeCode" onChangeText={(t) => setCode(digits(t, 6))} placeholder="6-digit code" placeholderTextColor="#9BB3B1" />
        <GlowButton label="Open account" style={{ marginTop: 14 }} disabled={code.length !== 6} busy={busy} onPress={finish} />
        <Err text={err} />
      </Card>
    );
  }
  return (
    <>
      <Card>
        <Text style={s.cardTitle}>Which account do you need?</Text>
        {o.types.map((t) => (
          <Pressable key={t.key} onPress={() => { setKind(t.key); setSource(null); }} style={[s.typeCard, kind === t.key && s.typeOn]}>
            <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
              <Ionicons name={kind === t.key ? "radio-button-on" : "radio-button-off"} size={20} color={brand.tealDeep} />
              <Text style={s.bold}>{t.label}</Text>
            </View>
            <Text style={[s.small, { marginTop: 4 }]}>{t.summary}</Text>
            {t.rules.map((r) => <Text key={r} style={s.rule}>• {r}</Text>)}
          </Pressable>
        ))}
      </Card>
      {kind ? (
        <Card>
          <Text style={s.label}>Currency</Text>
          <View style={s.chips}>
            {o.currencies.map((c) => (
              <Chip key={c} label={held(c, kind) ? `${c} · open` : c} on={ccy === c} onPress={() => !held(c, kind) && setCcy(c)} />
            ))}
          </View>
          <Pick label="Main reason for the account" value={purpose} options={o.purposes.map((x) => ({ key: x, label: x }))} onChange={setPurpose} />
          <Pick label="Where the money will come from" value={source} options={(o.sources[kind] || []).map((x) => ({ key: x, label: x }))} onChange={setSource} />
          <Pick label={`Expected each month${ccy ? ` (${ccy})` : ""}`} value={monthly} options={o.monthly_bands.map((x) => ({ key: x, label: x }))} onChange={setMonthly} />
          <Pressable style={s.agreeRow} onPress={() => setAgree(!agree)}>
            <View style={[s.check, agree && s.checkOn]}>{agree ? <Ionicons name="checkmark" size={15} color="#FFFFFF" /> : null}</View>
            <Text style={s.agreeText}>
              I confirm this information is true, the money will come from the source above, and I accept the
              {kind === "FCA" ? " FCA" : " FEA"} terms and the Bank of Ghana foreign exchange rules.
            </Text>
          </Pressable>
          <GlowButton label="Continue" style={{ marginTop: 14 }} disabled={!ready} busy={busy} onPress={start} />
          <Err text={err} />
        </Card>
      ) : null}
      <Pressable onPress={onCancel} style={{ alignItems: "center", padding: 8 }}><Text style={s.linkText}>Cancel</Text></Pressable>
    </>
  );
}

function ForexSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reload] = useAccounts(authHeader, visible);
  const [rates, setRates] = useState(null);
  const [mode, setMode] = useState("main");
  const [from, setFrom] = useState(null);
  const [to, setTo] = useState(null);
  const [amount, setAmount] = useState("");
  const [quote, setQuote] = useState(null);
  const [qErr, setQErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  useEffect(() => {
    if (visible) { getFxRates(authHeader).then(setRates).catch(() => {}); setMode("main"); setOk(""); setErr(""); }
  }, [visible, authHeader]);
  const src = accounts.find((a) => a.account_id === from);
  // Only destinations the money may legally go to: never cedis (or FEA money) into an FCA.
  const targets = accounts.filter((a) => a.account_id !== from && src && a.currency !== src.currency
    && !(fxKind(a) === "fca" && ["local", "fea"].includes(fxKind(src))));
  useEffect(() => {
    if (to && !targets.some((a) => a.account_id === to)) setTo(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [from, accounts.length]);
  useEffect(() => {
    setQuote(null); setQErr("");
    if (!from || !to || !(Number(amount) > 0)) return undefined;
    const t = setTimeout(() => {
      quoteFx(authHeader, { from_account_id: from, to_account_id: to, amount: Number(amount) })
        .then(setQuote).catch((e) => setQErr(e?.message || ""));
    }, 300);
    return () => clearTimeout(t);
  }, [from, to, amount, authHeader]);

  const foreign = accounts.filter((a) => a.currency !== "GHS");
  const convert = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await convertFx(authHeader, { from_account_id: from, to_account_id: to, amount: Number(amount) });
      setOk(`Done — ${quote?.to_currency} ${Number(r.converted).toLocaleString(undefined, { minimumFractionDigits: 2 })} is in your account.`);
      setAmount("");
      reload();
    } catch (e) {
      setErr(e?.message || "That didn't go through");
    } finally {
      setBusy(false);
    }
  };

  if (mode === "open") {
    return (
      <Sheet visible={visible} title="Open a foreign account" onClose={() => setMode("main")}>
        <OpenForeign authHeader={authHeader} onCancel={() => setMode("main")}
          onDone={(d) => { reload(); setMode("main"); setOk(`${d.name} (${d.account_id}) is open.`); }} />
      </Sheet>
    );
  }

  return (
    <Sheet visible={visible} title="Foreign currency" onClose={onClose}>
      <Card>
        <Text style={s.cardTitle}>Today's rates (GHS)</Text>
        <View style={s.rateHead}><Text style={s.rateK}>Currency</Text><Text style={s.rateV}>We buy</Text><Text style={s.rateV}>We sell</Text></View>
        {(rates?.rates || []).map((r) => (
          <View key={r.currency} style={s.rateRow}>
            <Text style={[s.rateK, s.bold]}>{r.currency}</Text>
            <Text style={s.rateV}>{r.bank_buys.toFixed(2)}</Text>
            <Text style={s.rateV}>{r.bank_sells.toFixed(2)}</Text>
          </View>
        ))}
        <Text style={s.note}>"We sell" is what you pay per unit when you buy currency; "we buy" is what you get when you sell it.</Text>
      </Card>

      <Card>
        <Text style={s.cardTitle}>Your foreign accounts</Text>
        {foreign.length === 0 ? <Text style={s.muted}>You don't have one yet.</Text> : foreign.map((a) => (
          <View key={a.account_id} style={s.kv}>
            <View style={{ flex: 1 }}>
              <Text style={s.bold}>{a.currency} · {fxKind(a).toUpperCase()}</Text>
              <Text style={s.small}>{a.name || a.product_name} · ••{String(a.account_id).slice(-4)}</Text>
            </View>
            <Text style={s.v}>{money(a.balance, a.currency)}</Text>
          </View>
        ))}
        <GlowButton tone="light" icon="add-circle-outline" label="Open a foreign account" style={{ marginTop: 12 }} onPress={() => setMode("open")} />
      </Card>

      <Card>
        <Text style={s.cardTitle}>Buy or sell foreign currency</Text>
        <Text style={s.small}>
          Exchange money between your own accounts at today's rate — for example, buy US dollars with cedis into your
          USD FEA, or sell dollars back into cedis. Money never leaves your accounts.
        </Text>
        <AccountPick label="Pay from" accounts={accounts} value={from} onChange={(v) => { setFrom(v); setTo(null); }} />
        <View style={{ height: 10 }} />
        {src ? (
          targets.length ? (
            <AccountPick label="Receive into" accounts={targets} value={to} onChange={setTo} />
          ) : (
            <Text style={s.err}>
              {fxKind(src) === "fca" ? "Open another currency account to exchange into." : "You need a Foreign Exchange Account (FEA) to buy currency with cedis — open one above."}
            </Text>
          )
        ) : null}
        <TextInput style={[s.input, { marginTop: 12 }]} value={amount} keyboardType="decimal-pad"
          onChangeText={(t) => setAmount(formatAmount(t))} placeholder={`Amount${src ? ` in ${src.currency}` : ""}`} placeholderTextColor="#9BB3B1" />
        {quote ? (
          <View style={s.quoteBox}>
            <View style={s.kv}><Text style={s.k}>You pay</Text><Text style={s.v}>{money(Number(amount), quote.from_currency)}</Text></View>
            <View style={s.kv}><Text style={s.k}>You get</Text><Text style={[s.v, { color: brand.tealDeep }]}>{money(quote.converted, quote.to_currency)}</Text></View>
            <View style={s.kv}><Text style={s.k}>Rate</Text><Text style={s.v}>{quote.rate}</Text></View>
          </View>
        ) : qErr ? <Text style={s.err}>{qErr}</Text> : null}
        <GlowButton label="Confirm exchange" style={{ marginTop: 14 }} disabled={!quote} busy={busy} onPress={convert} />
      </Card>
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Save & invest ───────────────────────────────────────────────────────────────────────────

function InvestSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reload] = useAccounts(authHeader, visible);
  const [cat, setCat] = useState(null);
  const [mine, setMine] = useState([]);
  const [pick, setPick] = useState(null);
  const [term, setTerm] = useState(null);
  const [amount, setAmount] = useState("");
  const [from, setFrom] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  const load = useCallback(() => {
    getInvestmentProducts(authHeader).then(setCat).catch(() => {});
    getInvestments(authHeader).then((d) => setMine(d.investments || [])).catch(() => {});
  }, [authHeader]);
  useEffect(() => {
    if (visible) load();
  }, [visible, load]);
  useEffect(() => {
    if (!from && accounts[0]) setFrom(accounts.find((a) => a.currency === "GHS")?.account_id);
  }, [accounts, from]);

  const product = cat?.products?.find((p) => p.key === pick);
  const rate = product?.terms.find((t) => t.days === term)?.rate_pct ?? product?.terms[0]?.rate_pct;
  const days = term ?? product?.terms[0]?.days ?? 365;
  const est = Number(amount) > 0 && rate ? (Number(amount) * rate / 100 * days) / 365 : 0;

  const invest = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await openInvestment(authHeader, { product_key: pick, from_account_id: from, amount: Number(amount), term_days: term });
      setOk(`${r.name} opened at ${r.rate_pct}% a year.`);
      setPick(null); setAmount("");
      load(); reload();
    } catch (e) {
      setErr(e?.message || "That didn't go through");
    } finally {
      setBusy(false);
    }
  };
  const withdraw = async (inv) => {
    setErr(""); setOk("");
    try {
      const r = await withdrawInvestment(authHeader, inv.investment_id);
      setOk(r.message || `GHS ${Number(r.paid).toLocaleString()} paid back to your account.`);
      load(); reload();
    } catch (e) {
      setErr(e?.message || "Could not withdraw");
    }
  };

  return (
    <Sheet visible={visible} title="Save & invest" onClose={onClose}>
      {mine.length ? (
        <Card>
          <Text style={s.cardTitle}>Your investments</Text>
          {mine.map((i) => (
            <View key={i.investment_id} style={s.invRow}>
              <View style={{ flex: 1 }}>
                <Text style={s.bold}>{i.name}</Text>
                <Text style={s.small}>
                  {money(i.principal, i.currency)} at {i.rate_pct}% · interest so far {money(i.interest_to_date, i.currency)}
                  {i.matures_at ? ` · matures ${i.matures_at.slice(0, 10)}` : ""}
                  {i.notice_until ? ` · available ${i.notice_until.slice(0, 10)}` : ""}
                </Text>
              </View>
              <Pressable onPress={() => withdraw(i)} style={s.smallBtn}><Text style={s.smallBtnText}>Withdraw</Text></Pressable>
            </View>
          ))}
        </Card>
      ) : null}
      {(cat?.products || []).map((p) => (
        <Pressable key={p.key} onPress={() => { setPick(p.key); setTerm(p.terms[0]?.days ?? null); }}
          style={[s.card, pick === p.key && s.cardOn]}>
          <View style={s.rowCenter}>
            <IconTile icon="trending-up-outline" size={44} />
            <View style={{ flex: 1, marginLeft: 12 }}>
              <Text style={s.bold}>{p.name}</Text>
              <Text style={s.small}>{p.summary}</Text>
              <Text style={s.small}>From GHS {p.minimum.toLocaleString()} · up to {Math.max(...p.terms.map((t) => t.rate_pct))}% a year</Text>
            </View>
          </View>
          {pick === p.key ? (
            <View style={{ marginTop: 12 }}>
              {p.terms.length > 1 || p.terms[0]?.days ? (
                <View style={s.chips}>
                  {p.terms.map((t) => <Chip key={String(t.days)} label={`${t.days} days · ${t.rate_pct}%`} on={term === t.days} onPress={() => setTerm(t.days)} />)}
                </View>
              ) : null}
              <TextInput style={[s.input, { marginTop: 10 }]} value={amount} keyboardType="decimal-pad"
                onChangeText={(t) => setAmount(formatAmount(t))} placeholder={`Amount (min GHS ${p.minimum.toLocaleString()})`} placeholderTextColor="#9BB3B1" />
              {est ? <Text style={s.quote}>Estimated interest over {days} days: {money(est, "GHS")}</Text> : null}
              <View style={{ height: 10 }} />
              <AccountPick label="From" accounts={accounts} value={from} onChange={setFrom} filter={(a) => a.currency === "GHS"} />
              <GlowButton label="Invest" style={{ marginTop: 12 }} disabled={!(Number(amount) > 0) || !from} busy={busy} onPress={invest} />
            </View>
          ) : null}
        </Pressable>
      ))}
      <Text style={s.note}>{cat?.treasury_bills} {cat?.note}</Text>
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Loans ───────────────────────────────────────────────────────────────────────────────────

function LoansSheet({ visible, onClose }) {
  const { user } = useAuth();
  const { apiKey } = useApiKey();
  const careToken = user?.careToken;
  const [products, setProducts] = useState([]);
  const [apps, setApps] = useState([]);
  const [pick, setPick] = useState(null);
  const [amount, setAmount] = useState("10000");
  const [term, setTerm] = useState(24);
  const [quote, setQuote] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  const load = useCallback(() => {
    getLoanProducts(apiKey, careToken).then((d) => setProducts(d.products || [])).catch((e) => setErr(e?.message || ""));
    getLoanApplications(apiKey, careToken).then((d) => setApps(d.applications || [])).catch(() => {});
  }, [apiKey, careToken]);
  useEffect(() => {
    if (visible) load();
  }, [visible, load]);

  // Save and resume: an unfinished application is kept on this phone and restored next time.
  const [restored, setRestored] = useState(false);
  useEffect(() => {
    if (!visible) return;
    SecureStore.getItemAsync("fnb_loan_draft").then((v) => {
      if (!v) return;
      const d = JSON.parse(v);
      setPick(d.pick); setAmount(d.amount); setTerm(d.term); setRestored(true);
    }).catch(() => {});
  }, [visible]);
  useEffect(() => {
    if (!visible) return;
    if (pick) SecureStore.setItemAsync("fnb_loan_draft", JSON.stringify({ pick, amount, term })).catch(() => {});
  }, [visible, pick, amount, term]);

  const product = products.find((p) => p.product_key === pick);
  const terms = useMemo(() => {
    if (!product) return [];
    const all = [6, 12, 24, 36, 48, 60, 120, 180, 240];
    return all.filter((t) => t >= (product.min_term_months || 1) && t <= (product.max_term_months || 360));
  }, [product]);

  useEffect(() => {
    setQuote(null);
    if (!pick || !(Number(amount) > 0)) return undefined;
    const t = setTimeout(() => {
      quoteLoan(apiKey, careToken, { product_key: pick, amount: Number(amount), term_months: term })
        .then(setQuote).catch((e) => setErr(e?.message || ""));
    }, 350);
    return () => clearTimeout(t);
  }, [pick, amount, term, apiKey, careToken]);

  const apply = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await applyLoan(apiKey, careToken, { product_key: pick, amount: Number(amount), term_months: term });
      setOk(`Application ${r.reference} submitted. Our credit team will contact you.`);
      setPick(null);
      setRestored(false);
      SecureStore.deleteItemAsync("fnb_loan_draft").catch(() => {});
      load();
    } catch (e) {
      setErr(e?.message || "Could not apply");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet visible={visible} title="Loans" onClose={onClose}>
      {restored && pick ? (
        <Card style={{ backgroundColor: "#E6F6F4" }}>
          <Text style={s.bold}>Continuing your saved application</Text>
          <Pressable onPress={() => { setPick(null); setRestored(false); SecureStore.deleteItemAsync("fnb_loan_draft").catch(() => {}); }}>
            <Text style={[s.small, { color: "#B3392E", fontWeight: "700" }]}>Discard it and start again</Text>
          </Pressable>
        </Card>
      ) : null}
      {apps.length ? (
        <Card>
          <Text style={s.cardTitle}>Your applications</Text>
          {apps.map((a) => (
            <View key={a.reference} style={s.kv}>
              <Text style={s.k}>{a.product_name} · {money(a.amount, a.currency || "GHS")}</Text>
              <Text style={s.v}>{String(a.status).replace(/_/g, " ").toLowerCase()}</Text>
            </View>
          ))}
        </Card>
      ) : null}
      {products.map((p) => (
        <Pressable key={p.product_key} onPress={() => { setPick(p.product_key); setTerm(Math.min(24, p.max_term_months || 24)); }}
          style={[s.card, pick === p.product_key && s.cardOn]}>
          <View style={s.rowCenter}>
            <IconTile icon={p.product_key.includes("HOME") ? "home-outline" : "cash-outline"} size={44} />
            <View style={{ flex: 1, marginLeft: 12 }}>
              <Text style={s.bold}>{p.name}</Text>
              <Text style={s.small}>{p.summary}</Text>
              <Text style={s.small}>
                {money(p.min_amount, p.currency)} – {money(p.max_amount, p.currency)}{p.annual_rate_pct ? ` · from ${p.annual_rate_pct}% a year` : ""}
              </Text>
            </View>
          </View>
          {pick === p.product_key ? (
            <View style={{ marginTop: 12 }}>
              <Text style={s.label}>How much?</Text>
              <TextInput style={s.input} value={amount} keyboardType="decimal-pad"
                onChangeText={(t) => setAmount(formatAmount(t))} />
              <Text style={[s.label, { marginTop: 10 }]}>Over how long?</Text>
              <View style={s.chips}>
                {terms.map((t) => <Chip key={t} label={t >= 24 && t % 12 === 0 ? `${t / 12} yrs` : `${t} mths`} on={term === t} onPress={() => setTerm(t)} />)}
              </View>
              {quote ? (
                <View style={s.quoteBox}>
                  <Text style={s.quoteBig}>{quote.monthly != null ? `${money(quote.monthly, p.currency)} a month` : "Rate confirmed on application"}</Text>
                  {quote.total_interest != null ? <Text style={s.small}>Interest over the term: {money(quote.total_interest, p.currency)}</Text> : null}
                  {quote.failed?.length ? <Text style={s.err}>{quote.failed.join(" ")}</Text> : null}
                  {quote.unchecked?.length ? <Text style={s.small}>The bank will also check: {quote.unchecked.join("; ")}</Text> : null}
                </View>
              ) : null}
              <GlowButton label="Apply" style={{ marginTop: 12 }} disabled={!quote || quote.failed?.length > 0} busy={busy} onPress={apply} />
            </View>
          ) : null}
        </Pressable>
      ))}
      <Text style={s.note}>Applying is a request, not a decision — First National Bank's credit team decides and will contact you. Auto loans are available to Private Clients through their Private Banker.</Text>
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Letters ─────────────────────────────────────────────────────────────────────────────────

function LettersSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reload] = useAccounts(authHeader, visible);
  const [data, setData] = useState(null);
  const [kind, setKind] = useState("confirmation");
  const [account, setAccount] = useState(null);
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const load = useCallback(() => getLetters(authHeader).then(setData).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (visible) load();
  }, [visible, load]);
  useEffect(() => {
    if (!account && accounts[0]) setAccount(accounts[0].account_id);
  }, [accounts, account]);
  const type = data?.types?.find((t) => t.kind === kind);

  const submit = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await requestLetter(authHeader, { kind, account_id: account, addressed_to: to });
      setOk(r.status === "READY" ? "Your letter is ready — download it below." : "Requested. Your branch will have it ready in 2 working days.");
      load(); reload();
    } catch (e) {
      setErr(e?.message || "Could not request it");
    } finally {
      setBusy(false);
    }
  };
  const download = async (id) => {
    try {
      const uri = await downloadLetter(authHeader, id);
      await Share.share({ url: uri });
    } catch (e) {
      setErr(e?.message || "Could not download it");
    }
  };

  return (
    <Sheet visible={visible} title="Letters" onClose={onClose}>
      <Card>
        {(data?.types || []).map((t) => (
          <Pressable key={t.kind} onPress={() => setKind(t.kind)} style={[s.opt, kind === t.kind && s.optOn]}>
            <View style={{ flex: 1 }}>
              <Text style={s.optTitle}>{t.name}</Text>
              <Text style={s.small}>{t.instant ? "Download straight away" : "Prepared by your branch in 2 working days"}</Text>
            </View>
            <Text style={s.optRight}>{money(t.fee, "GHS")}</Text>
          </Pressable>
        ))}
      </Card>
      <Card>
        <AccountPick label="For account" accounts={accounts} value={account} onChange={setAccount} />
        <Text style={[s.label, { marginTop: 12 }]}>Addressed to (optional)</Text>
        <TextInput style={s.input} value={to} onChangeText={setTo} placeholder="e.g. Embassy, auditor, landlord" placeholderTextColor="#9BB3B1" />
        <GlowButton label={type ? `Request · ${money(type.fee, "GHS")}` : "Request"} style={{ marginTop: 12 }} disabled={!account} busy={busy} onPress={submit} />
      </Card>
      {data?.requests?.length ? (
        <Card>
          <Text style={s.cardTitle}>Your letters</Text>
          {data.requests.map((r) => (
            <View key={r.letter_id} style={s.invRow}>
              <View style={{ flex: 1 }}>
                <Text style={s.bold}>{r.name}</Text>
                <Text style={s.small}>{r.created_at.slice(0, 10)} · {r.status === "READY" ? "ready" : "with your branch"}</Text>
              </View>
              {r.status === "READY" ? (
                <Pressable onPress={() => download(r.letter_id)} style={s.smallBtn}><Text style={s.smallBtnText}>Download</Text></Pressable>
              ) : null}
            </View>
          ))}
        </Card>
      ) : null}
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Branches, ATMs & agents ─────────────────────────────────────────────────────────────────

function FinderSheet({ visible, onClose }) {
  const { user } = useAuth();
  const { apiKey } = useApiKey();
  const [kind, setKind] = useState(null);
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [where, setWhere] = useState(null);

  useEffect(() => {
    if (!visible) return;
    (async () => {
      try {
        const Location = require("expo-location");
        const perm = await Location.requestForegroundPermissionsAsync();
        if (perm.status === "granted") {
          const p = await Location.getCurrentPositionAsync({});
          setWhere({ lat: p.coords.latitude, lon: p.coords.longitude });
          return;
        }
      } catch {
        /* fall through to an unsorted list */
      }
      setWhere({});
    })();
  }, [visible]);

  useEffect(() => {
    if (!visible || !where) return;
    setBusy(true);
    setErr("");
    findLocations(apiKey, user?.careToken, { kind, lat: where.lat, lon: where.lon })
      .then((d) => setRows(d.locations || []))
      .catch((e) => setErr(e?.message || "Could not load locations"))
      .finally(() => setBusy(false));
  }, [visible, where, kind, apiKey, user?.careToken]);

  const directions = (r) => {
    if (r.latitude == null) return;
    const url = Platform.OS === "ios"
      ? `http://maps.apple.com/?daddr=${r.latitude},${r.longitude}`
      : `https://www.google.com/maps/dir/?api=1&destination=${r.latitude},${r.longitude}`;
    Linking.openURL(url).catch(() => {});
  };

  return (
    <Sheet visible={visible} title="Find us" onClose={onClose}>
      <View style={[s.chips, { marginBottom: 12 }]}>
        {[[null, "All"], ["branch", "Branches"], ["atm", "ATMs"], ["agent", "Agents"]].map(([k, l]) => (
          <Chip key={l} label={l} on={kind === k} onPress={() => setKind(k)} />
        ))}
      </View>
      {busy ? <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 30 }} /> : null}
      {!busy && rows.length === 0 ? <Text style={s.muted}>Nothing found nearby.</Text> : null}
      {rows.map((r) => (
        <View key={r.id} style={s.card}>
          <View style={s.rowCenter}>
            <IconTile icon={r.kind === "atm" ? "cash-outline" : r.kind === "agent" ? "storefront-outline" : "business-outline"} size={44} />
            <View style={{ flex: 1, marginLeft: 12 }}>
              <Text style={s.bold}>{r.name}</Text>
              <Text style={s.small}>{[r.address, r.city].filter(Boolean).join(", ")}</Text>
              <Text style={s.small}>
                {r.distance_km != null ? `${r.distance_km} km away · ` : ""}{r.is_24h ? "Open 24 hours" : r.opening_hours || ""}
              </Text>
            </View>
          </View>
          <View style={[s.chips, { marginTop: 10 }]}>
            {r.latitude != null ? <Chip label="Directions" onPress={() => directions(r)} /> : null}
            {r.phone ? <Chip label="Call" onPress={() => Linking.openURL(`tel:${r.phone}`)} /> : null}
          </View>
        </View>
      ))}
      <Text style={s.note}>Cash in and out also at Agency Plus partners. Call centre: 0800 770 522.</Text>
      <Err text={err} />
    </Sheet>
  );
}

// ── Spending insights ───────────────────────────────────────────────────────────────────────

function monthKey(offset) {
  const d = new Date();
  d.setDate(1);
  d.setMonth(d.getMonth() - offset);
  return { key: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`,
    label: d.toLocaleDateString([], { month: "short", year: "numeric" }) };
}

export function InsightsSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [month, setMonth] = useState(monthKey(0).key);
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!visible) return;
    setD(null);
    getSpending(authHeader, month).then(setD).catch((e) => setErr(e?.message || ""));
  }, [visible, month, authHeader]);
  const max = Math.max(1, ...(d?.categories || []).map((c) => c.amount));
  return (
    <Sheet visible={visible} title="Spending insights" onClose={onClose}>
      <View style={[s.chips, { marginBottom: 12 }]}>
        {[0, 1, 2].map((o) => { const mk = monthKey(o); return <Chip key={mk.key} label={mk.label} on={month === mk.key} onPress={() => setMonth(mk.key)} />; })}
      </View>
      {!d ? <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 30 }} /> : (
        <>
          <View style={s.statRow}>
            <View style={[s.stat, { backgroundColor: "#FDEBDD" }]}>
              <Text style={s.statLabel}>Spent</Text>
              <Text style={s.statValue}>{money(d.spent, d.currency)}</Text>
            </View>
            <View style={[s.stat, { backgroundColor: "#DDF4F2" }]}>
              <Text style={s.statLabel}>Received</Text>
              <Text style={s.statValue}>{money(d.received, d.currency)}</Text>
            </View>
          </View>
          {d.change_pct != null ? (
            <Text style={s.quote}>
              {d.change_pct > 0 ? `${d.change_pct}% more` : `${Math.abs(d.change_pct)}% less`} than {d.previous.month}
            </Text>
          ) : null}
          <Card style={{ marginTop: 12 }}>
            <Text style={s.cardTitle}>Where it went</Text>
            {(d.categories || []).length === 0 ? <Text style={s.muted}>No spending this month.</Text> : d.categories.map((c) => (
              <View key={c.name} style={{ marginVertical: 7 }}>
                <View style={s.kv}><Text style={s.k}>{c.name}</Text><Text style={s.v}>{money(c.amount, d.currency)} · {c.share}%</Text></View>
                <View style={s.barTrack}><View style={[s.barFill, { width: `${(c.amount / max) * 100}%` }]} /></View>
              </View>
            ))}
          </Card>
          <Text style={s.note}>Transfers between your own accounts, savings and currency exchanges are not counted as spending.</Text>
        </>
      )}
      <Err text={err} />
    </Sheet>
  );
}

// ── Cash rewards ────────────────────────────────────────────────────────────────────────────

function RewardsSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [d, setD] = useState(null);
  useEffect(() => {
    if (visible) getRewards(authHeader).then(setD).catch(() => {});
  }, [visible, authHeader]);
  return (
    <Sheet visible={visible} title="Cash rewards" onClose={onClose}>
      {!d ? <ActivityIndicator color={brand.tealDeep} style={{ marginTop: 30 }} /> : (
        <>
          <View style={[s.stat, { backgroundColor: "#DDF4F2", marginBottom: 12 }]}>
            <Text style={s.statLabel}>Earned this month · {d.tier}</Text>
            <Text style={[s.statValue, { fontSize: 30 }]}>{money(d.earned, "GHS")}</Text>
            <Text style={s.small}>{d.rate_pct}% back on {money(d.card_spend, "GHS")} of card purchases</Text>
          </View>
          <Card>
            <Text style={s.cardTitle}>Earn 1% instead of 0.3%</Text>
            <Text style={s.small}>Deposits this month: {money(d.deposits, "GHS")} of {money(d.threshold, "GHS")}</Text>
            <View style={[s.barTrack, { marginTop: 10 }]}>
              <View style={[s.barFill, { width: `${Math.min(100, (d.deposits / d.threshold) * 100)}%` }]} />
            </View>
            <Text style={[s.small, { marginTop: 10 }]}>
              {d.to_next_rate > 0 ? `Deposit ${money(d.to_next_rate, "GHS")} more this month to earn 1%.` : "You're earning the top rate this month."}
            </Text>
          </Card>
          <Text style={s.note}>{d.how}</Text>
        </>
      )}
    </Sheet>
  );
}

// ── Insurance ───────────────────────────────────────────────────────────────────────────────

function InsuranceSheet({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [d, setD] = useState(null);
  const [ok, setOk] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    if (visible) { setOk(""); getInsurance(authHeader).then(setD).catch(() => {}); }
  }, [visible, authHeader]);
  const ask = async (p) => {
    setErr(""); setOk("");
    try {
      const r = await createServiceRequest(authHeader, { kind: "insurance", description: `Quote for ${p.name}` });
      setOk(`Request ${r.reference} sent — an adviser will call you about ${p.name.toLowerCase()}.`);
    } catch (e) {
      setErr(e?.message || "Could not send");
    }
  };
  const icons = { travel: "airplane-outline", home: "home-outline", motor: "car-outline", credit_life: "shield-outline" };
  return (
    <Sheet visible={visible} title="Insurance" onClose={onClose}>
      {(d?.products || []).map((p) => (
        <Card key={p.key}>
          <View style={s.rowCenter}>
            <IconTile icon={icons[p.key] || "shield-outline"} size={44} />
            <View style={{ flex: 1, marginLeft: 12 }}>
              <Text style={s.bold}>{p.name}</Text>
              <Text style={s.small}>{p.summary}</Text>
            </View>
          </View>
          <View style={[s.chips, { marginTop: 10 }]}><Chip label="Request a call back" onPress={() => ask(p)} /></View>
        </Card>
      ))}
      <Text style={s.note}>{d?.note}</Text>
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── Help, disputes & service requests ───────────────────────────────────────────────────────

export function HelpSheet({ visible, onClose, transactionId }) {
  const { authHeader } = useAuth();
  const [d, setD] = useState(null);
  const [kind, setKind] = useState(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const load = useCallback(() => getServiceRequests(authHeader).then(setD).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (visible) { setOk(""); setErr(""); setText(""); setKind(transactionId ? "failed" : null); load(); }
  }, [visible, load, transactionId]);
  const kinds = (d?.kinds || []).filter((k) => (transactionId ? k.needs_transaction : !k.needs_transaction || false));
  const submit = async () => {
    setBusy(true); setErr(""); setOk("");
    try {
      const r = await createServiceRequest(authHeader, { kind, transaction_id: transactionId || null, description: text });
      setOk(r.fraud_reported
        ? `${r.reference}: our fraud team has it. Payments from your account are locked until we confirm it's you.`
        : `${r.reference}: received. Track it below.`);
      setKind(null); setText("");
      load();
    } catch (e) {
      setErr(e?.message || "Could not send");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Sheet visible={visible} title={transactionId ? "Report a problem" : "Help & requests"} onClose={onClose}>
      {transactionId ? <Text style={s.small}>About transaction {transactionId}</Text> : null}
      <Card style={{ marginTop: 8 }}>
        <Text style={s.cardTitle}>{transactionId ? "What went wrong?" : "How can we help?"}</Text>
        {kinds.map((k) => (
          <Pressable key={k.kind} onPress={() => setKind(k.kind)} style={[s.opt, kind === k.kind && s.optOn]}>
            <Text style={s.optTitle}>{k.title}</Text>
          </Pressable>
        ))}
        {kind === "unauthorised" ? (
          <Text style={[s.err, { marginTop: 10 }]}>
            We'll lock payments from your account straight away to protect you, and call you to confirm.
          </Text>
        ) : null}
        <TextInput style={[s.input, { marginTop: 12, minHeight: 90, textAlignVertical: "top" }]} multiline value={text}
          onChangeText={setText} placeholder="Tell us more (optional)" placeholderTextColor="#9BB3B1" />
        <GlowButton label="Send" style={{ marginTop: 12 }} disabled={!kind} busy={busy} onPress={submit} />
      </Card>
      {!transactionId && d?.requests?.length ? (
        <Card>
          <Text style={s.cardTitle}>Your requests</Text>
          {d.requests.map((r) => (
            <View key={r.request_id} style={{ paddingVertical: 10, borderTopWidth: 1, borderTopColor: "#EEF4F3" }}>
              <View style={s.kv}><Text style={s.bold}>{r.title}</Text><Text style={s.v}>{r.status.replace("_", " ").toLowerCase()}</Text></View>
              <Text style={s.small}>{r.reference} · {r.created_at.slice(0, 10)}</Text>
              {(r.updates || []).slice(-1).map((u, i) => <Text key={i} style={s.small}>{u.text}</Text>)}
            </View>
          ))}
        </Card>
      ) : null}
      <Text style={s.note}>Call us any time on 0800 770 522. For lost or stolen cards, block the card in Cards first.</Text>
      <Ok text={ok} /><Err text={err} />
    </Sheet>
  );
}

// ── The hub ─────────────────────────────────────────────────────────────────────────────────

const SERVICES = [
  ["momo", "wallet-outline", "Mobile money", "Link wallets, top up"],
  ["standing", "repeat-outline", "Standing orders", "Weekly or monthly payments"],
  ["vouchers", "cash-outline", "Cash without a card", "ATM and CashPlus vouchers"],
  ["cheques", "reader-outline", "Cheques", "Chequebook, stop a cheque"],
  ["statement", "document-text-outline", "Statement", "Any dates, as a PDF"],
  ["verify", "checkmark-done-outline", "Verify a document", "Check a statement is genuine"],
  ["airtime", "phone-portrait-outline", "Airtime/Bundle", "MTN, Telecel and AT"],
  ["forex", "globe-outline", "Foreign currency", "USD, GBP, EUR accounts and rates"],
  ["invest", "trending-up-outline", "Save & invest", "Fixed and notice deposits"],
  ["loans", "cash-outline", "Loans", "Personal, home and overdraft"],
  ["finder", "location-outline", "Find us", "Branches, ATMs and agents"],
  ["insights", "pie-chart-outline", "Spending insights", "Where your money went"],
  ["rewards", "gift-outline", "Cash rewards", "Cash back on card purchases"],
  ["help", "help-buoy-outline", "Help & requests", "Disputes, complaints, call backs"],
];
const GROUPS = [
  ["Pay & move money", ["momo", "airtime", "standing", "vouchers"]],
  ["Save & grow", ["invest", "forex", "loans", "rewards"]],
  ["Manage", ["statement", "insights", "cheques", "verify"]],
  ["Help", ["help", "finder"]],
];
const SHORT = {
  momo: "MoMo", airtime: "Airtime/Data", standing: "Standing", vouchers: "Cardless",
  invest: "Invest", forex: "Forex", loans: "Loans", rewards: "Rewards", insights: "Insights",
  cheques: "Cheques", verify: "Verify", statement: "Statement", help: "Help", finder: "Branches",
};


export default function ServicesHub({ visible, onClose, initial, onOpen }) {
  const insets = useSafeAreaInsets();
  const [open, setOpen] = useState(null);
  // Opened straight into one service (a Home shortcut): only that service's screen is shown —
  // no hub underneath. Closing then dismisses exactly one screen. Dismissing two stacked
  // screens in the same moment is what turned the app black on iOS.
  const direct = !!initial;
  useEffect(() => {
    if (visible) setOpen(initial || null);
    else setOpen(null);
  }, [visible, initial]);
  const close = () => {
    if (direct) onClose();
    else setOpen(null);
  };
  const pick = (key) => {
    if (key === "help") {
      // Help & requests goes to the customer care assistant.
      onClose();
      setTimeout(() => careOpener.open?.(), 450);
      return;
    }
    // Close this panel first, then open the service on its own — never two stacked screens.
    if (onOpen) {
      onClose();
      setTimeout(() => onOpen(key), 420);
      return;
    }
    setOpen(key);
  };
  const on = (key) => visible && open === key;
  const hubTile = Math.floor((Dimensions.get("window").width - 32 - 3 * 10) / 4);
  const sheets = (
    <>
      <AirtimeFlow visible={on("airtime")} onClose={close} />
      <ForexSheet visible={on("forex")} onClose={close} />
      <InvestSheet visible={on("invest")} onClose={close} />
      <LoansSheet visible={on("loans")} onClose={close} />
      <FinderSheet visible={on("finder")} onClose={close} />
      <InsightsSheet visible={on("insights")} onClose={close} />
      <RewardsSheet visible={on("rewards")} onClose={close} />
      <WalletsFlow visible={on("momo")} onClose={close} />
      <StandingOrdersSheet visible={on("standing")} onClose={close} />
      <CashFlow visible={on("vouchers")} onClose={close} />
      <ChequesSheet visible={on("cheques")} onClose={close} />
      <VerifySheet visible={on("verify")} onClose={close} />
      <StatementSheet visible={on("statement")} onClose={close} />
    </>
  );
  if (direct) return sheets;
  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <View style={s.hubRoot}>
        <Pressable style={s.hubBackdrop} onPress={onClose}>
          <BlurView intensity={18} tint="dark" style={StyleSheet.absoluteFill} />
        </Pressable>
        <View style={[s.hubSheet, { paddingBottom: insets.bottom + 10 }]}>
          <GlassSheetBg radius={30} />
          <View style={s.hubHandle} />
          <View style={s.hubHead}>
            <View>
              <Text style={s.hubTitle}>All services</Text>
              <Text style={s.hubSub}>Everything First National Bank offers</Text>
            </View>
            <Pressable onPress={onClose} hitSlop={10} style={s.hubClose}>
              <Ionicons name="close" size={18} color={fx.ink} />
            </Pressable>
          </View>
          <ScrollView contentContainerStyle={{ paddingHorizontal: 16, paddingBottom: 16 }} showsVerticalScrollIndicator={false}>
            {GROUPS.map(([title, keys]) => (
              <View key={title} style={s.group}>
                <View style={s.groupHead}>
                  <View style={s.groupBar} />
                  <Text style={s.groupTitle}>{title}</Text>
                </View>
                <View style={s.groupCard}>
                  {keys.map((key) => (
                    <Pressable key={key} onPress={() => pick(key)} accessibilityLabel={SHORT[key]}
                      style={({ pressed }) => [s.chipCell, pressed && { opacity: 0.7, transform: [{ scale: 0.95 }] }]}>
                      <LinearGradient colors={["#19C2BE", "#00A9AC", "#007D77"]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={s.chipIcon}>
                        <View pointerEvents="none" style={s.chipShine} />
                        <Ionicons name={(SERVICES.find((x) => x[0] === key)?.[1] || "ellipse").replace("-outline", "")} size={22} color="#FFFFFF" />
                      </LinearGradient>
                      <Text style={s.chipLabel} numberOfLines={1} adjustsFontSizeToFit minimumFontScale={0.8}>{SHORT[key]}</Text>
                    </Pressable>
                  ))}
                </View>
              </View>
            ))}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

const s = StyleSheet.create({
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 10 },
  headTitle: { flex: 1, textAlign: "center", fontSize: 20, fontWeight: "700", color: fx.ink },
  card: {
    backgroundColor: "rgba(255,255,255,0.62)", borderRadius: 24, padding: 18, marginBottom: 14,
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: brand.tealDeep, shadowOpacity: 0.07, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 2,
  },
  cardOn: { borderColor: brand.teal, borderWidth: 1.5 },
  cardTitle: { fontSize: 15, fontWeight: "700", color: fx.ink, marginBottom: 8 },
  label: { fontSize: 14, fontWeight: "600", color: fx.inkSoft, marginBottom: 6 },
  input: {
    fontSize: 16, color: fx.ink, paddingVertical: 13, paddingHorizontal: 14, borderRadius: 14,
    backgroundColor: "rgba(255,255,255,0.8)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)",
  },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: {
    paddingHorizontal: 12, paddingVertical: 8, borderRadius: 12, backgroundColor: "#F1F7F6",
    borderWidth: 1, borderColor: "rgba(11,31,30,0.06)",
  },
  chipOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  chipText: { fontSize: 14, fontWeight: "600", color: fx.ink },
  chipTextOn: { color: "#FFFFFF" },
  opt: {
    flexDirection: "row", alignItems: "center", paddingVertical: 12, paddingHorizontal: 12, borderRadius: 14,
    marginTop: 8, backgroundColor: "#F7FBFA", borderWidth: 1.5, borderColor: "transparent",
  },
  optOn: { borderColor: brand.teal, backgroundColor: "#E6F6F4" },
  optTitle: { flex: 1, fontSize: 15, fontWeight: "600", color: fx.ink },
  optRight: { fontSize: 15, fontWeight: "700", color: brand.tealDeep },
  muted: { color: fx.inkSoft, fontSize: 14, marginTop: 8 },
  note: { fontSize: 12.5, color: fx.inkSoft, lineHeight: 18, marginTop: 4, marginBottom: 8 },
  err: { color: "#B3392E", fontSize: 14, marginTop: 8 },
  ok: { color: brand.tealDeep, fontSize: 14, fontWeight: "600", marginTop: 8 },
  bold: { fontSize: 15, fontWeight: "700", color: fx.ink },
  small: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2, lineHeight: 17 },
  rowCenter: { flexDirection: "row", alignItems: "center" },
  kv: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 8 },
  k: { fontSize: 14, color: fx.inkSoft, flex: 1 },
  v: { fontSize: 14, fontWeight: "700", color: fx.ink },
  rateHead: { flexDirection: "row", paddingVertical: 6, borderBottomWidth: 1, borderBottomColor: "#EEF4F3" },
  rateRow: { flexDirection: "row", paddingVertical: 9 },
  rateK: { flex: 1, fontSize: 14, color: fx.inkSoft },
  rateV: { width: 80, textAlign: "right", fontSize: 14, color: fx.ink },
  quote: { marginTop: 10, fontSize: 14, fontWeight: "600", color: brand.tealDeep },
  quoteBox: { marginTop: 12, padding: 12, borderRadius: 14, backgroundColor: "#E9F7F5" },
  quoteBig: { fontSize: 20, fontWeight: "800", color: fx.ink },
  invRow: { flexDirection: "row", alignItems: "center", paddingVertical: 10, gap: 10 },
  smallBtn: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 12, borderWidth: 1, borderColor: "rgba(0,125,119,0.35)" },
  smallBtnText: { fontSize: 13, fontWeight: "700", color: brand.tealDeep },
  statRow: { flexDirection: "row", gap: 10 },
  stat: { flex: 1, borderRadius: 18, padding: 14 },
  statLabel: { fontSize: 13, color: fx.inkSoft, fontWeight: "600" },
  statValue: { fontSize: 22, fontWeight: "800", color: fx.ink, marginTop: 4, letterSpacing: -0.3 },
  barTrack: { height: 8, borderRadius: 4, backgroundColor: "rgba(0,125,119,0.10)", overflow: "hidden", marginTop: 4 },
  barFill: { height: 8, borderRadius: 4, backgroundColor: brand.teal },
  grid: { flexDirection: "row", flexWrap: "wrap", justifyContent: "space-between", marginTop: 22 },
  tileCard: {
    width: "48%", backgroundColor: "rgba(255,255,255,0.62)", borderRadius: 22, padding: 16, marginBottom: 12,
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: brand.tealDeep, shadowOpacity: 0.07, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 2,
  },
  tileTitle: { fontSize: 15.5, fontWeight: "700", color: fx.ink, marginTop: 12 },
  tileSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 3, lineHeight: 17 },
  headBtn: {
    width: 40, height: 40, borderRadius: 20, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.75)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
  },
  pickBox: {
    flexDirection: "row", alignItems: "center", justifyContent: "space-between", paddingVertical: 14, paddingHorizontal: 14,
    borderRadius: 14, backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)",
  },
  pickText: { flex: 1, fontSize: 15.5, color: fx.ink, marginRight: 8 },
  typeCard: {
    marginTop: 10, padding: 14, borderRadius: 18, backgroundColor: "rgba(255,255,255,0.7)",
    borderWidth: 1.5, borderColor: "rgba(0,125,119,0.1)",
  },
  typeOn: { borderColor: brand.teal, backgroundColor: "rgba(230,246,245,0.9)" },
  rule: { fontSize: 12.5, color: fx.inkSoft, marginTop: 3, marginLeft: 28 },
  agreeRow: { flexDirection: "row", gap: 10, alignItems: "flex-start", marginTop: 16 },
  check: { width: 22, height: 22, borderRadius: 6, borderWidth: 1.5, borderColor: "rgba(0,125,119,0.4)", alignItems: "center", justifyContent: "center", backgroundColor: "#FFFFFF" },
  checkOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  agreeText: { flex: 1, fontSize: 13, color: fx.ink, lineHeight: 18 },
  quoteBox: { marginTop: 12, borderRadius: 16, paddingHorizontal: 14, backgroundColor: "rgba(230,246,245,0.75)" },
  okBadge: { width: 54, height: 54, borderRadius: 27, backgroundColor: brand.teal, alignItems: "center", justifyContent: "center" },
  linkText: { color: brand.tealDeep, fontWeight: "700", fontSize: 14.5 },
  hubRoot: { flex: 1, justifyContent: "flex-end" },
  hubBackdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.25)" },
  hubSheet: { maxHeight: "86%", borderTopLeftRadius: 30, borderTopRightRadius: 30, paddingTop: 10 },
  hubHandle: { alignSelf: "center", width: 42, height: 5, borderRadius: 3, backgroundColor: "rgba(0,125,119,0.25)", marginBottom: 8 },
  hubHead: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", paddingHorizontal: 20, paddingBottom: 4 },
  hubClose: {
    width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.1)",
  },
  hubTitle: { fontSize: 21, fontWeight: "700", color: "#10272A" },
  hubSub: { fontSize: 13, color: fx.inkSoft, marginTop: 2 },
  groupGlass: {
    borderRadius: 22, backgroundColor: "rgba(255,255,255,0.6)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
  },
  group: { marginTop: 12 },
  groupHead: { flexDirection: "row", alignItems: "center", marginBottom: 8 },
  groupBar: { width: 4, height: 18, borderRadius: 2, backgroundColor: brand.teal, marginRight: 10 },
  groupCard: {
    flexDirection: "row", flexWrap: "wrap", paddingVertical: 10, paddingHorizontal: 4, borderRadius: 22,
    backgroundColor: "rgba(255,255,255,0.7)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: "#00585A", shadowOpacity: 0.06, shadowRadius: 10, shadowOffset: { width: 0, height: 4 },
  },
  chipCell: { width: "25%", alignItems: "center", paddingVertical: 8 },
  chipIcon: {
    width: 50, height: 50, borderRadius: 25, alignItems: "center", justifyContent: "center", overflow: "hidden",
    shadowColor: "#00585A", shadowOpacity: 0.2, shadowRadius: 6, shadowOffset: { width: 0, height: 3 },
  },
  chipShine: { position: "absolute", top: 0, left: 0, right: 0, height: "50%", backgroundColor: "rgba(255,255,255,0.18)" },
  chipLabel: { marginTop: 7, fontSize: 12, fontWeight: "600", color: "#10272A", paddingHorizontal: 4 },
  groupTitle: { fontSize: 15.5, fontWeight: "700", color: "#10272A" },
  grid3: { flexDirection: "row", flexWrap: "wrap", paddingVertical: 6 },
  cell: { width: "33.33%", alignItems: "center", paddingVertical: 14, paddingHorizontal: 6, borderRadius: 18 },
  cellIcon: {
    width: 52, height: 52, borderRadius: 18, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(0,169,172,0.1)", borderWidth: 1, borderColor: "rgba(255,255,255,0.9)",
  },
  cellText: { marginTop: 8, fontSize: 12.5, fontWeight: "700", color: fx.ink, textAlign: "center" },
});
