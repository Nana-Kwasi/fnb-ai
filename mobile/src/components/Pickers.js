import React, { useEffect, useMemo, useState } from "react";
import {
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Ionicons } from "@expo/vector-icons";
import { brand, palette } from "../theme";
import { Avatar } from "./Fintech";

function symbolFor(currency) {
  return { GHS: "GH₵", USD: "$", GBP: "£", EUR: "€" }[String(currency || "").toUpperCase()] || `${currency} `;
}

/**
 * The controls every payment form on this screen shares.
 *
 * Kept together because a payment form is mostly pickers, and three screens each growing their
 * own dropdown is how two of them end up behaving differently from the third. One place also
 * means one answer to the question that matters here: what does an amount field do with what
 * the customer typed.
 */

export function money(amount, currency = "GHS") {
  const n = Number(amount || 0);
  const body = `${currency} ${Math.abs(n).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
  return n < 0 ? `- ${body}` : body;
}

/** A labelled row that opens a picker. Shows the choice, or the prompt when there is none. */
export function SelectRow({ label, value, placeholder, onPress, disabled }) {
  return (
    <View>
      {label ? <Text style={s.selectLabel}>{label}</Text> : null}
      <Pressable
        onPress={disabled ? undefined : onPress}
        style={[s.selectRow, disabled && s.selectDisabled]}
      >
        <Text style={[s.selectValue, !value && s.selectPlaceholder]} numberOfLines={1}>
          {value || placeholder}
        </Text>
        <Text style={s.caret}>▾</Text>
      </Pressable>
    </View>
  );
}

/**
 * The amount field.
 *
 * Typed as digits and formatted as currency, rather than a free text box validated on submit.
 * A customer entering "1,0 0" into a plain field finds out it was wrong only after tapping
 * Continue; here it cannot be wrong, because nothing but digits is accepted and the decimal
 * point is placed by the field rather than by the person.
 */
export function AmountField({
  currency = "GHS",
  value,
  onChange,
  autoFocus,
  available,
  recipientName,
  recipientSub,
  quick = [50, 100, 250, 500],
}) {
  // Held as a string of minor units: "12345" renders as 123.45. This avoids floating point
  // entirely on the way in, which is the only way to stop 0.1 + 0.2 appearing in a bank app.
  const [digits, setDigits] = useState(() =>
    value ? String(Math.round(Number(value) * 100)) : "",
  );

  useEffect(() => {
    const asMinor = value ? String(Math.round(Number(value) * 100)) : "";
    if (asMinor !== digits) setDigits(asMinor);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const major = (Number(digits || "0") / 100).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

  const sym = symbolFor(currency);
  const set = (n) => {
    const next = String(Math.round(n * 100));
    setDigits(next);
    onChange?.(n);
  };

  return (
    <View style={s.amountWrap}>
      {recipientName ? (
        <View style={s.who}>
          <Avatar name={recipientName} size={68} />
          <Text style={s.whoName} numberOfLines={1}>{recipientName}</Text>
          {recipientSub ? <Text style={s.whoSub}>{recipientSub}</Text> : null}
        </View>
      ) : null}

      <View style={s.amountRow}>
        <Text style={[s.amountCurrency, !Number(digits) && s.amountFaint]}>{sym}</Text>
        <TextInput
          style={[s.amountInput, !Number(digits) && s.amountFaint]}
          value={major}
          keyboardType="number-pad"
          autoFocus={autoFocus}
          accessibilityLabel="Amount"
          // The visible text is derived, so what the field reports back is ignored in favour of
          // the keystroke: append a digit, or drop one on backspace.
          onKeyPress={({ nativeEvent }) => {
            if (nativeEvent.key === "Backspace") {
              const next = digits.slice(0, -1);
              setDigits(next);
              onChange?.(Number(next || 0) / 100);
            }
          }}
          onChangeText={(t) => {
            const typed = t.replace(/[^0-9]/g, "");
            const next = typed.slice(0, 12);
            setDigits(next);
            onChange?.(Number(next || 0) / 100);
          }}
          selectTextOnFocus={false}
        />
      </View>

      {available != null ? (
        <Text style={s.available}>Available balance: {money(available, currency)}</Text>
      ) : null}

      <View style={s.quickRow}>
        {quick.map((n) => {
          const on = Number(digits) === n * 100;
          return (
            <Pressable key={n} onPress={() => set(n)} style={[s.quick, on && s.quickOn]}>
              <Text style={[s.quickText, on && s.quickTextOn]}>{sym}{n}</Text>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

/** Now or a date. "Later" without a date is not a choice, so picking it asks for one. */
export function WhenField({ value, onChange }) {
  const isLater = value !== "now";
  const [dateText, setDateText] = useState(isLater ? value : "");

  return (
    <View style={s.speedWrap}>
      <Text style={s.speedLabel}>Transfer speed</Text>
      <View style={s.speedRow}>
        <Pressable
          style={[s.speed, s.speedInstant, !isLater && s.speedOn]}
          onPress={() => onChange("now")}
          accessibilityState={!isLater ? { selected: true } : {}}
        >
          <View style={s.speedHead}>
            <Ionicons name="flash-outline" size={20} color="#0B1F1E" />
            <Text style={s.speedTitle}>Instant</Text>
          </View>
          <Text style={s.speedSub}>Arrives in seconds</Text>
        </Pressable>
        <Pressable
          style={[s.speed, s.speedLater, isLater && s.speedOn]}
          onPress={() => onChange(dateText || defaultLaterDate())}
          accessibilityState={isLater ? { selected: true } : {}}
        >
          <View style={s.speedHead}>
            <Ionicons name="time-outline" size={20} color="#0B1F1E" />
            <Text style={s.speedTitle}>Scheduled</Text>
          </View>
          <Text style={s.speedSub}>On a day you choose</Text>
        </Pressable>
      </View>

      <View style={s.schedRow}>
        <View style={s.schedIcon}>
          <Ionicons name="calendar-outline" size={20} color="#0B1F1E" />
        </View>
        <View style={{ flex: 1, marginLeft: 12 }}>
          <Text style={s.schedTitle}>Schedule</Text>
          {isLater ? (
            <TextInput
              style={s.schedInput}
              value={dateText || value}
              placeholder="YYYY-MM-DD"
              placeholderTextColor="#9BB3B1"
              autoCapitalize="none"
              onChangeText={(t) => {
                setDateText(t);
                if (/^\d{4}-\d{2}-\d{2}$/.test(t)) onChange(t);
              }}
            />
          ) : (
            <Text style={s.schedSub}>Pick a day to send it!</Text>
          )}
        </View>
        <Pressable
          style={s.schedPill}
          onPress={() => (isLater ? onChange("now") : onChange(dateText || defaultLaterDate()))}
        >
          <Text style={s.schedPillText}>{isLater ? "Send now" : "Schedule"}</Text>
        </Pressable>
      </View>
    </View>
  );
}

function defaultLaterDate() {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  return d.toISOString().slice(0, 10);
}

/** A bottom sheet of options. Used for accounts, recipients, banks, purposes and types. */
export function ListPickerSheet({ visible, title, options, selectedKey, onPick, onClose, searchable }) {
  const insets = useSafeAreaInsets();
  const [query, setQuery] = useState("");

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter(
      (o) =>
        String(o.label || "").toLowerCase().includes(q) ||
        String(o.sub || "").toLowerCase().includes(q),
    );
  }, [options, query]);

  useEffect(() => {
    if (!visible) setQuery("");
  }, [visible]);

  return (
    <Modal visible={visible} animationType="slide" transparent onRequestClose={onClose}>
      <View style={s.pickRoot}>
        <Pressable style={s.pickBackdrop} onPress={onClose} />
        <View style={[s.pickSheet, { paddingBottom: insets.bottom + 12 }]}>
          <View style={s.pickHeader}>
            <Pressable onPress={onClose} hitSlop={12}>
              <Text style={s.pickClose}>✕</Text>
            </Pressable>
            <Text style={s.pickTitle}>{title}</Text>
            <View style={{ width: 22 }} />
          </View>

          {searchable ? (
            <TextInput
              style={s.pickSearch}
              value={query}
              onChangeText={setQuery}
              placeholder="Search"
              placeholderTextColor="#9BB3B1"
              autoCorrect={false}
            />
          ) : null}

          <ScrollView style={{ maxHeight: 440 }} keyboardShouldPersistTaps="handled">
            {shown.length === 0 ? (
              <Text style={s.pickEmpty}>Nothing matches “{query}”.</Text>
            ) : (
              shown.map((o) => {
                const on = o.key === selectedKey;
                return (
                  <Pressable
                    key={o.key}
                    style={s.pickRow}
                    onPress={() => {
                      onPick?.(o);
                      onClose?.();
                    }}
                  >
                    <View style={{ flex: 1 }}>
                      <Text style={[s.pickLabel, on && s.pickLabelOn]}>{o.label}</Text>
                      {o.sub ? <Text style={s.pickSub}>{o.sub}</Text> : null}
                    </View>
                    {o.right ? <Text style={s.pickRight}>{o.right}</Text> : null}
                    {on ? <Text style={s.pickTick}>✓</Text> : null}
                  </Pressable>
                );
              })
            )}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

const s = StyleSheet.create({
  selectLabel: { fontSize: 17, fontWeight: "700", color: "#0F2B2A", marginBottom: 6 },
  selectRow: {
    flexDirection: "row", alignItems: "center", justifyContent: "space-between",
    paddingVertical: 10,
  },
  selectDisabled: { opacity: 0.45 },
  selectValue: { flex: 1, fontSize: 17, color: "#0F2B2A" },
  selectPlaceholder: { color: "#7D9593" },
  caret: { fontSize: 14, color: "#5C7A78" },

  card: {
    backgroundColor: "#FFFFFF", borderRadius: 16, padding: 18, marginTop: 14,
    shadowColor: "#0A3E3B", shadowOpacity: 0.05, shadowRadius: 10,
    shadowOffset: { width: 0, height: 3 }, elevation: 2,
  },
  cardLabel: { fontSize: 17, fontWeight: "700", color: "#0F2B2A", marginBottom: 12 },

  amountCard: {
    backgroundColor: "#FFFFFF", borderRadius: 16, padding: 18, marginTop: 14,
    shadowColor: "#0A3E3B", shadowOpacity: 0.05, shadowRadius: 10,
    shadowOffset: { width: 0, height: 3 }, elevation: 2,
  },
  amountLabel: { fontSize: 17, fontWeight: "700", color: "#0F2B2A" },
  amountRow: {
    flexDirection: "row", alignItems: "center", justifyContent: "center",
    marginTop: 18, marginBottom: 14,
  },
  amountCurrency: { fontSize: 30, fontWeight: "800", color: "#0B1F1E", marginRight: 4 },
  amountInput: {
    minWidth: 120, fontSize: 48, fontWeight: "800", color: "#0B1F1E", padding: 0,
    letterSpacing: -1.5, textAlign: "center",
  },

  segment: {
    flexDirection: "row", backgroundColor: "#EFEFEF", borderRadius: 10, padding: 4,
  },
  segmentItem: { flex: 1, paddingVertical: 11, borderRadius: 8, alignItems: "center" },
  segmentItemOn: { backgroundColor: "#FFFFFF" },
  segmentText: { fontSize: 16, color: "#4A5A59" },
  segmentTextOn: { fontWeight: "700", color: "#0F2B2A" },
  laterRow: { flexDirection: "row", alignItems: "center", marginTop: 14 },
  laterLabel: { fontSize: 15, color: "#4A6B69", marginRight: 12 },
  laterInput: {
    flex: 1, borderWidth: 1, borderColor: "#D4E3E1", borderRadius: 10,
    paddingHorizontal: 12, paddingVertical: 10, fontSize: 16, color: "#0F2B2A",
  },

  pickRoot: { flex: 1, justifyContent: "flex-end" },
  pickBackdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.34)" },
  pickSheet: {
    backgroundColor: palette.bg1, borderTopLeftRadius: 22, borderTopRightRadius: 22,
    paddingHorizontal: 18, paddingTop: 14,
  },
  pickHeader: { flexDirection: "row", alignItems: "center", marginBottom: 10 },
  pickClose: { fontSize: 20, color: "#0F2B2A", width: 22 },
  pickTitle: { flex: 1, textAlign: "center", fontSize: 17, fontWeight: "700", color: "#0F2B2A" },
  pickSearch: {
    borderWidth: 1, borderColor: "#D4E3E1", borderRadius: 10, paddingHorizontal: 12,
    paddingVertical: 10, fontSize: 16, marginBottom: 8, backgroundColor: "#FFFFFF",
    color: "#0F2B2A",
  },
  pickRow: {
    flexDirection: "row", alignItems: "center", paddingVertical: 15,
    borderBottomWidth: 1, borderBottomColor: "#E6EFEE",
  },
  pickLabel: { fontSize: 17, color: "#0F2B2A", fontWeight: "600" },
  pickLabelOn: { color: brand.tealDeep },
  pickSub: { fontSize: 13, color: "#7D9593", marginTop: 2 },
  pickRight: { fontSize: 15, color: "#37504E", marginLeft: 10 },
  pickTick: { fontSize: 17, color: brand.tealDeep, marginLeft: 10, fontWeight: "700" },
  pickEmpty: { paddingVertical: 28, textAlign: "center", color: "#7D9593" },

  amountWrap: { marginBottom: 22 },
  who: { alignItems: "center", marginBottom: 10 },
  whoName: { fontSize: 22, fontWeight: "800", color: "#0B1F1E", marginTop: 12, letterSpacing: -0.4 },
  whoSub: { fontSize: 14, color: "#5C7472", marginTop: 4, letterSpacing: 0.4 },
  amountFaint: { color: "#C5D3D1" },
  available: { fontSize: 14, color: "#5C7472", marginTop: 6, marginBottom: 12 },
  quickRow: { flexDirection: "row", gap: 8 },
  quick: {
    flex: 1, paddingVertical: 12, borderRadius: 14, alignItems: "center",
    backgroundColor: "rgba(255,255,255,0.9)", borderWidth: 1, borderColor: "rgba(11,31,30,0.08)",
  },
  quickOn: { backgroundColor: "#E2F6F4", borderColor: brand.teal },
  quickText: { fontSize: 15, fontWeight: "700", color: "#0B1F1E" },
  quickTextOn: { color: brand.tealDeep },

  speedWrap: { marginBottom: 18 },
  speedLabel: { fontSize: 15, color: "#5C7472", marginBottom: 10 },
  speedRow: { flexDirection: "row", gap: 10 },
  speed: { flex: 1, borderRadius: 18, padding: 14, borderWidth: 1.5, borderColor: "transparent" },
  speedInstant: { backgroundColor: "#DDF4F2" },
  speedLater: { backgroundColor: "#FDEBDD" },
  speedOn: { borderColor: brand.tealDeep },
  speedHead: { flexDirection: "row", alignItems: "center", gap: 8 },
  speedTitle: { fontSize: 18, fontWeight: "600", color: "#0B1F1E" },
  speedSub: { fontSize: 13, color: "#5C7472", marginTop: 6 },
  schedRow: { flexDirection: "row", alignItems: "center", marginTop: 16 },
  schedIcon: {
    width: 48, height: 48, borderRadius: 24, backgroundColor: "rgba(255,255,255,0.95)",
    alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: "rgba(11,31,30,0.08)",
  },
  schedTitle: { fontSize: 18, fontWeight: "600", color: "#0B1F1E" },
  schedSub: { fontSize: 13, color: "#5C7472", marginTop: 2 },
  schedInput: {
    marginTop: 4, fontSize: 15, color: "#0B1F1E", paddingVertical: 6, paddingHorizontal: 10,
    borderRadius: 10, backgroundColor: "rgba(255,255,255,0.95)", borderWidth: 1,
    borderColor: "rgba(11,31,30,0.08)",
  },
  schedPill: { paddingHorizontal: 14, paddingVertical: 8, borderRadius: 14, backgroundColor: "#FCE1CF" },
  schedPillText: { fontSize: 15, fontWeight: "600", color: brand.orangeDeep },
});
