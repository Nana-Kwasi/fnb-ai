import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import {
  cancelScheduledPayment,
  cancelHeldPayment,
  confirmHeldPayment,
  resendHeldCode,
  quotePayment,
  searchTransactions,
  updateRecipient,
  createRecipient,
  deleteRecipient,
  getAccounts,
  getNotifications,
  getRecipients,
  getReferenceData,
  getScheduledPayments,
  payLocal,
  transferOwn,
} from "../api";
import { usePullRefresh } from "../components/PullRefresh";
import { brand, palette } from "../theme";
import NotificationsSheet from "../components/NotificationsSheet";
import { AmountField, ListPickerSheet, SelectRow, WhenField, money } from "../components/Pickers";
import FraudDecisionModal from "../components/FraudDecisionModal";
import { Ionicons } from "@expo/vector-icons";
import { GlassIconButton, Screen } from "../components/Glass";
import { ChipTabs, GlowButton, IconTile, StepProgress, TopBar, fx } from "../components/Fintech";
import { ReceiptSheet, TxRow } from "../components/Banking";
import { openCare } from "../careOpener";
import { PayFlow, RecipientsPanel, TransferFlow } from "./Payments";

/**
 * Everything to do with moving money, behind one tab.
 *
 * The five sections mirror how the bank's own app is organised, and the order is not arbitrary:
 * paying is what people open this for, so it is first and needs no navigation. Scheduled,
 * History and Recipients exist to answer "did that go?", "what happened?" and "who do I pay
 * again?" — checked far less often than a payment is made.
 *
 * Every form ends the same way: nothing moves until Continue is pressed on a review screen that
 * states the amount, the destination and the date in words. A payment is the one action in this
 * app that cannot be undone from the app, so it gets the one confirmation step that cannot be
 * skipped.
 */

/**
 * A fraud stop is not a technical failure and must not read like one.
 *
 * Errors split two ways here. Anything the fraud model decided is handed up to the screen,
 * which shows it in its own modal with the reasons; everything else is a plain message in the
 * sheet. Returning null for a fraud stop is what tells the caller to hand it up rather than
 * render it inline.
 */
function asFraudDecision(e) {
  if (!e?.decision) return null;
  return {
    decision: e.decision,
    fraudScore: e.fraudScore,
    reasons: e.reasons || [],
    requiresVerification: !!e.requiresVerification,
    underReview: !!e.underReview,
    transactionId: e.transactionId || null,
    otpSentBySms: !!e.otpSentBySms,
    coolingOffMinutes: e.coolingOffMinutes || null,
  };
}

const TABS = [
  { key: "pay", label: "Pay & transfer" },
  { key: "other", label: "Other" },
  { key: "scheduled", label: "Scheduled" },
  { key: "history", label: "History" },
  { key: "recipients", label: "Recipients" },
];

export default function MoveMoneyScreen({ navigation, onBack }) {
  const insets = useSafeAreaInsets();
  const { user, authHeader } = useAuth();
  // A payment the fraud model stopped, shown over the screen once its sheet has closed.
  const [fraud, setFraud] = useState(null);
  const [confirmState, setConfirmState] = useState(null);

  const [tab, setTab] = useState("pay");
  const [accounts, setAccounts] = useState([]);
  const [recipients, setRecipients] = useState([]);
  const [reference, setReference] = useState({ banks: [], payment_types: [], purposes: [] });
  const [unread, setUnread] = useState(0);
  const [notesOpen, setNotesOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [flow, setFlow] = useState(null); // "transfer" | "local" | "global"
  const [receiptTx, setReceiptTx] = useState(null);

  const load = useCallback(
    async ({ silent = false } = {}) => {
      if (!authHeader) return;
      if (!silent) setLoading(true);
      setError("");
      try {
        const [acc, rcp, ref, notes] = await Promise.all([
          getAccounts(authHeader),
          getRecipients(authHeader).catch(() => ({ recipients: [] })),
          getReferenceData(authHeader).catch(() => ({ banks: [], payment_types: [], purposes: [] })),
          getNotifications(authHeader, { limit: 1 }).catch(() => ({ unread: 0 })),
        ]);
        setAccounts(acc.accounts || []);
        setRecipients(rcp.recipients || []);
        setReference(ref);
        setUnread(Number(notes.unread || 0));
      } catch (e) {
        setError(e?.message || "Could not load your accounts");
      } finally {
        setLoading(false);
      }
    },
    [authHeader],
  );

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    const unsub = navigation?.addListener?.("focus", () => load({ silent: true }));
    return unsub;
  }, [navigation, load]);

  return (
    <Screen>
      <View style={[st.topHead, { paddingTop: insets.top + 8 }]}>
        {onBack ? <GlassIconButton icon="arrow-back" onPress={onBack} label="Back" /> : <View style={{ width: 42 }} />}
        <View style={{ flex: 1, alignItems: "center" }}>
          <Text style={st.topTitle}>Transfer</Text>
          <Text style={st.topSub}>Own accounts, other banks and abroad</Text>
        </View>
        <GlassIconButton icon="notifications-outline" onPress={() => setNotesOpen(true)} label="Notifications">
          {unread > 0 ? <View style={st.bellDot} /> : null}
        </GlassIconButton>
      </View>
      <ChipTabs items={TABS} value={tab} onChange={setTab} />

      {loading ? (
        <View style={st.loading}>
          <ActivityIndicator color={brand.tealDeep} />
        </View>
      ) : error ? (
        <View style={st.errorBox}>
          <Text style={st.errorText}>{error}</Text>
          <Pressable onPress={() => load()}>
            <Text style={st.retry}>Try again</Text>
          </Pressable>
        </View>
      ) : tab === "pay" ? (
        <PayAndTransfer onOpen={setFlow} insets={insets} onRefresh={() => load({ silent: true })} />
      ) : tab === "other" ? (
        <OtherActions onOpen={setFlow} insets={insets} onRefresh={() => load({ silent: true })} />
      ) : tab === "scheduled" ? (
        <ScheduledTab authHeader={authHeader} insets={insets} />
      ) : tab === "history" ? (
        <HistoryTab accounts={accounts} insets={insets} authHeader={authHeader} onOpenReceipt={setReceiptTx} />
      ) : (
        <RecipientsPanel
          authHeader={authHeader}
          recipients={recipients}
          insets={insets}
          onChanged={() => load({ silent: true })}
        />
      )}

      <TransferFlow
        visible={flow === "transfer"}
        authHeader={authHeader}
        accounts={accounts}
        asFraud={asFraudDecision}
        onClose={(moved, stopped, receiptId) => {
          setFlow(null);
          if (stopped) setFraud(stopped);
          if (moved) load({ silent: true });
          if (receiptId) setReceiptTx(receiptId);
        }}
      />
      <TransferFlow
        visible={flow === "globalTransfer"}
        global
        authHeader={authHeader}
        accounts={accounts}
        asFraud={asFraudDecision}
        onClose={(moved, stopped, receiptId) => {
          setFlow(null);
          if (stopped) setFraud(stopped);
          if (moved) load({ silent: true });
          if (receiptId) setReceiptTx(receiptId);
        }}
      />
      <PayFlow
        visible={flow === "local"}
        global={false}
        authHeader={authHeader}
        accounts={accounts}
        recipients={recipients}
        asFraud={asFraudDecision}
        onRecipientsChanged={() => load({ silent: true })}
        onClose={(moved, stopped, receiptId) => {
          setFlow(null);
          if (stopped) setFraud(stopped);
          if (moved) load({ silent: true });
          if (receiptId) setReceiptTx(receiptId);
        }}
      />
      <PayFlow
        visible={flow === "global"}
        global
        authHeader={authHeader}
        accounts={accounts}
        recipients={recipients}
        asFraud={asFraudDecision}
        onRecipientsChanged={() => load({ silent: true })}
        onClose={(moved, stopped, receiptId) => {
          setFlow(null);
          if (stopped) setFraud(stopped);
          if (moved) load({ silent: true });
          if (receiptId) setReceiptTx(receiptId);
        }}
      />

      <FraudDecisionModal
        visible={!!fraud}
        decision={fraud}
        confirmState={confirmState}
        onClose={() => {
          const wasSent = confirmState?.state === "sent" || confirmState?.state === "cooling";
          setFraud(null);
          setConfirmState(null);
          if (wasSent) load({ silent: true });
        }}
        onConfirm={async (otp) => {
          if (!fraud?.transactionId) return;
          setConfirmState({ state: "sending" });
          try {
            const res = await confirmHeldPayment(authHeader, fraud.transactionId, otp);
            if (res?.status === "COOLING_OFF") {
              setConfirmState({ state: "cooling", sendAt: res.send_at, minutes: res.cooling_off_minutes });
            } else {
              setConfirmState({ state: "sent" });
            }
          } catch (e) {
            const locked = e?.code === "OTP_LOCKED";
            setConfirmState({
              state: locked ? "cancelled" : "code",
              message: e?.message || "We couldn't approve it. Please try again.",
            });
          }
        }}
        onResend={async () => {
          if (!fraud?.transactionId) return;
          try {
            await resendHeldCode(authHeader, fraud.transactionId);
            setConfirmState({ state: "code", message: "", notice: "We've sent you a new code." });
          } catch (e) {
            setConfirmState({ state: "code", message: e?.message || "Couldn't send a new code." });
          }
        }}
        onCancelPayment={async () => {
          if (!fraud?.transactionId) return;
          try {
            await cancelHeldPayment(authHeader, fraud.transactionId);
            setConfirmState({ state: "cancelled", message: "" });
          } catch (e) {
            setConfirmState((prev) => ({ ...(prev || {}), message: e?.message || "Couldn't cancel it." }));
          }
        }}
        onGetHelp={() => {
          const ref = fraud?.transactionId ? ` My reference is ${fraud.transactionId}.` : "";
          const draft = fraud?.underReview
            ? `A payment of mine is being reviewed by your team and I would like to know where it stands.${ref}`
            : fraud?.requiresVerification
              ? `I did not make this payment. It wasn't me.${ref}`
              : `A payment of mine was stopped by your fraud checks and I would like to know why.${ref}`;
          setFraud(null);
          setConfirmState(null);
          openCare(draft);
        }}
      />

      <ReceiptSheet
        visible={!!receiptTx}
        authHeader={authHeader}
        transactionId={receiptTx}
        onClose={() => setReceiptTx(null)}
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
    </Screen>
  );
}

// ── Pay & transfer ──────────────────────────────────────────────────────────────────────────

const GLYPH_ICONS = { "↗": "swap-horizontal-outline", "⇢": "send-outline", "🌐": "globe-outline", "🌍": "earth-outline" };

function ActionRow({ glyph, title, subtitle, onPress }) {
  return (
    <Pressable style={({ pressed }) => [st.action, pressed && { opacity: 0.8 }]} onPress={onPress}>
      <IconTile icon={GLYPH_ICONS[glyph] || "arrow-forward-outline"} size={48} style={{ marginRight: 14 }} />
      <View style={{ flex: 1 }}>
        <Text style={st.actionTitle}>{title}</Text>
        <Text style={st.actionSub}>{subtitle}</Text>
      </View>
      <Ionicons name="chevron-forward" size={18} color={fx.inkSoft} />
    </Pressable>
  );
}

function PayAndTransfer({ onOpen, insets, onRefresh }) {
  const refresh = usePullRefresh(onRefresh);
  return (
    <ScrollView contentContainerStyle={[st.body, { paddingBottom: insets.bottom + 150 }]} {...refresh.props}>
      {refresh.indicator}
      <Text style={st.groupLabel}>Local transactions</Text>
      <View style={st.card}>
        <ActionRow
          glyph="↗"
          title="Make a transfer"
          subtitle="Move money between own accounts"
          onPress={() => onOpen("transfer")}
        />
        <View style={st.divider} />
        <ActionRow
          glyph="⇢"
          title="Local payment"
          subtitle="Move money to a local account"
          onPress={() => onOpen("local")}
        />
      </View>

      <Text style={st.groupLabel}>Global transactions</Text>
      <View style={st.card}>
        <ActionRow
          glyph="🌐"
          title="Global transfer"
          subtitle="Move money to one of your global accounts"
          onPress={() => onOpen("globalTransfer")}
        />
        <View style={st.divider} />
        <ActionRow
          glyph="🌍"
          title="Global payment"
          subtitle="Move money to a global account"
          onPress={() => onOpen("global")}
        />
      </View>
    </ScrollView>
  );
}

function OtherActions({ onOpen, insets, onRefresh }) {
  const refresh = usePullRefresh(onRefresh);
  return (
    <ScrollView contentContainerStyle={[st.body, { paddingBottom: insets.bottom + 150 }]} {...refresh.props}>
      {refresh.indicator}
      <Text style={st.groupLabel}>Other</Text>
      <View style={st.card}>
        <ActionRow
          glyph="⇢"
          title="Pay someone new"
          subtitle="Add a recipient and pay them"
          onPress={() => onOpen("local")}
        />
        <View style={st.divider} />
        <ActionRow
          glyph="🌐"
          title="Send money abroad"
          subtitle="With a purpose of transfer category"
          onPress={() => onOpen("global")}
        />
      </View>
      <Text style={st.note}>
        Airtime, data and bill payments are not connected yet. They will appear here when the
        biller feeds are switched on.
      </Text>
    </ScrollView>
  );
}

// ── Transfer between own accounts ───────────────────────────────────────────────────────────

const STEP_TITLES = ["Choose who", "Enter amount", "Review & send"];

function SheetShell({ visible, title, onClose, children, footer, step }) {
  const insets = useSafeAreaInsets();
  return (
    <Modal visible={visible} animationType="slide" onRequestClose={() => onClose(false)}>
      <Screen>
        <KeyboardAvoidingView
          style={{ flex: 1 }}
          behavior={Platform.OS === "ios" ? "padding" : "height"}
        >
          <View style={[st.sheetHeader, { paddingTop: insets.top + 6 }]}>
            <GlassIconButton icon="arrow-back" onPress={() => onClose(false)} label="Back" />
            <Text style={st.sheetTitle}>{title}</Text>
            <View style={{ width: 42 }} />
          </View>
          <ScrollView
            contentContainerStyle={[st.sheetBody, { paddingBottom: 30 }]}
            keyboardShouldPersistTaps="handled"
          >
            {step ? <StepProgress title={STEP_TITLES[step - 1]} step={step} total={3} /> : null}
            {children}
          </ScrollView>
          <View style={[st.sheetFooter, { paddingBottom: insets.bottom + 12 }]}>{footer}</View>
        </KeyboardAvoidingView>
      </Screen>
    </Modal>
  );
}

function last4(v) {
  const d = String(v || "").replace(/\s/g, "");
  return d ? `•••• ${d.slice(-4)}` : "";
}

function PrimaryButton({ label, onPress, disabled, busy }) {
  return <GlowButton label={label} onPress={onPress} disabled={disabled} busy={busy} />;
}

function TransferSheet({ visible, authHeader, accounts, onClose }) {
  const [from, setFrom] = useState(null);
  const [to, setTo] = useState(null);
  const [amount, setAmount] = useState(0);
  const [when, setWhen] = useState("now");
  const [ref, setRef] = useState("");
  const [picking, setPicking] = useState(null);
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (visible) {
      setFrom(null); setTo(null); setAmount(0); setWhen("now");
      setRef(""); setReview(false); setErr("");
    }
  }, [visible]);

  const opts = (exclude) =>
    accounts
      .filter((a) => a.account_id !== exclude)
      .map((a) => ({
        key: a.account_id,
        label: a.product_name,
        sub: a.account_id,
        right: money(a.balance, a.currency),
      }));

  const byId = (id) => accounts.find((a) => a.account_id === id);
  const currency = byId(from)?.currency || "GHS";
  const ready = from && to && amount > 0;
  const short = ready && when === "now" && Number(byId(from)?.balance || 0) < amount;

  const submit = async () => {
    setBusy(true);
    setErr("");
    try {
      const res = await transferOwn(authHeader, {
        from_account_id: from,
        to_account_id: to,
        amount,
        my_reference: ref || null,
        when,
      });
      if (res.status === "SCHEDULED") {
        Alert.alert("Transfer scheduled", `${money(amount, currency)} will move on ${String(res.run_on).slice(0, 10)}.`);
        onClose(true);
      } else {
        onClose(true, null, res.transaction_id);
      }
    } catch (e) {
      const stopped = asFraudDecision(e);
      if (stopped) {
        // The sheet steps aside so the decision is the only thing on screen. Nothing moved,
        // so there is no state left here worth keeping.
        onClose(false, stopped);
        return;
      }
      setErr(e?.message || "That did not go through");
      setReview(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <SheetShell
      visible={visible}
      title="Make a transfer"
      onClose={onClose}
      step={review ? 3 : from && to ? 2 : 1}
      footer={
        review ? (
          <PrimaryButton label="Confirm and send" busy={busy} onPress={submit} />
        ) : (
          <PrimaryButton
            label="Continue and review"
            disabled={!ready || short}
            onPress={() => setReview(true)}
          />
        )
      }
    >
      {err ? <Text style={st.formError}>{err}</Text> : null}

      {review ? (
        <ReviewPanel
          rows={[
            ["From", byId(from)?.product_name],
            ["To", byId(to)?.product_name],
            ["Amount", money(amount, currency)],
            ["When", when === "now" ? "Immediately" : `On ${when}`],
            ["Your reference", ref || "—"],
          ]}
          onEdit={() => setReview(false)}
        />
      ) : (
        <>
          <View style={st.card}>
            <SelectRow
              label="From"
              value={byId(from)?.product_name}
              placeholder="Select account"
              onPress={() => setPicking("from")}
            />
            <View style={st.arrowRow}>
              <View style={st.arrowLine} />
              <View style={st.arrowCircle}>
                <Text style={st.arrowGlyph}>↓</Text>
              </View>
              <View style={st.arrowLine} />
            </View>
            <SelectRow
              label="To"
              value={byId(to)?.product_name}
              placeholder="Select account"
              onPress={() => setPicking("to")}
            />
          </View>

          <AmountField
            currency={currency}
            value={amount}
            onChange={setAmount}
            available={from ? byId(from)?.balance : undefined}
            recipientName={to ? byId(to)?.name || byId(to)?.product_name : undefined}
            recipientSub={to ? `Transferring to ${last4(to)}` : undefined}
          />
          {short ? (
            <Text style={st.formError}>
              There is not enough in {byId(from)?.product_name} for that.
            </Text>
          ) : null}

          <WhenField value={when} onChange={setWhen} />

          <Text style={st.fieldLabel}>Add a note (optional)</Text>
          <TextInput
            style={st.input}
            value={ref}
            onChangeText={setRef}
            placeholder="Please enter your reference"
            placeholderTextColor="#9BB3B1"
          />
        </>
      )}

      <ListPickerSheet
        visible={picking === "from"}
        title="From account"
        options={opts(to)}
        selectedKey={from}
        onPick={(o) => setFrom(o.key)}
        onClose={() => setPicking(null)}
      />
      <ListPickerSheet
        visible={picking === "to"}
        title="To account"
        options={opts(from)}
        selectedKey={to}
        onPick={(o) => setTo(o.key)}
        onClose={() => setPicking(null)}
      />
    </SheetShell>
  );
}

// ── Local / global payment to a recipient ───────────────────────────────────────────────────

function LocalPaymentSheet({ visible, global: isGlobal, authHeader, accounts, recipients, reference, onClose }) {
  const [from, setFrom] = useState(null);
  const [rcp, setRcp] = useState(null);
  const [amount, setAmount] = useState(0);
  const [when, setWhen] = useState("now");
  const [mine, setMine] = useState("");
  const [theirs, setTheirs] = useState("");
  const [payType, setPayType] = useState(null);
  const [purpose, setPurpose] = useState(null);
  const [picking, setPicking] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (visible) {
      setFrom(null); setRcp(null); setAmount(0); setWhen("now");
      setMine(""); setTheirs(""); setPayType(null); setPurpose(null);
      setReview(false); setErr("");
    }
  }, [visible]);

  const byId = (id) => accounts.find((a) => a.account_id === id);
  const rcpById = (id) => recipients.find((r) => r.recipient_id === id);
  const currency = byId(from)?.currency || "GHS";
  const [quote, setQuote] = useState(null);
  useEffect(() => {
    if (!rcp || !(amount > 0)) {
      setQuote(null);
      return undefined;
    }
    let cancelled = false;
    const t = setTimeout(() => {
      quotePayment(authHeader, { recipient_id: rcp, amount, payment_type: payType })
        .then((q) => !cancelled && setQuote(q))
        .catch(() => !cancelled && setQuote(null));
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [rcp, amount, payType, authHeader]);
  const railLabel = (reference.payment_rails || []).find((r) => r.key === payType)?.label || null;
  const defaultRailText = quote?.rail_label || "chosen for this recipient";
  const fee = Number(quote?.fee || 0);
  const ready = from && rcp && amount > 0 && (!isGlobal || purpose);
  const short = ready && when === "now" && Number(byId(from)?.balance || 0) < amount + fee;

  const submit = async () => {
    setBusy(true);
    setErr("");
    try {
      const res = await payLocal(authHeader, {
        from_account_id: from,
        recipient_id: rcp,
        amount,
        my_reference: mine || null,
        their_reference: theirs || null,
        payment_type: payType,
        purpose_category: purpose,
        when,
      });
      if (res.status === "SCHEDULED") {
        Alert.alert("Payment scheduled", `${money(amount, currency)} to ${rcpById(rcp)?.name} on ${String(res.run_on).slice(0, 10)}.`);
        onClose(true);
      } else {
        onClose(true, null, res.transaction_id);
      }
    } catch (e) {
      const stopped = asFraudDecision(e);
      if (stopped) {
        // The sheet steps aside so the decision is the only thing on screen. Nothing moved,
        // so there is no state left here worth keeping.
        onClose(false, stopped);
        return;
      }
      setErr(e?.message || "That did not go through");
      setReview(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <SheetShell
      visible={visible}
      title={isGlobal ? "Global payment" : "Local payment"}
      onClose={onClose}
      step={review ? 3 : from && rcp ? 2 : 1}
      footer={
        review ? (
          <PrimaryButton label="Confirm and send" busy={busy} onPress={submit} />
        ) : (
          <PrimaryButton
            label="Continue and review"
            disabled={!ready || short}
            onPress={() => setReview(true)}
          />
        )
      }
    >
      {err ? <Text style={st.formError}>{err}</Text> : null}

      {review ? (
        <ReviewPanel
          rows={[
            ["From", byId(from)?.product_name],
            ["To", rcpById(rcp)?.name],
            ["Their bank", rcpById(rcp)?.bank_name],
            ["Account", rcpById(rcp)?.account_number],
            ["Amount", money(amount, currency)],
            ["Sent by", quote ? `${quote.rail_label} (${quote.eta})` : "—"],
            ["Fee", fee ? money(fee, currency) : "Free"],
            ["Total", money(amount + fee, currency)],
            ["When", when === "now" ? "Immediately" : `On ${when}`],
            ["Your reference", mine || "—"],
            ["Their reference", theirs || "—"],
            ...(isGlobal ? [["Purpose", purpose || "—"]] : []),
          ]}
          onEdit={() => setReview(false)}
        />
      ) : (
        <>
          <View style={st.card}>
            <SelectRow
              label="From"
              value={byId(from)?.product_name}
              placeholder="Select account"
              onPress={() => setPicking("from")}
            />
            <View style={st.arrowRow}>
              <View style={st.arrowLine} />
              <View style={st.arrowCircle}>
                <Text style={st.arrowGlyph}>↓</Text>
              </View>
              <View style={st.arrowLine} />
            </View>
            <SelectRow
              label="To"
              value={rcpById(rcp)?.name}
              placeholder="Select a recipient to pay"
              onPress={() => setPicking("rcp")}
            />
          </View>

          <AmountField
            currency={currency}
            value={amount}
            onChange={setAmount}
            available={from ? byId(from)?.balance : undefined}
            recipientName={rcp ? rcpById(rcp)?.name : undefined}
            recipientSub={
              rcp ? `${rcpById(rcp)?.bank_name || "Transferring to"} ${last4(rcpById(rcp)?.account_number)}` : undefined
            }
          />
          {short ? (
            <Text style={st.formError}>
              There is not enough in {byId(from)?.product_name} for that.
            </Text>
          ) : null}

          <WhenField value={when} onChange={setWhen} />

          <Text style={st.fieldLabel}>Your reference</Text>
          <TextInput style={st.input} value={mine} onChangeText={setMine}
            placeholder="Shows on your statement" placeholderTextColor="#9BB3B1" />

          <Text style={st.fieldLabel}>Their reference</Text>
          <TextInput style={st.input} value={theirs} onChangeText={setTheirs}
            placeholder="Shows on theirs" placeholderTextColor="#9BB3B1" />

          <View style={st.card}>
            <SelectRow
              label="Payment rail"
              value={railLabel}
              placeholder={rcp ? `Default: ${defaultRailText}` : "Choose GIP, mobile money, ACH or RTGS"}
              onPress={() => setPicking("type")}
            />
            {quote && amount > 0 ? (
              <Text style={st.hint}>
                {quote.rail_label} · {quote.eta} · fee {quote.fee ? money(quote.fee, currency) : "free"}
              </Text>
            ) : null}
          </View>

          {isGlobal ? (
            <View style={st.card}>
              <SelectRow
                label="Purpose of transfer"
                value={purpose}
                placeholder="Please select a category"
                onPress={() => setPicking("purpose")}
              />
              <Text style={st.hint}>
                Required by the Bank of Ghana on payments leaving the country.
              </Text>
            </View>
          ) : null}
        </>
      )}

      <ListPickerSheet
        visible={picking === "from"}
        title="From account"
        options={accounts.map((a) => ({
          key: a.account_id, label: a.product_name, sub: a.account_id,
          right: money(a.balance, a.currency),
        }))}
        selectedKey={from}
        onPick={(o) => setFrom(o.key)}
        onClose={() => setPicking(null)}
      />
      <ListPickerSheet
        visible={picking === "rcp"}
        title="Select recipient"
        searchable
        options={[
          ...recipients.map((r) => ({
            key: r.recipient_id, label: r.name, sub: `${r.bank_name} · ${r.account_number}`,
          })),
          { key: "__new__", label: "＋  New recipient", sub: "Add someone to pay" },
        ]}
        selectedKey={rcp}
        onPick={(o) => (o.key === "__new__" ? setAddOpen(true) : setRcp(o.key))}
        onClose={() => setPicking(null)}
      />
      <ListPickerSheet
        visible={picking === "type"}
        title="How should it travel?"
        options={(reference.payment_rails || []).map((r) => ({
          key: r.key, label: r.label, sub: r.eta, right: r.fee_text,
        }))}
        selectedKey={payType}
        onPick={(o) => setPayType(o.key)}
        onClose={() => setPicking(null)}
      />
      <ListPickerSheet
        visible={picking === "purpose"}
        title="Purpose of transfer category"
        options={(reference.purposes || []).map((t) => ({ key: t, label: t }))}
        selectedKey={purpose}
        onPick={(o) => setPurpose(o.key)}
        onClose={() => setPicking(null)}
      />

      <AddRecipientSheet
        visible={addOpen}
        authHeader={authHeader}
        banks={reference.banks || []}
        onClose={(created) => {
          setAddOpen(false);
          if (created) setRcp(created);
        }}
      />
    </SheetShell>
  );
}

function ReviewPanel({ rows, onEdit }) {
  return (
    <View>
      <Text style={st.reviewTitle}>Check this is right</Text>
      <View style={st.card}>
        {rows.map(([k, v], i) => (
          <View key={k} style={[st.reviewRow, i > 0 && st.reviewRowDivided]}>
            <Text style={st.reviewKey}>{k}</Text>
            <Text style={st.reviewValue} numberOfLines={2}>
              {v || "—"}
            </Text>
          </View>
        ))}
      </View>
      <Pressable onPress={onEdit} style={st.editLink}>
        <Text style={st.editLinkText}>Change something</Text>
      </Pressable>
      <Text style={st.hint}>
        Once sent, this cannot be recalled from the app. Check the account number against what
        the person gave you.
      </Text>
    </View>
  );
}

// ── Recipients ──────────────────────────────────────────────────────────────────────────────

function AddRecipientSheet({ visible, authHeader, banks, onClose }) {
  const [name, setName] = useState("");
  const [acct, setAcct] = useState("");
  const [bank, setBank] = useState(null);
  const [sort, setSort] = useState("");
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (visible) { setName(""); setAcct(""); setBank(null); setSort(""); setErr(""); }
  }, [visible]);

  const ready = name.trim() && acct.trim() && bank;

  const save = async () => {
    setBusy(true);
    setErr("");
    try {
      const res = await createRecipient(authHeader, {
        name: name.trim(), account_number: acct.trim(), bank_name: bank,
        sort_code: sort.trim() || null,
      });
      onClose(res.recipient_id);
    } catch (e) {
      setErr(e?.message || "Could not save that recipient");
    } finally {
      setBusy(false);
    }
  };

  return (
    <SheetShell
      visible={visible}
      title="Select recipient"
      onClose={() => onClose(null)}
      footer={<PrimaryButton label="Done" disabled={!ready} busy={busy} onPress={save} />}
    >
      {err ? <Text style={st.formError}>{err}</Text> : null}
      <Text style={st.reviewTitle}>New recipient info</Text>

      <Text style={st.fieldLabel}>Recipient's name</Text>
      <TextInput style={st.input} value={name} onChangeText={setName}
        placeholder="Please enter the recipient's name" placeholderTextColor="#9BB3B1" />

      <Text style={st.fieldLabel}>Account number</Text>
      <TextInput style={st.input} value={acct} onChangeText={setAcct} keyboardType="number-pad"
        placeholder="Please enter the account number" placeholderTextColor="#9BB3B1" />

      <Text style={st.fieldLabel}>Bank name</Text>
      <Pressable style={st.input} onPress={() => setPicking(true)}>
        <Text style={[st.inputText, !bank && st.inputPlaceholder]}>
          {bank || "Please select a bank"}
        </Text>
      </Pressable>

      <Text style={st.fieldLabel}>Sort code</Text>
      <TextInput style={st.input} value={sort} onChangeText={setSort} keyboardType="number-pad"
        placeholder="Optional" placeholderTextColor="#9BB3B1" />

      <ListPickerSheet
        visible={picking}
        title="Select a bank"
        searchable
        options={banks.map((b) => ({ key: b, label: b }))}
        selectedKey={bank}
        onPick={(o) => setBank(o.key)}
        onClose={() => setPicking(false)}
      />
    </SheetShell>
  );
}

function RecipientsTab({ authHeader, recipients, banks, insets, onChanged }) {
  const [addOpen, setAddOpen] = useState(false);

  const favourite = async (r) => {
    try {
      await updateRecipient(authHeader, r.recipient_id, { is_favourite: !r.is_favourite });
      onChanged?.();
    } catch (e) {
      Alert.alert("Could not update", e?.message || "Try again");
    }
  };

  const rename = (r) =>
    Alert.prompt?.(
      "Nickname",
      `A name you'll recognise for ${r.name}. Their account details don't change.`,
      async (text) => {
        try {
          await updateRecipient(authHeader, r.recipient_id, { nickname: text || "" });
          onChanged?.();
        } catch (e) {
          Alert.alert("Could not save", e?.message || "Try again");
        }
      },
      "plain-text",
      r.nickname || "",
    );

  const remove = (r) =>
    Alert.alert("Remove recipient?", `${r.name} will be taken off your list. No money is affected.`, [
      { text: "Keep", style: "cancel" },
      {
        text: "Remove",
        style: "destructive",
        onPress: async () => {
          try {
            await deleteRecipient(authHeader, r.recipient_id);
            onChanged?.();
          } catch (e) {
            Alert.alert("Could not remove", e?.message || "Try again");
          }
        },
      },
    ]);

  const refresh = usePullRefresh(onChanged);
  return (
    <ScrollView contentContainerStyle={[st.body, { paddingBottom: insets.bottom + 150 }]} {...refresh.props}>
      {refresh.indicator}
      <Pressable style={st.addRow} onPress={() => setAddOpen(true)}>
        <Text style={st.addGlyph}>＋</Text>
        <Text style={st.addText}>Add a recipient</Text>
      </Pressable>

      {recipients.length === 0 ? (
        <Text style={st.note}>
          Nobody saved yet. Add someone here, or add them while making a payment.
        </Text>
      ) : (
        <View style={st.card}>
          {recipients.map((r, i) => (
            <Pressable
              key={r.recipient_id}
              onPress={() => rename(r)}
              onLongPress={() => remove(r)}
              style={[st.rcpRow, i > 0 && st.reviewRowDivided]}
            >
              <Pressable onPress={() => favourite(r)} hitSlop={10} style={st.star}
                accessibilityLabel={r.is_favourite ? "Remove from favourites" : "Add to favourites"}>
                <Ionicons name={r.is_favourite ? "star" : "star-outline"} size={20}
                  color={r.is_favourite ? brand.orange : fx.inkSoft} />
              </Pressable>
              <View style={{ flex: 1, marginLeft: 6 }}>
                <Text style={st.rcpName}>{r.nickname || r.name}</Text>
                <Text style={st.rcpSub}>
                  {r.nickname ? `${r.name} · ` : ""}{r.bank_name} · {r.account_number}
                </Text>
              </View>
              {r.last_paid_at ? (
                <Text style={st.rcpWhen}>
                  Paid {new Date(r.last_paid_at).toLocaleDateString()}
                </Text>
              ) : null}
            </Pressable>
          ))}
        </View>
      )}
      {recipients.length ? (
        <Text style={st.hint}>Tap a recipient to give them a nickname, the star to make them a favourite, or press and hold to remove them.</Text>
      ) : null}

      <AddRecipientSheet
        visible={addOpen}
        authHeader={authHeader}
        banks={banks}
        onClose={(created) => {
          setAddOpen(false);
          if (created) onChanged?.();
        }}
      />
    </ScrollView>
  );
}

// ── Scheduled ───────────────────────────────────────────────────────────────────────────────

function ScheduledTab({ authHeader, insets }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try {
      const d = await getScheduledPayments(authHeader);
      setRows(d.scheduled || []);
    } catch {
      setRows([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [authHeader]);

  const sched = usePullRefresh(load);
  useEffect(() => {
    load();
  }, [load]);

  const cancel = (row) =>
    Alert.alert("Cancel this payment?", `${money(row.amount, row.currency)} to ${row.to_name} will not be sent.`, [
      { text: "Keep it", style: "cancel" },
      {
        text: "Cancel payment",
        style: "destructive",
        onPress: async () => {
          try {
            await cancelScheduledPayment(authHeader, row.scheduled_id);
            load();
          } catch (e) {
            Alert.alert("Could not cancel", e?.message || "Try again");
          }
        },
      },
    ]);

  if (loading) {
    return (
      <View style={st.loading}>
        <ActivityIndicator color={brand.tealDeep} />
      </View>
    );
  }

  return (
    <ScrollView
      contentContainerStyle={[st.body, { paddingBottom: insets.bottom + 150 }]}
      {...sched.props}
    >
      {sched.indicator}
      {rows.length === 0 ? (
        <Text style={st.note}>Nothing scheduled. Choose “Later” on a payment to set one up.</Text>
      ) : (
        <View style={st.card}>
          {rows.map((r, i) => (
            <Pressable
              key={r.scheduled_id}
              onPress={() => (r.status === "SCHEDULED" ? cancel(r) : null)}
              style={[st.rcpRow, i > 0 && st.reviewRowDivided]}
            >
              <View style={{ flex: 1 }}>
                <Text style={st.rcpName}>{r.to_name}</Text>
                <Text style={st.rcpSub}>
                  {String(r.run_on).slice(0, 10)}
                  {r.my_reference ? ` · ${r.my_reference}` : ""}
                </Text>
              </View>
              <View style={{ alignItems: "flex-end" }}>
                <Text style={st.rcpName}>{money(r.amount, r.currency)}</Text>
                <Text
                  style={[
                    st.status,
                    r.status === "SENT" && st.statusOk,
                    r.status === "FAILED" && st.statusBad,
                    r.status === "CANCELLED" && st.statusOff,
                  ]}
                >
                  {r.status}
                </Text>
              </View>
            </Pressable>
          ))}
        </View>
      )}
      {rows.some((r) => r.status === "SCHEDULED") ? (
        <Text style={st.hint}>Tap a scheduled payment to cancel it.</Text>
      ) : null}
    </ScrollView>
  );
}

// ── History ─────────────────────────────────────────────────────────────────────────────────

function HistoryTab({ accounts, insets, authHeader, onOpenReceipt }) {
  const [account, setAccount] = useState(accounts[0]?.account_id || null);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [picking, setPicking] = useState(false);
  const [q, setQ] = useState("");
  const refresh = usePullRefresh(async () => {
    if (!account) return;
    setRows(await searchTransactions(authHeader, { q: q.trim(), accountId: account, limit: 100 }).catch(() => rows));
  });

  useEffect(() => {
    if (!account && accounts[0]) setAccount(accounts[0].account_id);
  }, [accounts, account]);

  useEffect(() => {
    if (!account) return;
    let cancelled = false;
    setLoading(true);
    const t = setTimeout(() => {
      searchTransactions(authHeader, { q: q.trim(), accountId: account, limit: 100 })
        .then((tx) => !cancelled && setRows(tx))
        .catch(() => !cancelled && setRows([]))
        .finally(() => !cancelled && setLoading(false));
    }, q ? 300 : 0);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [account, q, authHeader]);

  const current = accounts.find((a) => a.account_id === account);

  return (
    <ScrollView contentContainerStyle={[st.body, { paddingBottom: insets.bottom + 40 }]}
      keyboardShouldPersistTaps="handled" {...refresh.props}>
      {refresh.indicator}
      <View style={st.card}>
        <SelectRow
          label="Account"
          value={current?.product_name}
          placeholder="Select account"
          onPress={() => setPicking(true)}
        />
        <View style={st.searchBox}>
          <Ionicons name="search" size={17} color={fx.inkSoft} />
          <TextInput
            style={st.searchInput}
            value={q}
            onChangeText={setQ}
            placeholder="Search payee, reference or amount"
            placeholderTextColor="#9BB3B1"
          />
        </View>
      </View>

      {loading ? (
        <View style={st.loading}>
          <ActivityIndicator color={brand.tealDeep} />
        </View>
      ) : rows.length === 0 ? (
        <Text style={st.note}>{q ? "Nothing matches that search." : "No transactions on this account yet."}</Text>
      ) : (
        <View style={st.card}>
          {rows.map((t, i) => (
            <TxRow key={`${t.transaction_id}-${i}`} t={t} onPress={() => onOpenReceipt?.(t.transaction_id)} />
          ))}
        </View>
      )}

      <ListPickerSheet
        visible={picking}
        title="Account"
        options={accounts.map((a) => ({
          key: a.account_id, label: a.product_name, sub: a.account_id,
          right: money(a.balance, a.currency),
        }))}
        selectedKey={account}
        onPick={(o) => setAccount(o.key)}
        onClose={() => setPicking(false)}
      />
    </ScrollView>
  );
}

const st = StyleSheet.create({
  topHead: { flexDirection: "row", alignItems: "center", paddingHorizontal: 16, paddingBottom: 12 },
  topTitle: { fontSize: 20, fontWeight: "800", color: fx.ink, letterSpacing: -0.3 },
  topSub: { fontSize: 12.5, color: fx.inkSoft, marginTop: 2 },
  bellDot: {
    position: "absolute", top: 9, right: 10, width: 9, height: 9, borderRadius: 5,
    backgroundColor: brand.orange, borderWidth: 1.5, borderColor: "#FFFFFF",
  },
  body: { padding: 16 },
  searchBox: {
    flexDirection: "row", alignItems: "center", gap: 8, marginTop: 12, paddingHorizontal: 12,
    height: 44, borderRadius: 14, backgroundColor: "#F4FAF9",
  },
  searchInput: { flex: 1, fontSize: 15, color: fx.ink },
  star: { paddingHorizontal: 6, paddingVertical: 4 },
  loading: { paddingVertical: 48, alignItems: "center" },
  errorBox: { margin: 16, padding: 16, borderRadius: 14, backgroundColor: "#FFF3EC" },
  errorText: { color: "#A8521A" },
  retry: { color: brand.tealDeep, fontWeight: "700", marginTop: 8 },

  groupLabel: { fontSize: 12, fontWeight: "700", color: fx.inkSoft, marginBottom: 10, marginTop: 6, letterSpacing: 0.8, textTransform: "uppercase", marginLeft: 4 },
  card: {
    backgroundColor: "rgba(255,255,255,0.62)", borderRadius: 24, padding: 16, marginBottom: 18,
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)",
    shadowColor: brand.tealDeep, shadowOpacity: 0.08, shadowRadius: 18,
    shadowOffset: { width: 0, height: 8 }, elevation: 3,
  },
  divider: { height: 1, backgroundColor: "rgba(0,125,119,0.08)", marginVertical: 2, marginLeft: 62 },

  action: { flexDirection: "row", alignItems: "center", paddingVertical: 12 },
  actionTitle: { fontSize: 16, fontWeight: "700", color: fx.ink },
  actionSub: { fontSize: 14, color: "#5C7A78", marginTop: 2 },

  arrowRow: { flexDirection: "row", alignItems: "center", marginVertical: 8 },
  arrowLine: { flex: 1, height: 1, backgroundColor: "#E1EAE9" },
  arrowCircle: {
    width: 34, height: 34, borderRadius: 17, borderWidth: 1, borderColor: "#D7E4E3",
    alignItems: "center", justifyContent: "center", marginHorizontal: 10,
  },
  arrowGlyph: { fontSize: 17, color: "#5C7A78" },

  fieldLabel: { fontSize: 14, fontWeight: "700", color: fx.inkSoft, marginTop: 18, marginBottom: 8, marginLeft: 2 },
  input: {
    borderWidth: 1, borderColor: "rgba(255,255,255,0.95)", borderRadius: 18, paddingHorizontal: 16,
    paddingVertical: 17, fontSize: 16, color: fx.ink, backgroundColor: "rgba(255,255,255,0.7)",
    justifyContent: "center",
  },
  inputText: { fontSize: 16, color: "#0F2B2A" },
  inputPlaceholder: { color: "#9BB3B1" },
  formError: { color: "#B3392E", fontSize: 14, marginTop: 10 },
  hint: { fontSize: 12, color: "#7D9593", marginTop: 10, lineHeight: 17 },
  note: { fontSize: 14, color: "#5C7A78", lineHeight: 20, paddingVertical: 20 },

  sheetHeader: {
    flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingBottom: 14,
  },
  sheetClose: { fontSize: 20, color: "#0F2B2A", width: 22 },
  sheetTitle: { flex: 1, textAlign: "center", fontSize: 19, fontWeight: "700", color: fx.ink },
  sheetBody: { paddingHorizontal: 16, paddingTop: 4 },
  sheetFooter: {
    paddingHorizontal: 16, paddingTop: 12, backgroundColor: "rgba(255,255,255,0.7)",
    borderTopWidth: 1, borderTopColor: "rgba(255,255,255,0.95)",
  },

  primary: {
    backgroundColor: brand.tealDeep, borderRadius: 18, paddingVertical: 17, alignItems: "center",
  },
  primaryOff: { opacity: 0.4 },
  primaryText: { color: "#FFFFFF", fontSize: 17, fontWeight: "700" },

  reviewTitle: { fontSize: 18, fontWeight: "700", color: "#0F2B2A", marginTop: 14, marginBottom: 12 },
  reviewRow: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 12 },
  reviewRowDivided: { borderTopWidth: 1, borderTopColor: "#EFF5F4" },
  reviewKey: { fontSize: 15, color: "#5C7A78", flex: 1 },
  reviewValue: { fontSize: 15, fontWeight: "700", color: "#0F2B2A", flex: 1.4, textAlign: "right" },
  editLink: { alignSelf: "center", paddingVertical: 8 },
  editLinkText: { color: brand.tealDeep, fontWeight: "700", fontSize: 15 },

  addRow: { flexDirection: "row", alignItems: "center", paddingVertical: 14 },
  addGlyph: { fontSize: 22, color: brand.tealDeep, marginRight: 10 },
  addText: { fontSize: 17, fontWeight: "700", color: brand.tealDeep },
  rcpRow: { flexDirection: "row", alignItems: "center", paddingVertical: 14 },
  rcpName: { fontSize: 16, fontWeight: "700", color: "#0F2B2A" },
  rcpSub: { fontSize: 13, color: "#7D9593", marginTop: 2 },
  rcpWhen: { fontSize: 12, color: "#7D9593" },
  status: { fontSize: 11, fontWeight: "700", color: "#8A6D1F", marginTop: 3, letterSpacing: 0.4 },
  statusOk: { color: "#1E7A52" },
  statusBad: { color: "#B3392E" },
  statusOff: { color: "#8AA3A1" },
  outAmount: { color: "#0F2B2A" },
  inAmount: { color: "#1E7A52" },
});
