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
import { brand, palette } from "../theme";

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
export function AmountField({ currency = "GHS", value, onChange, autoFocus }) {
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

  return (
    <View style={s.amountCard}>
      <Text style={s.amountLabel}>Amount</Text>
      <View style={s.amountRow}>
        <Text style={s.amountCurrency}>{currency}</Text>
        <TextInput
          style={s.amountInput}
          value={major}
          keyboardType="number-pad"
          autoFocus={autoFocus}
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
    </View>
  );
}

/** Now or a date. "Later" without a date is not a choice, so picking it asks for one. */
export function WhenField({ value, onChange }) {
  const isLater = value !== "now";
  const [dateText, setDateText] = useState(isLater ? value : "");

  return (
    <View style={s.card}>
      <Text style={s.cardLabel}>When</Text>
      <View style={s.segment}>
        <Pressable
          style={[s.segmentItem, !isLater && s.segmentItemOn]}
          onPress={() => onChange("now")}
        >
          <Text style={[s.segmentText, !isLater && s.segmentTextOn]}>Now</Text>
        </Pressable>
        <Pressable
          style={[s.segmentItem, isLater && s.segmentItemOn]}
          onPress={() => onChange(dateText || defaultLaterDate())}
        >
          <Text style={[s.segmentText, isLater && s.segmentTextOn]}>Later</Text>
        </Pressable>
      </View>
      {isLater ? (
        <View style={s.laterRow}>
          <Text style={s.laterLabel}>Send on</Text>
          <TextInput
            style={s.laterInput}
            value={dateText || value}
            placeholder="YYYY-MM-DD"
            placeholderTextColor="#9BB3B1"
            autoCapitalize="none"
            onChangeText={(t) => {
              setDateText(t);
              if (/^\d{4}-\d{2}-\d{2}$/.test(t)) onChange(t);
            }}
          />
        </View>
      ) : null}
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
  amountRow: { flexDirection: "row", alignItems: "baseline", marginTop: 8 },
  amountCurrency: { fontSize: 30, fontWeight: "800", color: "#3A3A3A", marginRight: 10 },
  amountInput: {
    flex: 1, fontSize: 30, fontWeight: "800", color: "#3A3A3A", padding: 0,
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
});
