/**
 * Recipients, local and global payments, and transfers between your own accounts, on the
 * bank's real process with the busywork removed:
 *
 *   - one "To" picker with Existing / New tabs, and a new recipient is saved as you pay
 *   - payment type is picked for you (Instant Pay up to GHS 20,000), with the fee shown
 *   - When: Now · Later (calendar) · Recurring (frequency, start from tomorrow, end)
 *   - global: applicant details filled from your profile, fees default to Shared
 *   - the currency follows the account you pay from, so there's no separate currency picker
 *   - the deal-rate toggle is gone; own-account purpose shows only across currencies
 */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ActivityIndicator, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import {
  createRecipientV2,
  deleteRecipient,
  editRecipient,
  getRecipientOptions,
  payLocal,
  quotePayment,
  searchBanks,
  transferOwn,
} from "../api";
import { GlowButton, fx } from "../components/Fintech";
import GlassModal from "../components/GlassModal";
import CalendarPicker, { iso, pretty } from "../components/CalendarPicker";
import { usePullRefresh } from "../components/PullRefresh";
import { money } from "../components/Pickers";
import { brand } from "../theme";
import { formatAmount } from "../validate";
import { Sheet } from "./Services4";
import { AccountIcon, AccountPicker, Card, KV, Label, Option, PickRow, Processing, Success, flowStyles as f } from "./Flows";

const MOMO = ["MTN Mobile Money", "Telecel Cash", "AT Money"];
const FREQ = [["WEEKLY", "Weekly"], ["FORTNIGHTLY", "Every 2 weeks"], ["MONTHLY", "Monthly"]];
const tomorrow = () => { const d = new Date(); d.setDate(d.getDate() + 1); return iso(d); };
const initials = (n) => String(n || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
const accName = (a) => (a ? `${a.name || a.product_name} ••${String(a.account_id).slice(-4)}` : "");

function Field({ label, value, onChange, placeholder, keyboardType, optional, maxLength = 70, autoCapitalize }) {
  return (
    <View style={{ marginBottom: 12 }}>
      <Label>{label}{optional ? <Text style={st.opt}>  optional</Text> : null}</Label>
      <TextInput style={f.input} value={value} onChangeText={onChange} placeholder={placeholder} placeholderTextColor="#9BB3B1"
        keyboardType={keyboardType} maxLength={maxLength} autoCapitalize={autoCapitalize} />
    </View>
  );
}
function Seg({ items, value, onChange }) {
  return (
    <View style={f.seg}>
      {items.map(([k, l]) => (
        <Pressable key={k} onPress={() => onChange(k)} style={[f.segItem, value === k && f.segOn]}>
          <Text style={[f.segText, value === k && f.segTextOn]}>{l}</Text>
        </Pressable>
      ))}
    </View>
  );
}
function Avatar({ name, global }) {
  return (
    <LinearGradient colors={global ? ["#F7B23B", "#E58A12"] : ["#13BDB9", "#007D77"]} style={st.avatar}>
      <Text style={st.avatarText}>{initials(name)}</Text>
    </LinearGradient>
  );
}
function ErrBox({ text }) {
  return text ? <View style={f.errBox}><Ionicons name="alert-circle" size={18} color="#B3392E" /><Text style={f.errText}>{text}</Text></View> : null;
}

// ── Create a recipient ──────────────────────────────────────────────────────────────────────

export function RecipientForm({ visible, kind = "LOCAL", authHeader, onClose, onSaved }) {
  const global = kind === "GLOBAL";
  const [opts, setOpts] = useState(null);
  const [v, setV] = useState({});
  const [modal, setModal] = useState(null); // bank | country | acountry
  const [q, setQ] = useState("");
  const [hits, setHits] = useState([]);
  const [searching, setSearching] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const set = (k) => (t) => setV((o) => ({ ...o, [k]: t }));

  useEffect(() => {
    if (!visible) return;
    setV({}); setErr(""); setQ(""); setHits([]);
    getRecipientOptions(authHeader).then(setOpts).catch(() => {});
  }, [visible, authHeader]);
  useEffect(() => {
    if (!global || q.trim().length < 2) { setHits([]); return undefined; }
    setSearching(true);
    const t = setTimeout(() => searchBanks(authHeader, q.trim()).then((r) => setHits(r.results || [])).catch(() => setHits([]))
      .finally(() => setSearching(false)), 300);
    return () => clearTimeout(t);
  }, [q, global, authHeader]);

  const country = opts?.countries?.find((c) => c.code === v.country);
  const isMomo = MOMO.includes(v.bank_name);
  const save = async () => {
    setBusy(true); setErr("");
    try {
      const body = global ? {
        kind, name: v.name || "", country: v.country, account_number: v.account_number || "", swift_bic: v.bic?.bic,
        bank_name: v.bic?.name, intermediary_bic: v.inter ? v.inter_bic : null,
        address: { line1: v.line1 || "", line2: v.line2, line3: v.line3, postal_code: v.postal, city: v.city || "", region: v.region, country: v.acountry || v.country || "" },
        my_reference: v.mine, their_reference: v.theirs,
      } : {
        kind, name: v.name || "", account_number: (v.account_number || "").replace(/\s/g, ""), bank_name: v.bank_name,
        sort_code: v.sort_code, my_reference: v.mine, their_reference: v.theirs,
      };
      const r = await createRecipientV2(authHeader, body);
      onSaved?.({ recipient_id: r.recipient_id, name: r.name, kind, bank_name: body.bank_name, account_number: body.account_number,
        my_reference: body.my_reference, their_reference: body.their_reference, country: body.country });
    } catch (e) {
      setErr(e?.message || "Couldn't save the recipient");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet visible={visible} title={global ? "Add global recipient" : "Add local recipient"} onClose={onClose}
      footer={<><ErrBox text={err} /><GlowButton label="Save recipient" busy={busy} onPress={save} /></>}>
      <Card>
        <Text style={f.h}>Recipient details</Text>
        <Field label="Recipient name" value={v.name} onChange={set("name")} placeholder="Full name as on the account" autoCapitalize="words" />
        {global ? (
          <PickRow title="Country" value={country?.name} onPress={() => setModal("country")} />
        ) : (
          <PickRow title="Bank" value={v.bank_name} sub={isMomo ? "Mobile money wallet" : null} onPress={() => setModal("bank")} />
        )}
        <View style={{ height: 12 }} />
        <Field label={global ? (country?.iban ? "IBAN" : "Account number") : isMomo ? "Wallet number" : "Account number"}
          value={v.account_number} onChange={(t) => set("account_number")(global ? t.toUpperCase() : t.replace(/[^\d ]/g, ""))}
          placeholder={global ? (country?.iban ? `${country.code}00 0000 0000 0000` : "Account number") : isMomo ? "024 123 4567" : "8 to 16 digits"}
          keyboardType={global ? "default" : "number-pad"} maxLength={40} autoCapitalize="characters" />
        {!global && !isMomo ? <Field label="Sort code" optional value={v.sort_code} onChange={(t) => set("sort_code")(t.replace(/\D/g, ""))} placeholder="6 digits" keyboardType="number-pad" maxLength={6} /> : null}
      </Card>

      {global ? (
        <>
          <Card>
            <Text style={f.h}>Recipient's address</Text>
            <Field label="Address line 1" value={v.line1} onChange={set("line1")} placeholder="Street and number" />
            <Field label="Address line 2" optional value={v.line2} onChange={set("line2")} placeholder="Flat, building, area" />
            <View style={{ flexDirection: "row", gap: 10 }}>
              <View style={{ flex: 1.4 }}><Field label="City" value={v.city} onChange={set("city")} placeholder="City or town" maxLength={40} /></View>
              <View style={{ flex: 1 }}><Field label="Postal code" optional value={v.postal} onChange={set("postal")} placeholder="e.g. SW1A 1AA" maxLength={16} autoCapitalize="characters" /></View>
            </View>
            <Field label="Region / state" optional value={v.region} onChange={set("region")} placeholder="Region, state or county" maxLength={40} />
            <PickRow title="Country" value={opts?.countries?.find((c) => c.code === (v.acountry || v.country))?.name}
              sub={!v.acountry && v.country ? "Same as the recipient's country" : null} onPress={() => setModal("acountry")} />
          </Card>
          <Card>
            <Text style={f.h}>Recipient's bank</Text>
            {v.bic ? (
              <Pressable onPress={() => setModal("bank-search")} style={st.bankPicked}>
                <View style={st.bankIcon}><Ionicons name="business" size={20} color={brand.tealDeep} /></View>
                <View style={{ flex: 1 }}>
                  <Text style={f.pickTitle}>{v.bic.name}</Text>
                  <Text style={f.pickSub}>{v.bic.bic} · {v.bic.address}</Text>
                </View>
                <Text style={st.change}>Change</Text>
              </Pressable>
            ) : (
              <Pressable onPress={() => setModal("bank-search")} style={st.search}>
                <Ionicons name="search" size={18} color={fx.inkSoft} />
                <Text style={[st.searchInput, { color: "#9BB3B1" }]}>Search by SWIFT/BIC or bank name</Text>
              </Pressable>
            )}
            <View style={st.switchRow}>
              <Text style={[f.pickTitle, { flex: 1 }]}>Intermediary bank</Text>
              <Switch value={!!v.inter} onValueChange={(x) => setV((o) => ({ ...o, inter: x }))} trackColor={{ true: brand.teal }} />
            </View>
            {v.inter ? <Field label="Intermediary SWIFT/BIC" value={v.inter_bic} onChange={(t) => set("inter_bic")(t.toUpperCase().replace(/[^A-Z0-9]/g, ""))} maxLength={11} autoCapitalize="characters" /> : null}
          </Card>
        </>
      ) : null}

      <Card>
        <Text style={f.h}>References</Text>
        <Field label="Your reference" optional value={v.mine} onChange={set("mine")} placeholder="Shows on your statement" maxLength={30} />
        <Field label="Their reference" optional value={v.theirs} onChange={set("theirs")} placeholder="Shows on their statement" maxLength={30} />
      </Card>

      <GlassModal visible={modal === "bank"} title="Bank" onClose={() => setModal(null)}>
        {(opts?.banks || []).map((b) => (
          <Option key={b} title={b} sub={MOMO.includes(b) ? "Mobile money" : null} selected={v.bank_name === b}
            left={<View style={st.bankIcon}><Ionicons name={MOMO.includes(b) ? "phone-portrait-outline" : "business-outline"} size={18} color={brand.tealDeep} /></View>}
            onPress={() => { setV((o) => ({ ...o, bank_name: b })); setModal(null); }} />
        ))}
      </GlassModal>
      <GlassModal visible={modal === "bank-search"} title="Find the recipient's bank" onClose={() => setModal(null)} maxHeight="92%">
        <View style={st.search}>
          <Ionicons name="search" size={18} color={fx.inkSoft} />
          <TextInput style={st.searchInput} value={q} onChangeText={setQ} placeholder="SWIFT/BIC or bank name" placeholderTextColor="#9BB3B1"
            autoCapitalize="characters" autoCorrect={false} maxLength={40} autoFocus />
          {searching ? <ActivityIndicator size="small" color={brand.tealDeep} /> : null}
        </View>
        {hits.map((b) => (
          <Option key={b.bic} title={b.name} sub={`${b.bic} · ${b.address}`} selected={v.bic?.bic === b.bic}
            onPress={() => { setV((o) => ({ ...o, bic: b })); setQ(""); setModal(null); }} />
        ))}
        {q.trim().length >= 2 && !searching && !hits.length ? <Text style={f.note}>No bank found. Check the SWIFT/BIC with the recipient.</Text> : null}
        {q.trim().length < 2 ? <Text style={f.note}>Type at least 2 letters, e.g. BARC or Barclays.</Text> : null}
      </GlassModal>
      <GlassModal visible={modal === "country" || modal === "acountry"} title="Country" onClose={() => setModal(null)}>
        {(opts?.countries || []).map((c) => (
          <Option key={c.code} title={c.name} sub={c.iban ? "Uses IBAN" : null}
            selected={(modal === "country" ? v.country : v.acountry || v.country) === c.code}
            onPress={() => { setV((o) => ({ ...o, [modal]: c.code })); setModal(null); }} />
        ))}
      </GlassModal>
    </Sheet>
  );
}

// ── Recipients tab ──────────────────────────────────────────────────────────────────────────

export function RecipientsPanel({ authHeader, recipients, insets, onChanged }) {
  const [q, setQ] = useState("");
  const [modal, setModal] = useState(null); // choose | details
  const [form, setForm] = useState(null); // LOCAL | GLOBAL
  const [cur, setCur] = useState(null);
  const [editing, setEditing] = useState(false);
  const [ev, setEv] = useState({});
  const [confirmDel, setConfirmDel] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const pr = usePullRefresh(onChanged);
  const list = useMemo(() => {
    const t = q.trim().toLowerCase();
    return [...recipients].sort((a, b) => a.name.localeCompare(b.name))
      .filter((r) => !t || r.name.toLowerCase().includes(t) || String(r.account_number).includes(t) || String(r.bank_name).toLowerCase().includes(t));
  }, [recipients, q]);

  const open = (r) => { setCur(r); setEditing(false); setConfirmDel(false); setErr(""); setModal("details"); };
  const saveEdit = async () => {
    setBusy(true); setErr("");
    try {
      await editRecipient(authHeader, cur.recipient_id, { name: ev.name, my_reference: ev.mine || "", their_reference: ev.theirs || "" });
      setCur({ ...cur, name: ev.name, my_reference: ev.mine, their_reference: ev.theirs }); setEditing(false); onChanged?.();
    } catch (e) { setErr(e?.message || "Couldn't save"); } finally { setBusy(false); }
  };
  const del = async () => {
    if (!confirmDel) { setConfirmDel(true); return; }
    setBusy(true);
    try { await deleteRecipient(authHeader, cur.recipient_id); setModal(null); onChanged?.(); }
    catch (e) { setErr(e?.message || "Couldn't delete"); } finally { setBusy(false); }
  };
  const isGlobal = cur?.kind === "GLOBAL";

  return (
    <View style={{ flex: 1 }}>
      <View style={st.listHead}>
        <View style={[st.search, { flex: 1, marginBottom: 0 }]}>
          <Ionicons name="search" size={18} color={fx.inkSoft} />
          <TextInput style={st.searchInput} value={q} onChangeText={setQ} placeholder="Search recipients" placeholderTextColor="#9BB3B1" />
        </View>
        <Pressable onPress={() => setModal("choose")} style={({ pressed }) => [pressed && { opacity: 0.85 }]} accessibilityLabel="Add recipient">
          <LinearGradient colors={["#F7B23B", "#E58A12"]} style={st.plus}><Ionicons name="add" size={26} color="#FFFFFF" /></LinearGradient>
        </Pressable>
      </View>
      <ListScroll pr={pr} insets={insets}>
        {list.length === 0 ? (
          <Text style={[f.note, { textAlign: "center", marginTop: 30 }]}>{q ? "No recipient matches that search." : "No recipients yet. Tap + to add one."}</Text>
        ) : (
          <Card style={{ padding: 0 }}>
            {list.map((r, i) => (
              <Pressable key={r.recipient_id} onPress={() => open(r)} style={({ pressed }) => [st.row, i > 0 && f.line, pressed && { backgroundColor: "rgba(0,169,172,0.06)" }]}>
                <Avatar name={r.name} global={r.kind === "GLOBAL"} />
                <View style={{ flex: 1 }}>
                  <Text style={f.pickTitle} numberOfLines={1}>{r.name}</Text>
                  <Text style={f.pickSub} numberOfLines={1}>{r.bank_name} · ••{String(r.account_number).slice(-4)}</Text>
                </View>
                {r.kind === "GLOBAL" ? <View style={st.tag}><Text style={st.tagText}>Global</Text></View> : null}
                <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
              </Pressable>
            ))}
          </Card>
        )}
      </ListScroll>

      <GlassModal visible={modal === "choose"} title="Create new recipient" onClose={() => setModal(null)}>
        <Option left={<Avatar name="L" />} title="Add local" sub="A Ghana bank account or mobile money wallet"
          onPress={() => { setModal(null); setTimeout(() => setForm("LOCAL"), 420); }} />
        <Option left={<Avatar name="G" global />} title="Add global" sub="A bank account abroad, sent by SWIFT"
          onPress={() => { setModal(null); setTimeout(() => setForm("GLOBAL"), 420); }} />
      </GlassModal>

      <GlassModal visible={modal === "details" && !!cur} title="Recipient details" onClose={() => setModal(null)}>
        {cur ? (
          <>
            <View style={st.detailHead}>
              <Avatar name={cur.name} global={isGlobal} />
              <Text style={[f.h, { flex: 1, marginBottom: 0 }]}>{cur.name}</Text>
              {!editing ? (
                <Pressable onPress={() => { setEv({ name: cur.name, mine: cur.my_reference || "", theirs: cur.their_reference || "" }); setEditing(true); }}
                  hitSlop={8} style={st.pencil} accessibilityLabel="Edit"><Ionicons name="pencil" size={17} color={brand.tealDeep} /></Pressable>
              ) : null}
            </View>
            {editing ? (
              <>
                <Field label="Recipient name" value={ev.name} onChange={(t) => setEv({ ...ev, name: t })} />
                <Field label="Your reference" optional value={ev.mine} onChange={(t) => setEv({ ...ev, mine: t })} maxLength={30} />
                <Field label="Their reference" optional value={ev.theirs} onChange={(t) => setEv({ ...ev, theirs: t })} maxLength={30} />
                <Text style={f.note}>To change the account number, add the recipient again — new account details are always re-checked.</Text>
                <View style={{ flexDirection: "row", gap: 10, marginTop: 12 }}>
                  <GlowButton tone="light" label="Cancel" style={{ flex: 1 }} onPress={() => setEditing(false)} />
                  <GlowButton label="Save" style={{ flex: 1 }} busy={busy} onPress={saveEdit} />
                </View>
              </>
            ) : (
              <>
                <KV k="Recipient type" v={isGlobal ? "Global" : MOMO.includes(cur.bank_name) ? "Mobile money" : "Local"} />
                <KV k={isGlobal ? "Account / IBAN" : "Account number"} v={cur.account_number} />
                <KV k="Bank name" v={cur.bank_name} />
                {isGlobal ? <KV k="SWIFT/BIC" v={cur.swift_bic || "—"} /> : <KV k="Sort code" v={cur.sort_code || "—"} />}
                {isGlobal && cur.address ? <KV k="Address" v={[cur.address.line1, cur.address.city, cur.address.country].filter(Boolean).join(", ")} /> : null}
                {cur.branch ? <KV k="Branch" v={cur.branch} /> : null}
                <KV k="Your reference" v={cur.my_reference || "—"} />
                <KV k="Their reference" v={cur.their_reference || "—"} />
                <Pressable onPress={del} style={({ pressed }) => [st.delBtn, confirmDel && st.delBtnOn, pressed && { opacity: 0.85 }]}>
                  {busy ? <ActivityIndicator color="#B3392E" /> : (
                    <>
                      <Ionicons name="trash-outline" size={18} color={confirmDel ? "#FFFFFF" : "#B3392E"} />
                      <Text style={[st.delText, confirmDel && { color: "#FFFFFF" }]}>{confirmDel ? "Tap again to delete" : "Delete recipient"}</Text>
                    </>
                  )}
                </Pressable>
              </>
            )}
            {err ? <Text style={f.err}>{err}</Text> : null}
          </>
        ) : null}
      </GlassModal>

      <RecipientForm visible={!!form} kind={form || "LOCAL"} authHeader={authHeader} onClose={() => setForm(null)}
        onSaved={() => { setForm(null); onChanged?.(); }} />
    </View>
  );
}

function ListScroll({ pr, insets, children }) {
  return (
    <ScrollView {...pr.props} contentContainerStyle={{ padding: 16, paddingBottom: (insets?.bottom || 0) + 130 }} keyboardShouldPersistTaps="handled">
      {pr.indicator}
      {children}
    </ScrollView>
  );
}

// ── When: Now / Later / Recurring ───────────────────────────────────────────────────────────

function WhenPicker({ value, onChange, allowRecurring = true }) {
  const [cal, setCal] = useState(null); // date | start | end
  const mode = value.mode;
  const items = [["now", "Now"], ["later", "Later"], ...(allowRecurring ? [["recurring", "Recurring"]] : [])];
  return (
    <>
      <Seg items={items} value={mode} onChange={(m) => onChange({
        ...value, mode: m, date: value.date || tomorrow(),
        // Going from Later to Recurring keeps the date already chosen as the start.
        start: m === "recurring" && value.mode === "later" && value.date ? value.date : value.start || value.date || tomorrow(),
      })} />
      {mode === "later" ? (
        <PickRow title="Payment date" value={pretty(value.date)} onPress={() => setCal("date")} left={<Ionicons name="calendar-outline" size={20} color={brand.tealDeep} />} />
      ) : mode === "recurring" ? (
        <>
          <Label>Frequency</Label>
          <View style={[f.chips, { marginTop: 0, marginBottom: 12 }]}>
            {FREQ.map(([k, l]) => (
              <Pressable key={k} onPress={() => onChange({ ...value, freq: k })} style={[f.chip, value.freq === k && f.chipOn]}>
                <Text style={[f.chipText, value.freq === k && { color: "#FFFFFF" }]}>{l}</Text>
              </Pressable>
            ))}
          </View>
          <View style={{ flexDirection: "row", gap: 10 }}>
            <View style={{ flex: 1 }}><PickRow title="Start" value={pretty(value.start)} onPress={() => setCal("start")} /></View>
            <View style={{ flex: 1 }}><PickRow title="End" value={value.end ? pretty(value.end) : null} placeholder="Choose" onPress={() => setCal("end")} /></View>
          </View>
          <Text style={f.note}>Recurring payments cannot start today.</Text>
        </>
      ) : null}
      <GlassModal visible={!!cal} title={cal === "end" ? "End date" : cal === "start" ? "Start date" : "Payment date"} onClose={() => setCal(null)}>
        <CalendarPicker value={value[cal] || null} min={cal === "end" ? value.start || tomorrow() : tomorrow()}
          max={iso(new Date(Date.now() + 365 * 5 * 864e5))} rangeStart={mode === "recurring" ? value.start : undefined}
          rangeEnd={mode === "recurring" ? value.end : undefined}
          onChange={(d) => { onChange({ ...value, [cal]: d, ...(cal === "start" && value.end && value.end < d ? { end: null } : {}) }); setCal(null); }} />
      </GlassModal>
    </>
  );
}
const whenProblem = (w) => (w.mode === "recurring" ? (!w.freq ? "Choose how often" : !w.end ? "Choose the end date" : "") : "");
const whenText = (w) => (w.mode === "now" ? "Now" : w.mode === "later" ? pretty(w.date)
  : `${FREQ.find((x) => x[0] === w.freq)?.[1]} from ${pretty(w.start)} to ${pretty(w.end)}`);

// ── Local and global payment ────────────────────────────────────────────────────────────────

export function PayFlow({ visible, global, authHeader, accounts, recipients, onClose, onRecipientsChanged, asFraud }) {
  const kind = global ? "GLOBAL" : "LOCAL";
  const [opts, setOpts] = useState(null);
  const [from, setFrom] = useState(null);
  const [rcp, setRcp] = useState(null);
  const [amount, setAmount] = useState("");
  const [when, setWhen] = useState({ mode: "now" });
  const [mine, setMine] = useState("");
  const [theirs, setTheirs] = useState("");
  const [purpose, setPurpose] = useState(null);
  const [fees, setFees] = useState("SHA");
  const [modal, setModal] = useState(null); // from | to | purpose | fees | review
  const [toTab, setToTab] = useState("existing");
  const [q, setQ] = useState("");
  const [form, setForm] = useState(false);
  const [quote, setQuote] = useState(null);
  const [stage, setStage] = useState("form");
  const [result, setResult] = useState(null);
  const [err, setErr] = useState("");

  const payable = accounts.filter((a) => global || a.currency === "GHS");
  useEffect(() => {
    if (!visible) return;
    setRcp(null); setAmount(""); setWhen({ mode: "now" }); setMine(""); setTheirs(""); setPurpose(null); setFees("SHA");
    setStage("form"); setErr(""); setResult(null); setQ(""); setToTab("existing");
    setFrom(payable[0]?.account_id || null);
    if (global) getRecipientOptions(authHeader).then(setOpts).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible]);
  const acc = accounts.find((a) => a.account_id === from);
  const cur = acc?.currency || "GHS";
  const n = Number(amount || 0);
  useEffect(() => {
    if (!rcp || !(n > 0) || global) { setQuote(null); return undefined; }
    let gone = false;
    const t = setTimeout(() => quotePayment(authHeader, { recipient_id: rcp.recipient_id, amount: n, payment_type: null })
      .then((x) => !gone && setQuote(x)).catch(() => !gone && setQuote(null)), 300);
    return () => { gone = true; clearTimeout(t); };
  }, [rcp, n, global, authHeader]);
  const fee = Number(quote?.fee || 0);
  useEffect(() => { setErr(""); }, [from, rcp, amount, when, purpose, fees]);
  const mineList = recipients.filter((r) => (r.kind || "LOCAL") === kind)
    .filter((r) => !q.trim() || r.name.toLowerCase().includes(q.trim().toLowerCase()));
  const pickRcp = (r) => { setRcp(r); setMine(r.my_reference || ""); setTheirs(r.their_reference || ""); };

  const problem = !acc ? "Choose the account to pay from" : !rcp ? "Choose who you're paying" : !(n > 0) ? "Enter an amount"
    : when.mode === "now" && Number(acc.balance) < n + fee ? "There isn't enough in that account" : whenProblem(when)
    || (global && !purpose ? "Choose the purpose of the payment" : "");

  const send = async () => {
    setModal(null); setStage("processing"); setErr("");
    const started = Date.now();
    try {
      const r = await payLocal(authHeader, {
        from_account_id: from, recipient_id: rcp.recipient_id, amount: n, my_reference: mine || null, their_reference: theirs || null,
        payment_type: null, purpose_category: global ? purpose : null, fee_option: global ? fees : null,
        when: when.mode === "now" ? "now" : when.mode === "later" ? when.date : when.start,
        frequency: when.mode === "recurring" ? when.freq : null, end_date: when.mode === "recurring" ? when.end : null,
      });
      const wait = 1400 - (Date.now() - started);
      if (wait > 0) await new Promise((x) => setTimeout(x, wait));
      setResult(r); setStage("done");
    } catch (e) {
      const stopped = asFraud?.(e);
      if (stopped) { onClose(false, stopped); return; }
      setErr(e?.message || "That didn't go through"); setStage("form");
    }
  };

  return (
    <Sheet visible={visible} title={global ? "Global payment" : "Local payment"} onClose={() => onClose(stage === "done")} art={stage === "done" ? "full" : undefined}
      footer={stage === "form" ? (
        <>
          <ErrBox text={err} />
          <GlowButton label="Continue and review" onPress={() => (problem ? setErr(problem) : (setErr(""), setModal("review")))} />
        </>
      ) : null}>
      {stage === "processing" ? <Processing /> : stage === "done" && result ? (
        <Success title={result.status === "SCHEDULED" ? "Payment scheduled" : "Thank you"}
          text={result.status === "SCHEDULED" ? `${money(n, cur)} to ${rcp.name} — ${whenText(when)}.` : `${money(n, cur)} is on its way to ${rcp.name}.`}>
          {result.transaction_id ? <GlowButton tone="light" label="View receipt" onPress={() => onClose(true, null, result.transaction_id)} /> : null}
          <GlowButton label="Done" style={{ marginTop: 10 }} onPress={() => onClose(true)} />
        </Success>
      ) : (
        <>
          <Card>
            <PickRow title="From" value={acc ? acc.name || acc.product_name : null} sub={acc ? `${acc.account_id} · ${money(acc.balance, cur)} available` : null}
              left={acc ? <AccountIcon /> : null} onPress={() => setModal("from")} />
            <View style={{ height: 12 }} />
            <PickRow title="To" value={rcp?.name} placeholder="Select recipient" sub={rcp ? `${rcp.bank_name} · ••${String(rcp.account_number).slice(-4)}` : null}
              left={rcp ? <Avatar name={rcp.name} global={global} /> : null} onPress={() => setModal("to")} />
          </Card>
          <Card>
            <Label>Amount</Label>
            <View style={st.amountRow}>
              <Text style={st.cur}>{cur}</Text>
              <TextInput style={st.amount} value={amount} onChangeText={(t) => setAmount(formatAmount(t))} keyboardType="decimal-pad" placeholder="0.00" placeholderTextColor="#9BB3B1" />
            </View>
            {global ? <Text style={f.note}>Sent in {cur}. To send another currency, pay from that currency's account.</Text>
              : quote ? <Text style={f.note}>{quote.rail_label || "Instant Pay"}{fee ? ` · fee ${money(fee, "GHS")}` : " · no fee"}</Text> : null}
          </Card>
          <Card>
            <Label>When</Label>
            <WhenPicker value={when} onChange={setWhen} />
          </Card>
          {global ? (
            <Card>
              <Text style={f.h}>Applicant's details</Text>
              <KV k="Name" v={opts?.applicant?.name || "—"} />
              <KV k="Country" v={opts?.applicant?.country || "Ghana"} />
              <View style={{ height: 12 }} />
              <PickRow title="Purpose of payment" value={purpose} onPress={() => setModal("purpose")} />
              <View style={{ height: 12 }} />
              <PickRow title="How fees are paid" value={opts?.fee_options?.find((x) => x.key === fees)?.label}
                sub={opts?.fee_options?.find((x) => x.key === fees)?.note} onPress={() => setModal("fees")} />
            </Card>
          ) : null}
          <Card>
            <Field label="Your reference" optional value={mine} onChange={setMine} placeholder="Shows on your statement" maxLength={30} />
            <Field label="Their reference" optional value={theirs} onChange={setTheirs} placeholder="Shows on their statement" maxLength={30} />
          </Card>
        </>
      )}

      <AccountPicker visible={modal === "from"} accounts={payable} value={from} onPick={setFrom} onClose={() => setModal(null)} title="Pay from" />
      <GlassModal visible={modal === "to"} title="Select recipient" onClose={() => setModal(null)}>
        <Seg items={[["existing", "Existing recipient"], ["new", "New recipient"]]} value={toTab} onChange={setToTab} />
        {toTab === "existing" ? (
          <>
            <View style={st.search}>
              <Ionicons name="search" size={18} color={fx.inkSoft} />
              <TextInput style={st.searchInput} value={q} onChangeText={setQ} placeholder="Search" placeholderTextColor="#9BB3B1" />
            </View>
            {mineList.length === 0 ? <Text style={f.note}>No {global ? "global" : "local"} recipients yet — add a new one.</Text> : mineList.map((r) => (
              <Option key={r.recipient_id} left={<Avatar name={r.name} global={global} />} title={r.name}
                sub={`${r.bank_name} · ••${String(r.account_number).slice(-4)}`} selected={rcp?.recipient_id === r.recipient_id}
                onPress={() => { pickRcp(r); setModal(null); }} />
            ))}
          </>
        ) : (
          <>
            <Text style={f.note}>{global ? "Name, account or IBAN, address and the bank's SWIFT/BIC." : "Name, bank and account number. Mobile money wallets work too."} They're saved, so next time they're under Existing.</Text>
            <GlowButton label={global ? "Add global recipient" : "Add local recipient"} style={{ marginTop: 14 }}
              onPress={() => { setModal(null); setTimeout(() => setForm(true), 420); }} />
          </>
        )}
      </GlassModal>
      <GlassModal visible={modal === "purpose"} title="Purpose of payment" onClose={() => setModal(null)}>
        {(opts?.purposes || []).map((p) => <Option key={p} title={p} selected={purpose === p} onPress={() => { setPurpose(p); setModal(null); }} />)}
      </GlassModal>
      <GlassModal visible={modal === "fees"} title="How fees are paid" onClose={() => setModal(null)}>
        {(opts?.fee_options || []).map((o) => <Option key={o.key} title={o.label} sub={o.note} selected={fees === o.key} onPress={() => { setFees(o.key); setModal(null); }} />)}
      </GlassModal>
      <GlassModal visible={modal === "review"} title="Please confirm" onClose={() => setModal(null)}
        footer={<GlowButton label={when.mode === "now" ? `Pay ${money(n, cur)}` : "Schedule payment"} onPress={send} />}>
        <KV k="Pay" v={money(n, cur)} strong />
        <KV k="To" v={rcp ? `${rcp.name} · ${rcp.bank_name}` : ""} />
        <KV k="Account" v={rcp?.account_number || ""} />
        <KV k="From" v={accName(acc)} />
        <KV k="When" v={whenText(when)} />
        {!global && fee ? <KV k="Fee" v={money(fee, "GHS")} /> : null}
        {global ? <KV k="Purpose" v={purpose || ""} /> : null}
        {global ? <KV k="Fees" v={opts?.fee_options?.find((x) => x.key === fees)?.label || fees} /> : null}
        {mine ? <KV k="Your reference" v={mine} /> : null}
        {theirs ? <KV k="Their reference" v={theirs} /> : null}
        <View style={f.warn}><Ionicons name="shield-checkmark" size={18} color="#9A5A12" />
          <Text style={f.warnText}>Check the name and account number. The bank will never call you to ask you to make a payment.</Text>
        </View>
      </GlassModal>
      <RecipientForm visible={form} kind={kind} authHeader={authHeader} onClose={() => setForm(false)}
        onSaved={(r) => { setForm(false); pickRcp(r); onRecipientsChanged?.(); }} />
    </Sheet>
  );
}

// ── Between your own accounts ───────────────────────────────────────────────────────────────

export function TransferFlow({ visible, global, authHeader, accounts, onClose, asFraud }) {
  const [from, setFrom] = useState(null);
  const [to, setTo] = useState(null);
  const [amount, setAmount] = useState("");
  const [when, setWhen] = useState({ mode: "now" });
  const [ref, setRef] = useState("");
  const [purpose, setPurpose] = useState(null);
  const [purposes, setPurposes] = useState([]);
  const [modal, setModal] = useState(null);
  const [stage, setStage] = useState("form");
  const [result, setResult] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!visible) return;
    setFrom(accounts[0]?.account_id || null); setTo(null); setAmount(""); setWhen({ mode: "now" }); setRef(""); setPurpose(null);
    setStage("form"); setErr(""); setResult(null);
    getRecipientOptions(authHeader).then((o) => setPurposes(o.purposes || [])).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible]);
  const a = accounts.find((x) => x.account_id === from);
  const b = accounts.find((x) => x.account_id === to);
  // A global transfer goes only to the customer's own foreign currency accounts.
  const targets = accounts.filter((x) => x.account_id !== from && (!global || x.currency !== "GHS"));
  const cross = global || (a && b && a.currency !== b.currency);
  useEffect(() => { setErr(""); }, [from, to, amount, when, purpose]);
  const n = Number(amount || 0);
  const problem = !a ? "Choose the account to move from" : !b ? "Choose the account to move to" : !(n > 0) ? "Enter an amount"
    : when.mode === "now" && Number(a.balance) < n ? "There isn't enough in that account" : cross && !purpose ? "Choose the purpose of the transfer" : "";

  const send = async () => {
    setModal(null); setStage("processing"); setErr("");
    const started = Date.now();
    try {
      const r = await transferOwn(authHeader, { from_account_id: from, to_account_id: to, amount: n, my_reference: ref || null,
        when: when.mode === "now" ? "now" : when.date, purpose_category: cross ? purpose : null });
      const wait = 1200 - (Date.now() - started);
      if (wait > 0) await new Promise((x) => setTimeout(x, wait));
      setResult(r); setStage("done");
    } catch (e) {
      const stopped = asFraud?.(e);
      if (stopped) { onClose(false, stopped); return; }
      setErr(e?.message || "That didn't go through"); setStage("form");
    }
  };

  return (
    <Sheet visible={visible} title={global ? "Global transfer" : "Make a transfer"} onClose={() => onClose(stage === "done")} art={stage === "done" ? "full" : undefined}
      footer={stage === "form" && (global || accounts.length > 1) ? (
        <>
          <ErrBox text={err} />
          <GlowButton label="Continue and review" onPress={() => (problem ? setErr(problem) : (setErr(""), setModal("review")))} />
        </>
      ) : null}>
      {!global && accounts.length < 2 ? (
        <View style={st.empty}>
          <View style={st.emptyIcon}><Ionicons name="wallet-outline" size={34} color={brand.tealDeep} /></View>
          <Text style={f.h}>No accounts opened yet</Text>
          <Text style={[f.note, { textAlign: "center" }]}>You need a second account to transfer between your own accounts. You can open a savings or foreign currency account from Services.</Text>
        </View>
      ) : stage === "processing" ? <Processing /> : stage === "done" && result ? (
        <Success title={result.status === "SCHEDULED" ? "Transfer scheduled" : "Done"}
          text={result.status === "SCHEDULED" ? `${money(n, a?.currency)} will move on ${pretty(when.date)}.` : result.credited_currency && result.credited_currency !== a?.currency
            ? `${money(n, a?.currency)} left ${a?.name || a?.product_name}; ${money(result.credited, result.credited_currency)} arrived in ${b?.name || b?.product_name}.`
            : `${money(n, a?.currency)} moved to ${b?.name || b?.product_name}.`}>
          {result.transaction_id ? <GlowButton tone="light" label="View receipt" onPress={() => onClose(true, null, result.transaction_id)} /> : null}
          <GlowButton label="Done" style={{ marginTop: 10 }} onPress={() => onClose(true)} />
        </Success>
      ) : (
        <>
          <Card>
            <PickRow title="From" value={a ? a.name || a.product_name : null} sub={a ? `${a.account_id} · ${money(a.balance, a.currency)}` : null}
              left={a ? <AccountIcon /> : null} onPress={() => setModal("from")} />
            <View style={st.swapWrap}>
              <Pressable disabled={!b} onPress={() => { setFrom(to); setTo(from); }} style={st.swap} accessibilityLabel="Swap accounts">
                <Ionicons name="swap-vertical" size={18} color={brand.tealDeep} />
              </Pressable>
            </View>
            <PickRow title="To" value={b ? b.name || b.product_name : null} sub={b ? `${b.account_id} · ${money(b.balance, b.currency)}` : null}
              left={b ? <AccountIcon /> : null} onPress={() => setModal("to")} />
          </Card>
          <Card>
            <Label>Amount</Label>
            <View style={st.amountRow}>
              <Text style={st.cur}>{a?.currency || "GHS"}</Text>
              <TextInput style={st.amount} value={amount} onChangeText={(t) => setAmount(formatAmount(t))} keyboardType="decimal-pad" placeholder="0.00" placeholderTextColor="#9BB3B1" />
            </View>
            {a && b && a.currency !== b.currency ? <Text style={f.note}>Converted at the bank's rate when it moves.</Text> : null}
          </Card>
          <Card>
            <Label>When</Label>
            <WhenPicker value={when} onChange={setWhen} allowRecurring={false} />
          </Card>
          <Card>
            <Field label="Your reference" optional value={ref} onChange={setRef} placeholder="e.g. Savings" maxLength={30} />
            {cross ? <PickRow title="Purpose of transfer" value={purpose} onPress={() => setModal("purpose")} /> : null}
          </Card>
        </>
      )}
      <AccountPicker visible={modal === "from"} accounts={accounts} value={from} title="From"
        onPick={(id) => { setFrom(id); if (id === to) setTo(null); }} onClose={() => setModal(null)} />
      {targets.length ? (
        <AccountPicker visible={modal === "to"} accounts={targets} value={to} title="Transfer to" onPick={setTo} onClose={() => setModal(null)} />
      ) : (
        <GlassModal visible={modal === "to"} title="Transfer to" onClose={() => setModal(null)}>
          <View style={[st.empty, { paddingTop: 20, paddingBottom: 20 }]}>
            <View style={st.emptyIcon}><Ionicons name={global ? "globe-outline" : "wallet-outline"} size={34} color={brand.tealDeep} /></View>
            <Text style={f.h}>No accounts opened yet</Text>
            <Text style={[f.note, { textAlign: "center" }]}>
              {global ? "You need a foreign currency account (FCA or FEA) to transfer to. Open one from Services → Forex, or contact us for help."
                : "You need to open another account. For help, please contact us."}
            </Text>
          </View>
        </GlassModal>
      )}
      <GlassModal visible={modal === "purpose"} title="Purpose of transfer" onClose={() => setModal(null)}>
        {purposes.map((p) => <Option key={p} title={p} selected={purpose === p} onPress={() => { setPurpose(p); setModal(null); }} />)}
      </GlassModal>
      <GlassModal visible={modal === "review"} title="Please confirm" onClose={() => setModal(null)}
        footer={<GlowButton label={when.mode === "now" ? `Transfer ${money(n, a?.currency)}` : "Schedule transfer"} onPress={send} />}>
        <KV k="Amount" v={money(n, a?.currency)} strong />
        <KV k="From" v={accName(a)} />
        <KV k="To" v={accName(b)} />
        <KV k="When" v={whenText(when)} />
        {ref ? <KV k="Your reference" v={ref} /> : null}
        {cross ? <KV k="Purpose" v={purpose} /> : null}
      </GlassModal>
    </Sheet>
  );
}

const st = StyleSheet.create({
  opt: { fontSize: 12, fontWeight: "500", color: "#9BB3B1" },
  avatar: { width: 42, height: 42, borderRadius: 21, alignItems: "center", justifyContent: "center" },
  avatarText: { color: "#FFFFFF", fontWeight: "800", fontSize: 15 },
  search: {
    flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: 14, height: 48, borderRadius: 16, marginBottom: 12,
    backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)",
  },
  searchInput: { flex: 1, fontSize: 15.5, color: fx.ink },
  listHead: { flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: 16, paddingTop: 12 },
  plus: { width: 48, height: 48, borderRadius: 16, alignItems: "center", justifyContent: "center" },
  row: { flexDirection: "row", alignItems: "center", gap: 12, padding: 14 },
  tag: { paddingHorizontal: 8, paddingVertical: 3, borderRadius: 8, backgroundColor: "rgba(229,138,18,0.14)" },
  tagText: { fontSize: 11.5, fontWeight: "700", color: "#A85F06" },
  detailHead: { flexDirection: "row", alignItems: "center", gap: 12, marginBottom: 8 },
  pencil: { width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(0,169,172,0.12)" },
  delBtn: {
    flexDirection: "row", gap: 8, alignItems: "center", justifyContent: "center", height: 50, borderRadius: 16, marginTop: 18,
    borderWidth: 1.5, borderColor: "rgba(179,57,46,0.35)", backgroundColor: "rgba(255,255,255,0.8)",
  },
  delBtnOn: { backgroundColor: "#B3392E", borderColor: "#B3392E" },
  delText: { fontSize: 15, fontWeight: "700", color: "#B3392E" },
  bankPicked: { flexDirection: "row", alignItems: "center", gap: 12, padding: 12, borderRadius: 16, backgroundColor: "rgba(230,246,245,0.9)", borderWidth: 1.5, borderColor: brand.teal },
  bankIcon: { width: 40, height: 40, borderRadius: 13, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(0,169,172,0.12)" },
  switchRow: { flexDirection: "row", alignItems: "center", marginTop: 14, marginBottom: 6 },
  amountRow: { flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: 14, borderRadius: 16, backgroundColor: "rgba(255,255,255,0.9)", borderWidth: 1, borderColor: "rgba(0,125,119,0.14)" },
  cur: { fontSize: 15, fontWeight: "800", color: brand.tealDeep },
  amount: { flex: 1, fontSize: 26, fontWeight: "700", color: fx.ink, paddingVertical: 12 },
  swapWrap: { alignItems: "center", marginVertical: -6, zIndex: 2 },
  swap: { width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center", backgroundColor: "#FFFFFF", borderWidth: 1, borderColor: "rgba(0,125,119,0.15)" },
  empty: { alignItems: "center", paddingTop: 50, paddingHorizontal: 20 },
  change: { fontSize: 13.5, fontWeight: "700", color: brand.tealDeep },
  emptyIcon: { width: 78, height: 78, borderRadius: 39, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(0,169,172,0.12)", marginBottom: 16 },
});
