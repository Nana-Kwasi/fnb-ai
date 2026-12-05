/**
 * The bank's everyday flows, on the real First National Bank process but with the busywork taken
 * out:
 *
 *   AirtimeFlow   For me / someone else → (network found from the number) → account →
 *                 category → product → confirm → processing → done → details
 *   CashFlow      From account → flexi amount (GHS 50–10,000, tens) → your cell number →
 *                 "You are about to" with terms → confirm → voucher
 *   WalletsFlow   Wallets by network → maintain (name, linked account) · add wallet → OTP
 *                 (masked number, resend, "not receiving it") → linked
 *
 * Every picker is a frosted bottom panel; every step is one glass card.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, Animated, Easing, Pressable, StyleSheet, Text, TextInput, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import { useAuth } from "../context/AuthContext";
import {
  buyPrepaid,
  cancelVoucher,
  confirmWallet,
  createVoucher,
  getAccounts,
  getPrepaidCatalogue,
  getVouchers,
  getWallets,
  linkWallet,
  momoTopUp,
  resendWalletCode,
  unlinkWallet,
  updateWallet,
} from "../api";
import { GlowButton, fx } from "../components/Fintech";
import GlassModal from "../components/GlassModal";
import { money } from "../components/Pickers";
import { brand } from "../theme";
import careOpener from "../careOpener";
import { Sheet } from "./Services4";
import { checkPhone, digits, formatAmount, formatPhone, localPhone } from "../validate";

const NET_STYLE = {
  MTN: { bg: "#FFCB05", fg: "#1A1A1A", label: "MTN Ghana" },
  TELECEL: { bg: "#E60000", fg: "#FFFFFF", label: "Telecel Ghana" },
  AT: { bg: "#0E5BAA", fg: "#FFFFFF", label: "AT Ghana" },
};
const PREFIX = {
  MTN: ["024", "054", "055", "059", "025", "053"],
  TELECEL: ["020", "050"],
  AT: ["026", "056", "027", "057"],
};
const networkOf = (p) => {
  const d = localPhone(p);
  return d.length === 10 ? Object.keys(PREFIX).find((k) => PREFIX[k].includes(d.slice(0, 3))) || null : null;
};

// ── Shared glass pieces ─────────────────────────────────────────────────────────────────────

function Card({ children, style }) {
  return <View style={[s.card, style]}>{children}</View>;
}
function Label({ children }) {
  return <Text style={s.label}>{children}</Text>;
}
function PickRow({ title, value, sub, placeholder = "Please select", onPress, left, disabled }) {
  return (
    <Pressable onPress={onPress} disabled={disabled} style={({ pressed }) => [s.pick, pressed && { opacity: 0.85 }, disabled && { opacity: 0.5 }]}>
      {left}
      <View style={{ flex: 1 }}>
        {title ? <Text style={s.pickTitle}>{title}</Text> : null}
        <Text style={[s.pickValue, !value && { color: "#9BB3B1" }]} numberOfLines={1}>{value || placeholder}</Text>
        {sub ? <Text style={s.pickSub}>{sub}</Text> : null}
      </View>
      <Ionicons name="chevron-down" size={18} color={fx.inkSoft} />
    </Pressable>
  );
}
function Option({ title, sub, right, selected, onPress, left }) {
  return (
    <Pressable onPress={onPress} style={({ pressed }) => [s.opt, selected && s.optOn, pressed && { opacity: 0.85 }]}>
      {left}
      <View style={{ flex: 1 }}>
        <Text style={s.optTitle}>{title}</Text>
        {sub ? <Text style={s.optSub}>{sub}</Text> : null}
      </View>
      {right ? <Text style={s.optRight}>{right}</Text> : null}
      {selected ? <Ionicons name="checkmark-circle" size={22} color={brand.tealDeep} style={{ marginLeft: 8 }} /> : null}
    </Pressable>
  );
}
function NetBadge({ net, size = 40 }) {
  const st = NET_STYLE[net] || { bg: "#DDE", fg: "#333" };
  return (
    <View style={[s.netBadge, { width: size, height: size * 0.72, backgroundColor: st.bg }]}>
      <Text style={{ color: st.fg, fontWeight: "800", fontSize: size * 0.28 }}>{net === "TELECEL" ? "telecel" : net}</Text>
    </View>
  );
}
function AccountIcon() {
  return (
    <LinearGradient colors={["#13BDB9", "#007D77"]} style={s.accIcon}>
      <Ionicons name="wallet" size={18} color="#FFFFFF" />
    </LinearGradient>
  );
}
function useAccounts(authHeader, visible) {
  const [accounts, setAccounts] = useState([]);
  const reload = useCallback(() => {
    if (authHeader) getAccounts(authHeader).then((d) => setAccounts((d.accounts || []).filter((a) => a.currency === "GHS"))).catch(() => {});
  }, [authHeader]);
  useEffect(() => {
    if (visible) reload();
  }, [visible, reload]);
  return [accounts, reload];
}
function AccountPicker({ visible, accounts, value, onPick, onClose, title = "Select account" }) {
  return (
    <GlassModal visible={visible} title={title} onClose={onClose}>
      {accounts.map((a) => (
        <Option key={a.account_id} left={<AccountIcon />} title={a.name || a.product_name} sub={`••${String(a.account_id).slice(-4)} · Available`}
          right={money(a.balance, a.currency)} selected={a.account_id === value} onPress={() => { onPick(a.account_id); onClose(); }} />
      ))}
    </GlassModal>
  );
}
function KV({ k, v, strong }) {
  return (
    <View style={s.kv}>
      <Text style={s.k}>{k}</Text>
      <Text style={[s.v, strong && { fontSize: 17 }]} numberOfLines={2}>{v}</Text>
    </View>
  );
}

/** "Just give us a few seconds" — a turning teal ring with a lock. */
export function Processing({ text = "Just give us a few seconds to get everything ready for your transaction." }) {
  const spin = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    const loop = Animated.loop(Animated.timing(spin, { toValue: 1, duration: 1300, easing: Easing.linear, useNativeDriver: true }));
    loop.start();
    return () => loop.stop();
  }, [spin]);
  const rotate = spin.interpolate({ inputRange: [0, 1], outputRange: ["0deg", "360deg"] });
  return (
    <View style={s.procWrap}>
      <Text style={s.procText}>{text}</Text>
      <View style={s.ringOuter}>
        <Animated.View style={[s.ring, { transform: [{ rotate }] }]} />
        <Text style={s.procLabel}>Processing</Text>
        <View style={s.lock}><Ionicons name="lock-closed-outline" size={22} color={brand.tealDeep} /></View>
      </View>
    </View>
  );
}

function Success({ title = "Thank you", text, children }) {
  return (
    <View style={{ alignItems: "center", paddingTop: 10 }}>
      <LinearGradient colors={["#13BDB9", "#007D77"]} style={s.okBig}>
        <View style={s.okInner}><Ionicons name="checkmark" size={38} color="#FFFFFF" /></View>
      </LinearGradient>
      <Text style={s.okTitle}>{title}</Text>
      {text ? <Text style={s.okText}>{text}</Text> : null}
      <View style={{ alignSelf: "stretch", marginTop: 18 }}>{children}</View>
    </View>
  );
}

// ── Airtime / bundles ───────────────────────────────────────────────────────────────────────

export function AirtimeFlow({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reloadAccounts] = useAccounts(authHeader, visible);
  const [cat, setCat] = useState(null);
  const [who, setWho] = useState("me");
  const [phone, setPhone] = useState("");
  const [net, setNet] = useState(null);
  const [from, setFrom] = useState(null);
  const [category, setCategory] = useState(null);
  const [product, setProduct] = useState(null);
  const [amount, setAmount] = useState("");
  const [modal, setModal] = useState(null); // account | network | category | product | confirm
  const [stage, setStage] = useState("form"); // form | processing | done | details
  const [result, setResult] = useState(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (!visible) return;
    setStage("form"); setErr(""); setResult(null); setProduct(null); setCategory(null); setAmount(""); setWho("me");
    getPrepaidCatalogue(authHeader).then((c) => {
      setCat(c);
      if (c.my_phone) { setPhone(formatPhone(c.my_phone)); setNet(c.my_network); }
    }).catch((e) => setErr(e?.message || "Couldn't load products"));
  }, [visible, authHeader]);
  useEffect(() => {
    if (!from && accounts[0]) setFrom(accounts[0].account_id);
  }, [accounts, from]);
  useEffect(() => {
    const n = networkOf(phone);
    if (n) setNet(n);
  }, [phone]);
  useEffect(() => {
    if (who === "me") setPhone(cat?.my_phone ? formatPhone(cat.my_phone) : "");
    else setPhone("");
    setProduct(null);
  }, [who, cat]);

  const acc = accounts.find((a) => a.account_id === from);
  useEffect(() => { setErr(""); }, [from, phone, net, category, product, amount, who]);
  const products = (cat?.products?.[net]?.[category]) || [];
  const isAirtime = category === "AIRTIME";
  const price = isAirtime ? Number(amount || 0) : product?.price || 0;
  const problem = checkPhone(phone) || (!net ? "Choose the network" : "") || (!category ? "Choose a category" : "")
    || (isAirtime ? (!(price >= 1 && price <= 1000) ? "Airtime from GHS 1 to GHS 1,000" : "") : !product ? "Choose a product" : "")
    || (!acc ? "Choose the account to pay from" : "") || (acc && Number(acc.balance) < price ? "There isn't enough in that account" : "");
  const catLabel = cat?.categories?.find((c) => c.key === category)?.label;
  const what = isAirtime ? `${NET_STYLE[net]?.label} airtime` : product ? `${NET_STYLE[net]?.label} ${catLabel} · ${product.label}` : "";

  const buy = async () => {
    setModal(null); setStage("processing"); setErr("");
    const started = Date.now();
    try {
      const r = await buyPrepaid(authHeader, {
        from_account_id: from, phone: localPhone(phone), network: net, kind: isAirtime ? "airtime" : category.toLowerCase(),
        amount: isAirtime ? price : null, bundle_code: isAirtime ? null : product.code,
      });
      const wait = 1600 - (Date.now() - started);
      if (wait > 0) await new Promise((x) => setTimeout(x, wait));
      setResult(r); setStage("done"); reloadAccounts();
    } catch (e) {
      setErr(e?.message || "The purchase didn't go through"); setStage("form");
    }
  };

  return (
    <Sheet visible={visible} title="Airtime + bundles" onClose={onClose} art={stage === "done" ? "full" : undefined}
      footer={stage === "form" ? (
        <>
          {err ? <View style={s.errBox}><Ionicons name="alert-circle" size={18} color="#B3392E" /><Text style={s.errText}>{err}</Text></View> : null}
          <GlowButton label="Continue" onPress={() => (problem ? setErr(problem) : setModal("confirm"))} />
        </>
      ) : null}>
      {stage === "processing" ? <Processing /> : stage === "done" && result ? (
        <Success text={`You have successfully purchased ${what}.`}>
          <GlowButton tone="light" label="View details" onPress={() => setStage("details")} />
          <GlowButton label="Done" style={{ marginTop: 10 }} onPress={onClose} />
        </Success>
      ) : stage === "details" && result ? (
        <Card>
          <Text style={s.h}>Purchase details</Text>
          <KV k="Purchased" v={`${money(result.amount, "GHS")} ${result.description}`} />
          <KV k="For" v={formatPhone(result.phone)} />
          <KV k="From" v={acc ? `${acc.name || acc.product_name} ••${acc.account_id.slice(-4)}` : ""} />
          <KV k="Reference" v={result.transaction_id} />
          <GlowButton label="Done" style={{ marginTop: 14 }} onPress={onClose} />
        </Card>
      ) : (
        <>
          <View style={s.seg}>
            {[["me", "For me"], ["other", "Someone else"]].map(([k, l]) => (
              <Pressable key={k} onPress={() => setWho(k)} style={[s.segItem, who === k && s.segOn]}>
                <Text style={[s.segText, who === k && s.segTextOn]}>{l}</Text>
              </Pressable>
            ))}
          </View>
          <Card>
            <Label>{who === "me" ? "Your cellphone number" : "Recipient cellphone number"}</Label>
            <TextInput style={s.input} value={phone} onChangeText={(t) => setPhone(formatPhone(t))} keyboardType="phone-pad"
              placeholder="024 123 4567" placeholderTextColor="#9BB3B1" editable={!(who === "me" && cat?.my_phone)} />
            {phone && checkPhone(phone) ? <Text style={s.err}>{checkPhone(phone)}</Text> : null}
            <View style={{ height: 12 }} />
            <PickRow title="Network" value={net ? NET_STYLE[net].label : null} sub={net ? "Airtime/Data Bundle" : "Found from the number"}
              left={net ? <NetBadge net={net} /> : null} onPress={() => setModal("network")} />
          </Card>
          <Card>
            <PickRow title="Pay from" value={acc ? acc.name || acc.product_name : null}
              sub={acc ? `${acc.account_id} · ${money(acc.balance, "GHS")} available` : null} left={acc ? <AccountIcon /> : null}
              onPress={() => setModal("account")} />
          </Card>
          <Card>
            <PickRow title="Category" value={catLabel} onPress={() => setModal("category")} disabled={!net} />
            <View style={{ height: 12 }} />
            {isAirtime ? (
              <>
                <Label>Amount</Label>
                <TextInput style={s.input} value={amount} onChangeText={(t) => setAmount(formatAmount(t))} keyboardType="decimal-pad"
                  placeholder="GHS" placeholderTextColor="#9BB3B1" />
                <View style={s.chips}>
                  {(cat?.airtime_amounts || [5, 10, 20, 50, 100]).map((v) => (
                    <Pressable key={v} onPress={() => setAmount(String(v))} style={[s.chip, Number(amount) === v && s.chipOn]}>
                      <Text style={[s.chipText, Number(amount) === v && { color: "#FFFFFF" }]}>GH₵{v}</Text>
                    </Pressable>
                  ))}
                </View>
              </>
            ) : (
              <PickRow title="Product" value={product ? `${product.label} · ${money(product.price, "GHS")}` : null}
                onPress={() => setModal("product")} disabled={!category} />
            )}
          </Card>
        </>
      )}

      <AccountPicker visible={modal === "account"} accounts={accounts} value={from} onPick={setFrom} onClose={() => setModal(null)} />
      <GlassModal visible={modal === "network"} title="Network" onClose={() => setModal(null)}>
        {Object.keys(NET_STYLE).map((k) => (
          <Option key={k} left={<NetBadge net={k} />} title={NET_STYLE[k].label} sub="Airtime/Data Bundle" selected={net === k}
            onPress={() => { setNet(k); setProduct(null); setModal(null); }} />
        ))}
        {phone && networkOf(phone) ? <Text style={s.note}>{formatPhone(phone)} is a {NET_STYLE[networkOf(phone)].label} number.</Text> : null}
      </GlassModal>
      <GlassModal visible={modal === "category"} title="Categories" onClose={() => setModal(null)}>
        {(cat?.categories || []).map((c) => (
          <Option key={c.key} title={c.label} selected={category === c.key}
            left={<View style={s.catIcon}><Ionicons name={{ DATA: "cellular", SOCIAL: "chatbubbles", VIDEO: "play-circle", AIRTIME: "call" }[c.key]} size={18} color={brand.tealDeep} /></View>}
            onPress={() => { setCategory(c.key); setProduct(null); setModal(null); }} />
        ))}
      </GlassModal>
      <GlassModal visible={modal === "product"} title={catLabel || "Products"} subtitle={net ? NET_STYLE[net].label : undefined} onClose={() => setModal(null)}>
        {products.length === 0 ? <Text style={s.note}>No products in this category for this network.</Text> : products.map((p) => (
          <Pressable key={p.code} onPress={() => { setProduct(p); setModal(null); }} style={({ pressed }) => [s.prod, product?.code === p.code && s.optOn, pressed && { opacity: 0.85 }]}>
            <View>
              <Text style={s.prodK}>{category === "DATA" ? "DATA" : "BUNDLE"}</Text>
              <Text style={s.prodV}>{p.label}</Text>
            </View>
            <View style={{ alignItems: "flex-end" }}>
              <Text style={s.prodK}>COST</Text>
              <Text style={s.prodV}>{Number(p.price).toFixed(2)}</Text>
            </View>
          </Pressable>
        ))}
      </GlassModal>
      <GlassModal visible={modal === "confirm"} title="Please confirm" onClose={() => setModal(null)}
        footer={<GlowButton label={`Confirm · ${money(price, "GHS")}`} onPress={buy} />}>
        <KV k="Purchase" v={what} />
        <KV k="Amount" v={money(price, "GHS")} strong />
        <KV k="Recipient cellphone number" v={formatPhone(phone)} />
        <KV k="From" v={acc ? `${acc.name || acc.product_name} ••${acc.account_id.slice(-4)}` : ""} />
        <View style={s.warn}><Ionicons name="information-circle" size={18} color="#9A5A12" />
          <Text style={s.warnText}>No refunds will be made for airtime or bundles bought for the wrong cellphone number.</Text>
        </View>
      </GlassModal>
    </Sheet>
  );
}

// ── Cardless cash withdrawal ────────────────────────────────────────────────────────────────

const CASH_TERMS = [
  "Never send your one-time PIN or voucher to anyone. If you do, you are liable for any loss that follows.",
  "Be vigilant and stand close to the Agency Plus agent or ATM. Don't accept help from strangers.",
  "Your cash may be paid out in more than one batch.",
  "Make sure you have all of your cash before you leave.",
  "Withdrawals depend on the cash the agent has available.",
];

export function CashFlow({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reloadAccounts] = useAccounts(authHeader, visible);
  const [from, setFrom] = useState(null);
  const [amount, setAmount] = useState("");
  const [myPhone, setMyPhone] = useState(null);
  const [modal, setModal] = useState(null);
  const [stage, setStage] = useState("form");
  const [made, setMade] = useState(null);
  const [list, setList] = useState([]);
  const [err, setErr] = useState("");
  const load = useCallback(() => getVouchers(authHeader).then((d) => setList(d.vouchers || [])).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (!visible) return;
    setStage("form"); setErr(""); setMade(null); setAmount(""); load();
    getPrepaidCatalogue(authHeader).then((c) => setMyPhone(c.my_phone)).catch(() => {});
  }, [visible, authHeader, load]);
  useEffect(() => {
    if (!from && accounts[0]) setFrom(accounts[0].account_id);
  }, [accounts, from]);
  const acc = accounts.find((a) => a.account_id === from);
  useEffect(() => { setErr(""); }, [from, amount]);
  const n = Number(amount || 0);
  const problem = !acc ? "Choose an account" : !n ? "Enter an amount" : n < 50 || n > 10000 ? "Amounts from GHS 50 to GHS 10,000"
    : n % 10 ? "Use multiples of GHS 10" : Number(acc.balance) < n ? "There isn't enough in that account" : "";

  const confirm = async () => {
    setModal(null); setStage("processing"); setErr("");
    const started = Date.now();
    try {
      const r = await createVoucher(authHeader, { from_account_id: from, amount: n });
      const wait = 1400 - (Date.now() - started);
      if (wait > 0) await new Promise((x) => setTimeout(x, wait));
      setMade(r); setStage("done"); load(); reloadAccounts();
    } catch (e) {
      setErr(e?.message || "Couldn't create the withdrawal"); setStage("form");
    }
  };

  return (
    <Sheet visible={visible} title="Cardless cash withdrawal" onClose={onClose} art={stage === "done" ? "full" : undefined}
      footer={stage === "form" ? (
        <>
          {err ? <View style={s.errBox}><Ionicons name="alert-circle" size={18} color="#B3392E" /><Text style={s.errText}>{err}</Text></View> : null}
          <GlowButton label="Continue" onPress={() => (problem ? setErr(problem) : setModal("review"))} />
        </>
      ) : null}>
      {stage === "processing" ? <Processing /> : stage === "done" && made ? (
        <Success title="Ready to collect" text={`Withdraw ${money(made.amount, "GHS")} at any Agency Plus agent or FNB ATM before ${new Date(made.expires_at).toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })}.`}>
          <Card>
            <KV k="Voucher number" v={made.number.replace(/(\d{3})(\d{3})(\d{4})/, "$1 $2 $3")} strong />
            <KV k="PIN" v={made.pin} strong />
            <Text style={s.note}>We've also sent the voucher number by SMS to your phone. The PIN is shown only here — never share either with anyone who calls you.</Text>
          </Card>
          <GlowButton label="Done" onPress={onClose} />
        </Success>
      ) : (
        <>
          <Label>From</Label>
          <Card style={{ padding: 0 }}>
            <Pressable onPress={() => setModal("account")} style={s.fromCard}>
              <LinearGradient colors={["#14C1BC", "#00A9AC", "#006E71"]} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={s.miniCard}>
                <Text style={s.miniBrand}>FNB</Text>
                <Text style={s.miniVisa}>VISA</Text>
              </LinearGradient>
              <View style={{ flex: 1 }}>
                <Text style={s.pickTitle}>{acc ? acc.name || acc.product_name : "Select account"}</Text>
                <Text style={s.fromBal}>{acc ? money(acc.balance, "GHS") : ""}</Text>
                <Text style={s.pickSub}>Available</Text>
              </View>
              <Ionicons name="chevron-down" size={18} color={fx.inkSoft} />
            </Pressable>
          </Card>
          <Label>Amount</Label>
          <Card>
            <View style={s.flexiRow}>
              <View style={s.flexiIcon}><Ionicons name="cash-outline" size={22} color="#FFFFFF" /></View>
              <View style={{ flex: 1 }}>
                <Text style={s.prodK}>FLEXI AMOUNT</Text>
                <Text style={s.flexiRange}>GHS 50 – GHS 10,000</Text>
                <Text style={s.pickSub}>Multiples of GHS 10</Text>
              </View>
            </View>
            <TextInput style={[s.input, s.bigInput]} value={amount} onChangeText={(t) => setAmount(digits(t, 5))} keyboardType="number-pad"
              placeholder="GHS 0" placeholderTextColor="#9BB3B1" />
            <View style={s.chips}>
              {[100, 200, 500, 1000, 2000].map((v) => (
                <Pressable key={v} onPress={() => setAmount(String(v))} style={[s.chip, n === v && s.chipOn]}>
                  <Text style={[s.chipText, n === v && { color: "#FFFFFF" }]}>GH₵{v.toLocaleString()}</Text>
                </Pressable>
              ))}
            </View>
          </Card>
          <Card>
            <Label>Cellphone number</Label>
            <Text style={s.readonly}>{myPhone ? `+233 ${formatPhone(myPhone).slice(1)}` : "The number registered with the bank"}</Text>
            <Text style={s.pickSub}>Your voucher number is sent here by SMS.</Text>
          </Card>
          {list.length ? (
            <Card>
              <Text style={s.h}>Recent withdrawals</Text>
              {list.slice(0, 5).map((v) => (
                <View key={v.voucher_id} style={s.kv}>
                  <Text style={s.k}>{money(v.amount, "GHS")} · ••{v.number_ending}</Text>
                  {v.status === "ACTIVE" ? (
                    <Pressable onPress={() => cancelVoucher(authHeader, v.voucher_id).then(() => { load(); reloadAccounts(); })} hitSlop={6}>
                      <Text style={s.danger}>Cancel</Text>
                    </Pressable>
                  ) : <Text style={s.v}>{v.status.toLowerCase()}</Text>}
                </View>
              ))}
            </Card>
          ) : null}
        </>
      )}
      <AccountPicker visible={modal === "account"} accounts={accounts} value={from} onPick={setFrom} onClose={() => setModal(null)} />
      <GlassModal visible={modal === "review"} title="You are about to" onClose={() => setModal(null)}
        footer={<GlowButton label="Confirm" onPress={confirm} />}>
        <KV k="Withdraw" v={money(n, "GHS")} strong />
        <KV k="From" v={acc ? `${acc.name || acc.product_name} ••${acc.account_id.slice(-4)}` : ""} />
        <KV k="At" v="Agency Plus agent or FNB ATM" />
        <KV k="Cell no." v={myPhone ? `+233 ${formatPhone(myPhone).slice(1)}` : "Registered number"} />
        <Text style={[s.h, { marginTop: 14 }]}>Terms of use</Text>
        {CASH_TERMS.map((t) => <View key={t} style={s.bullet}><Text style={s.dot}>•</Text><Text style={s.bulletText}>{t}</Text></View>)}
        <Text style={s.noteStrong}>Make sure the money is in your account when you collect it.</Text>
      </GlassModal>
    </Sheet>
  );
}

// ── MoMo wallets ────────────────────────────────────────────────────────────────────────────

export function WalletsFlow({ visible, onClose }) {
  const { authHeader } = useAuth();
  const [accounts, reloadAccounts] = useAccounts(authHeader, visible);
  const [wallets, setWallets] = useState([]);
  const [modal, setModal] = useState(null); // add | maintain | otp | account | topup
  const [cur, setCur] = useState(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [linked, setLinked] = useState(null);
  const [ver, setVer] = useState(null);
  const [code, setCode] = useState("");
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [notice, setNotice] = useState("");
  const [showAcc, setShowAcc] = useState(false);
  const [resent, setResent] = useState(false);
  const [showTop, setShowTop] = useState(false);
  const AccList = () => (showAcc ? (
    <View style={{ marginTop: 8 }}>
      {accounts.map((a) => (
        <Option key={a.account_id} left={<AccountIcon />} title={a.name || a.product_name} sub={a.account_id}
          right={money(a.balance, "GHS")} selected={a.account_id === linked} onPress={() => { setLinked(a.account_id); setShowAcc(false); }} />
      ))}
    </View>
  ) : null);
  const load = useCallback(() => getWallets(authHeader).then((d) => setWallets(d.wallets || [])).catch(() => {}), [authHeader]);
  useEffect(() => {
    if (visible) { load(); setNotice(""); }
  }, [visible, load]);
  const run = async (fn) => {
    setBusy(true); setErr("");
    try { await fn(); } catch (e) { setErr(e?.message || "That didn't work"); } finally { setBusy(false); }
  };
  const byNet = wallets.reduce((m, w) => ({ ...m, [w.network]: [...(m[w.network] || []), w] }), {});
  const acctLabel = (id) => {
    const a = accounts.find((x) => x.account_id === id);
    return a ? `${a.name || a.product_name} - ${a.account_id}` : null;
  };

  const openAdd = () => { setName(""); setPhone(""); setLinked(accounts[0]?.account_id || null); setErr(""); setShowAcc(false); setModal("add"); };
  const openMaintain = (w) => {
    setCur(w); setName(w.name || ""); setLinked(w.linked_account_id || accounts[0]?.account_id); setErr(""); setShowAcc(false); setShowTop(false); setModal("maintain");
  };
  const startLink = () => run(async () => {
    if (name.trim().length < 2) throw new Error("Give the wallet a name, e.g. My MTN wallet");
    if (checkPhone(phone)) throw new Error(checkPhone(phone));
    if (!networkOf(phone)) throw new Error("Enter an MTN, Telecel or AT number");
    setVer(await linkWallet(authHeader, { phone: localPhone(phone), name: name.trim(), linked_account_id: linked }));
    setCode(""); setResent(false); setModal("otp");
  });
  const finish = () => run(async () => {
    await confirmWallet(authHeader, { verification_id: ver.verification_id, code });
    setModal(null); setNotice(`${name.trim()} is linked.`); load();
  });
  const resend = () => run(async () => {
    setVer(await resendWalletCode(authHeader, ver.verification_id));
    setErr(""); setCode(""); setResent(true);
  });
  const save = () => run(async () => {
    await updateWallet(authHeader, cur.wallet_id, { name: name.trim(), linked_account_id: linked });
    setModal(null); setNotice("Wallet updated."); load();
  });
  const topUp = () => run(async () => {
    const r = await momoTopUp(authHeader, { wallet_id: cur.wallet_id, to_account_id: linked || accounts[0]?.account_id, amount: Number(amount) });
    setModal(null); setNotice(`GHS ${Number(amount).toLocaleString()} added. ${r.note || ""}`); setAmount(""); reloadAccounts();
  });

  return (
    <Sheet visible={visible} title="Wallets" onClose={onClose}>
      <Pressable onPress={openAdd} style={({ pressed }) => [s.addRow, pressed && { opacity: 0.85 }]}>
        <View style={s.addCircle}><Ionicons name="add" size={26} color={brand.orange} /></View>
        <Text style={s.addText}>Add wallet</Text>
      </Pressable>
      {Object.keys(byNet).length === 0 ? <Text style={s.note}>No wallets linked yet.</Text> : Object.entries(byNet).map(([network, list]) => (
        <View key={network}>
          <Text style={s.netHead}>{network} Mobile Money wallet</Text>
          <Card style={{ padding: 0 }}>
            {list.map((w, i) => (
              <Pressable key={w.wallet_id} onPress={() => openMaintain(w)} style={[s.walletRow, i > 0 && s.line]}>
                <View style={s.walletIcon}><Ionicons name="phone-portrait-outline" size={20} color={brand.tealDeep} /></View>
                <View style={{ flex: 1 }}>
                  <Text style={s.pickTitle}>{w.name || "Wallet"}</Text>
                  <Text style={s.pickSub}>{formatPhone(w.phone)}</Text>
                </View>
                <Text style={s.active}>Active</Text>
                <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
              </Pressable>
            ))}
          </Card>
        </View>
      ))}
      {notice ? <Text style={s.ok}>{notice}</Text> : null}

      <GlassModal visible={modal === "add"} title="Add wallet" subtitle="Please enter details" onClose={() => setModal(null)}
        footer={<GlowButton label="Continue" busy={busy} onPress={startLink} />}>
        <Label>Wallet name</Label>
        <TextInput style={s.input} value={name} onChangeText={(t) => { setName(t.slice(0, 30)); setErr(""); }} placeholder="e.g. My MTN wallet" placeholderTextColor="#9BB3B1" />
        <View style={{ height: 12 }} />
        <Label>Cellphone number</Label>
        <TextInput style={s.input} value={phone} onChangeText={(t) => { setPhone(formatPhone(t)); setErr(""); }} keyboardType="phone-pad" placeholder="024 123 4567" placeholderTextColor="#9BB3B1" />
        {networkOf(phone) ? <View style={s.detected}><NetBadge net={networkOf(phone)} size={30} /><Text style={s.pickSub}>{NET_STYLE[networkOf(phone)].label} wallet</Text></View> : null}
        <View style={{ height: 12 }} />
        <PickRow title="Linked account" value={acctLabel(linked)} onPress={() => setShowAcc(!showAcc)} />
        <AccList />
        {err ? <Text style={s.err}>{err}</Text> : null}
      </GlassModal>

      <GlassModal visible={modal === "otp"} title="Enter OTP" onClose={() => setModal(null)}
        footer={<GlowButton label="Submit" busy={busy} disabled={code.length !== 6} onPress={finish} />}>
        <Text style={s.otpText}>A <Text style={{ fontWeight: "800" }}>One Time PIN (OTP)</Text> has been sent to <Text style={{ fontWeight: "800" }}>{ver?.sent_to}</Text></Text>
        <TextInput style={[s.input, s.otpInput]} value={code} onChangeText={(t) => { setCode(digits(t, 6)); setErr(""); }} keyboardType="number-pad"
          textContentType="oneTimeCode" autoComplete="sms-otp" maxLength={6} placeholder="••••••" placeholderTextColor="#9BB3B1" />
        {resent && !err ? <Text style={s.ok}>We've sent a new code to {ver?.sent_to}. The old one no longer works.</Text> : null}
        <GlowButton tone="light" label="Resend OTP" style={{ marginTop: 12 }} busy={busy} onPress={resend} />
        <GlowButton tone="light" label="I am not receiving the OTP" style={{ marginTop: 10 }}
          onPress={() => { setModal(null); setTimeout(() => careOpener.open?.(), 400); }} />
        {err ? <Text style={s.err}>{err}</Text> : null}
      </GlassModal>

      <GlassModal visible={modal === "maintain"} title="Maintain" subtitle="Details" onClose={() => setModal(null)}
        footer={<GlowButton label="Update" busy={busy} onPress={save} />}>
        <Label>Wallet name</Label>
        <TextInput style={s.input} value={name} onChangeText={(t) => { setName(t.slice(0, 30)); setErr(""); }} placeholderTextColor="#9BB3B1" />
        <View style={{ height: 12 }} />
        <Label>Cellphone number</Label>
        <Text style={s.readonly}>{cur ? formatPhone(cur.phone) : ""}</Text>
        <View style={{ height: 12 }} />
        <PickRow title="Linked account" value={acctLabel(linked)} onPress={() => setShowAcc(!showAcc)} />
        <AccList />
        {showTop ? (
          <View style={s.topBox}>
            <Label>Add money from this wallet</Label>
            <TextInput style={[s.input, s.bigInput, { marginTop: 0 }]} value={amount} onChangeText={(t) => setAmount(formatAmount(t))}
              keyboardType="decimal-pad" placeholder="GHS 0.00" placeholderTextColor="#9BB3B1" />
            <Text style={s.note}>Into {acctLabel(linked) || "your account"}. You approve it with your MoMo PIN on your phone.</Text>
            <GlowButton label="Add money" style={{ marginTop: 10 }} busy={busy} disabled={!(Number(amount) > 0)} onPress={topUp} />
          </View>
        ) : null}
        <View style={s.maintainBtns}>
          <GlowButton tone="light" icon="arrow-down-circle-outline" label="Add money" style={{ flex: 1 }} onPress={() => setShowTop(!showTop)} />
          <GlowButton tone="light" icon="unlink-outline" label="Unlink" style={{ flex: 1 }}
            onPress={() => run(async () => { await unlinkWallet(authHeader, cur.wallet_id); setModal(null); setNotice("Wallet unlinked."); load(); })} />
        </View>
        {err ? <Text style={s.err}>{err}</Text> : null}
      </GlassModal>

    </Sheet>
  );
}

const s = StyleSheet.create({
  card: {
    backgroundColor: "rgba(255,255,255,0.66)", borderRadius: 22, padding: 16, marginBottom: 14,
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: "#00585A", shadowOpacity: 0.07, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 2,
  },
  h: { fontSize: 16, fontWeight: "700", color: fx.ink, marginBottom: 8 },
  label: { fontSize: 13.5, fontWeight: "600", color: fx.inkSoft, marginBottom: 7, marginLeft: 2 },
  input: {
    fontSize: 16, color: fx.ink, paddingVertical: 14, paddingHorizontal: 14, borderRadius: 16,
    backgroundColor: "rgba(255,255,255,0.9)", borderWidth: 1, borderColor: "rgba(0,125,119,0.14)",
  },
  bigInput: { fontSize: 26, fontWeight: "700", marginTop: 12, textAlign: "center" },
  readonly: { fontSize: 17, fontWeight: "700", color: fx.ink, paddingVertical: 4 },
  pick: {
    flexDirection: "row", alignItems: "center", gap: 12, paddingVertical: 12, paddingHorizontal: 12, borderRadius: 16,
    backgroundColor: "rgba(255,255,255,0.9)", borderWidth: 1, borderColor: "rgba(0,125,119,0.14)",
  },
  pickTitle: { fontSize: 15, fontWeight: "700", color: fx.ink },
  pickValue: { fontSize: 15.5, color: fx.ink, marginTop: 1 },
  pickSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  opt: {
    flexDirection: "row", alignItems: "center", gap: 12, padding: 14, borderRadius: 18, marginBottom: 8,
    backgroundColor: "rgba(255,255,255,0.75)", borderWidth: 1.5, borderColor: "rgba(255,255,255,0.95)",
  },
  optOn: { borderColor: brand.teal, backgroundColor: "rgba(230,246,245,0.9)" },
  optTitle: { fontSize: 15.5, fontWeight: "700", color: fx.ink },
  optSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  optRight: { fontSize: 15, fontWeight: "700", color: fx.ink },
  netBadge: { borderRadius: 8, alignItems: "center", justifyContent: "center" },
  accIcon: { width: 40, height: 40, borderRadius: 13, alignItems: "center", justifyContent: "center" },
  catIcon: { width: 40, height: 40, borderRadius: 13, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(0,169,172,0.12)" },
  prod: {
    flexDirection: "row", justifyContent: "space-between", alignItems: "center", padding: 16, borderRadius: 18, marginBottom: 8,
    backgroundColor: "rgba(255,255,255,0.8)", borderWidth: 1.5, borderColor: "rgba(255,255,255,0.95)",
  },
  prodK: { fontSize: 11.5, fontWeight: "700", color: fx.inkSoft, letterSpacing: 0.6 },
  prodV: { fontSize: 18, fontWeight: "700", color: fx.ink, marginTop: 3 },
  seg: { flexDirection: "row", padding: 4, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.6)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)", marginBottom: 14 },
  segItem: { flex: 1, paddingVertical: 11, borderRadius: 12, alignItems: "center" },
  segOn: { backgroundColor: "#FFFFFF", shadowColor: "#00585A", shadowOpacity: 0.12, shadowRadius: 6, shadowOffset: { width: 0, height: 3 } },
  segText: { fontSize: 14.5, fontWeight: "600", color: fx.inkSoft },
  segTextOn: { color: brand.tealDeep, fontWeight: "700" },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 10 },
  chip: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 12, backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)" },
  chipOn: { backgroundColor: brand.tealDeep, borderColor: brand.tealDeep },
  chipText: { fontSize: 13.5, fontWeight: "600", color: fx.ink },
  kv: { flexDirection: "row", justifyContent: "space-between", alignItems: "flex-start", gap: 12, paddingVertical: 11, borderBottomWidth: 1, borderBottomColor: "rgba(0,125,119,0.07)" },
  k: { fontSize: 14, color: fx.inkSoft, flexShrink: 0 },
  v: { fontSize: 15, fontWeight: "700", color: fx.ink, flex: 1, textAlign: "right" },
  warn: { flexDirection: "row", gap: 8, marginTop: 14, padding: 12, borderRadius: 14, backgroundColor: "rgba(255,244,232,0.95)" },
  warnText: { flex: 1, fontSize: 13.5, color: "#7A4314", lineHeight: 19 },
  err: { color: "#B3392E", fontSize: 13.5, marginTop: 8, fontWeight: "600" },
  errBox: { flexDirection: "row", gap: 8, padding: 12, borderRadius: 14, backgroundColor: "rgba(255,240,238,0.95)", marginBottom: 12 },
  errText: { flex: 1, color: "#8E2A22", fontSize: 14, fontWeight: "600" },
  note: { fontSize: 13, color: fx.inkSoft, lineHeight: 19, marginTop: 8 },
  noteStrong: { fontSize: 14, color: fx.ink, fontWeight: "700", lineHeight: 20, marginTop: 12 },
  ok: { color: brand.tealDeep, fontSize: 14, fontWeight: "600", marginTop: 8 },
  danger: { color: "#B3392E", fontWeight: "700" },
  bullet: { flexDirection: "row", gap: 8, marginTop: 6 },
  dot: { color: fx.inkSoft, fontSize: 16, lineHeight: 20 },
  bulletText: { flex: 1, fontSize: 13.5, color: fx.ink, lineHeight: 20 },
  procWrap: { alignItems: "center", paddingTop: 20 },
  procText: { fontSize: 15, color: fx.ink, textAlign: "center", lineHeight: 22, paddingHorizontal: 10 },
  ringOuter: {
    marginTop: 34, width: 220, height: 220, borderRadius: 110, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.7)", borderWidth: 1, borderColor: "rgba(0,125,119,0.15)",
  },
  ring: {
    position: "absolute", width: 200, height: 200, borderRadius: 100, borderWidth: 5,
    borderColor: brand.teal, borderTopColor: "transparent",
  },
  procLabel: { fontSize: 20, color: fx.ink, fontWeight: "600" },
  lock: { marginTop: 12, width: 52, height: 52, borderRadius: 26, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: "rgba(0,125,119,0.2)" },
  okBig: { width: 130, height: 130, borderRadius: 65, alignItems: "center", justifyContent: "center" },
  okInner: { width: 70, height: 70, borderRadius: 35, borderWidth: 2, borderColor: "rgba(255,255,255,0.9)", alignItems: "center", justifyContent: "center" },
  okTitle: { fontSize: 28, fontWeight: "700", color: fx.ink, marginTop: 18 },
  okText: { fontSize: 15.5, color: fx.ink, textAlign: "center", marginTop: 8, lineHeight: 22, paddingHorizontal: 12 },
  fromCard: { flexDirection: "row", alignItems: "center", gap: 14, padding: 14 },
  miniCard: { width: 86, height: 54, borderRadius: 9, padding: 6, justifyContent: "space-between" },
  miniBrand: { color: "#FFFFFF", fontSize: 10, fontWeight: "800" },
  miniVisa: { color: "#FFFFFF", fontSize: 11, fontWeight: "900", fontStyle: "italic", alignSelf: "flex-end" },
  fromBal: { fontSize: 20, fontWeight: "800", color: fx.ink, marginTop: 2 },
  flexiRow: { flexDirection: "row", alignItems: "center", gap: 14 },
  flexiIcon: { width: 56, height: 44, borderRadius: 10, backgroundColor: brand.tealDeep, alignItems: "center", justifyContent: "center" },
  flexiRange: { fontSize: 19, fontWeight: "800", color: fx.ink, marginTop: 2 },
  addRow: { flexDirection: "row", alignItems: "center", gap: 14, paddingVertical: 10, marginBottom: 8 },
  addCircle: { width: 52, height: 52, borderRadius: 26, borderWidth: 2, borderColor: brand.orange, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(255,255,255,0.7)" },
  addText: { fontSize: 17, fontWeight: "600", color: fx.ink },
  netHead: { fontSize: 19, fontWeight: "700", color: fx.ink, marginTop: 8, marginBottom: 10, marginLeft: 2 },
  walletRow: { flexDirection: "row", alignItems: "center", gap: 12, padding: 14 },
  line: { borderTopWidth: 1, borderTopColor: "rgba(0,125,119,0.08)" },
  walletIcon: { width: 44, height: 44, borderRadius: 14, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(0,169,172,0.1)" },
  active: { fontSize: 14, fontWeight: "600", color: brand.tealDeep, marginRight: 4 },
  detected: { flexDirection: "row", alignItems: "center", gap: 8, marginTop: 8 },
  otpText: { fontSize: 15, color: fx.ink, lineHeight: 22, marginBottom: 12 },
  otpInput: { fontSize: 24, letterSpacing: 8, textAlign: "center", fontWeight: "700" },
  topBox: { marginTop: 14, padding: 12, borderRadius: 16, backgroundColor: "rgba(230,246,245,0.7)" },
  maintainBtns: { flexDirection: "row", gap: 10, marginTop: 16 },
});

export { AccountIcon, AccountPicker, Card, KV, Label, Option, PickRow, Success, s as flowStyles };
