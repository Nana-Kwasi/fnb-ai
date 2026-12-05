/**
 * Month calendar for picking one date, with the bank's look. Dates outside [min, max] can't be
 * chosen; an optional range (rangeStart..rangeEnd) is shaded so From and To read together.
 */
import React, { useMemo, useState } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { brand } from "../theme";
import { fx } from "./Fintech";

const DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

export const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
export const fromIso = (s) => {
  const [y, m, d] = String(s).split("-").map(Number);
  return new Date(y, m - 1, d);
};
export const pretty = (s) => (s ? fromIso(s).toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric" }) : "");

export default function CalendarPicker({ value, onChange, min, max, rangeStart, rangeEnd }) {
  const todayIso = iso(new Date());
  const startIso = value || (min && todayIso < min ? min : max && todayIso > max ? max : todayIso);
  const start = fromIso(startIso);
  const [view, setView] = useState(new Date(start.getFullYear(), start.getMonth(), 1));
  const y = view.getFullYear();
  const mo = view.getMonth();

  const cells = useMemo(() => {
    const first = (new Date(y, mo, 1).getDay() + 6) % 7; // Monday first
    const days = new Date(y, mo + 1, 0).getDate();
    return [...Array(first).fill(null), ...Array.from({ length: days }, (_, i) => i + 1)];
  }, [y, mo]);

  const canPrev = !min || new Date(y, mo, 1) > fromIso(min);
  const canNext = !max || new Date(y, mo + 1, 1) <= fromIso(max);

  return (
    <View style={s.wrap}>
      <View style={s.head}>
        <Pressable disabled={!canPrev} onPress={() => setView(new Date(y, mo - 1, 1))} hitSlop={10} style={[s.nav, !canPrev && { opacity: 0.3 }]}>
          <Ionicons name="chevron-back" size={18} color={brand.tealDeep} />
        </Pressable>
        <Text style={s.month}>{MONTHS[mo]} {y}</Text>
        <Pressable disabled={!canNext} onPress={() => setView(new Date(y, mo + 1, 1))} hitSlop={10} style={[s.nav, !canNext && { opacity: 0.3 }]}>
          <Ionicons name="chevron-forward" size={18} color={brand.tealDeep} />
        </Pressable>
      </View>
      <View style={s.row}>{DAYS.map((d) => <Text key={d} style={s.dow}>{d}</Text>)}</View>
      <View style={s.grid}>
        {cells.map((d, i) => {
          if (!d) return <View key={`e${i}`} style={s.cell} />;
          const key = iso(new Date(y, mo, d));
          const off = (min && key < min) || (max && key > max);
          const sel = key === value;
          const inRange = rangeStart && rangeEnd && key > rangeStart && key < rangeEnd;
          const edge = key === rangeStart || key === rangeEnd;
          return (
            <Pressable key={key} disabled={off} onPress={() => onChange(key)} style={s.cell}>
              <View style={[s.day, inRange && s.inRange, edge && s.edge, sel && s.sel]}>
                <Text style={[s.dayText, off && s.off, (sel || edge) && { color: "#FFFFFF", fontWeight: "700" }]}>{d}</Text>
              </View>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { borderRadius: 20, backgroundColor: "rgba(255,255,255,0.75)", borderWidth: 1, borderColor: "rgba(255,255,255,0.95)", padding: 12 },
  head: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginBottom: 8 },
  nav: { width: 34, height: 34, borderRadius: 17, alignItems: "center", justifyContent: "center", backgroundColor: "rgba(0,169,172,0.1)" },
  month: { fontSize: 15, fontWeight: "700", color: fx.ink },
  row: { flexDirection: "row" },
  dow: { width: "14.28%", textAlign: "center", fontSize: 11.5, fontWeight: "600", color: fx.inkSoft, paddingVertical: 4 },
  grid: { flexDirection: "row", flexWrap: "wrap" },
  cell: { width: "14.28%", aspectRatio: 1, padding: 2 },
  day: { flex: 1, borderRadius: 12, alignItems: "center", justifyContent: "center" },
  inRange: { backgroundColor: "rgba(0,169,172,0.12)" },
  edge: { backgroundColor: brand.teal },
  sel: { backgroundColor: brand.tealDeep },
  dayText: { fontSize: 14, color: fx.ink },
  off: { color: "#B9C9C8" },
});
